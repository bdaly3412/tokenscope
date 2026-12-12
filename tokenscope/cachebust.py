"""Cache-bust diagnosis: keyed hashes of each request's segments, and read-side attribution.

The hook side (``Fingerprinter``) turns a ``pre_api_request`` payload into one row of keyed hashes. It keeps no
text: the system prompt, tool schemas and messages are hashed with HMAC-SHA256 under a per-ledger random key and
dropped. Only tool names (never schemas) leave the payload, as an added/removed diff. The read side (``report``)
compares consecutive calls of a session and names a segment only when the hashes prove it changed.
Contract: docs/cache-bust.md.
"""

import hmac
import json
import os
import time
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path

from .core import _has_table, identifier, reader

KEY_FILE, SETTINGS = 'cachebust.key', 'cachebust-settings.json'
CAUSES = ('system_prompt', 'tool_set', 'history_rewrite', 'idle_ttl', 'unknown')
TTL_S = 300  # Anthropic's default prompt-cache lifetime; the same boundary as diagnose.GAP_BUCKETS[0]
MIN_LOST = 1024  # tokens of previously cached prefix that must go unread before a call counts as a bust
MAX_NAMES = 50


class Fingerprint(tuple):
    """A fingerprint row on its way to the ledger (distinguishes it from a ``requests`` row in the queue)."""


def load_key(data_dir, create=True):
    """Per-ledger random key, in a file beside the ledger so an exported ledger alone cannot confirm a guess."""
    path = Path(data_dir) / KEY_FILE
    try:
        key = path.read_bytes()
        if len(key) == 32:
            return key
    except FileNotFoundError:
        pass
    if not create:
        return None
    key = os.urandom(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process created it first
        return load_key(data_dir, create=False)
    with os.fdopen(fd, 'wb') as f:
        f.write(key)
    return key


def enabled(data_dir):
    try:
        raw = json.loads((Path(data_dir) / SETTINGS).read_text(encoding='utf-8'))
        return raw.get('enabled') is True
    except (OSError, ValueError, AttributeError):
        return False


def set_enabled(data_dir, on):
    """Write the opt-in flag (and, when turning on, create the key). Takes effect at the next Hermes start."""
    path = Path(data_dir) / SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{SETTINGS}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps({'enabled': bool(on)}), encoding='utf-8')
    os.replace(tmp, path)
    if on:
        load_key(data_dir)


def _names(tools):
    out = []
    for tool in tools:
        if type(tool) is dict:
            fn = tool.get('function')
            name = identifier(tool.get('name') or (fn.get('name') if type(fn) is dict else None))
            if name:
                out.append(name)
    return out


class Fingerprinter:
    """Builds ``Fingerprint`` rows. State is per session, in memory, bounded; a restart loses only the diff."""

    def __init__(self, key, retention_seconds, max_sessions=64):
        self._key = key
        self._retention = retention_seconds
        self.key_id = hmac.digest(key, b'key-id', 'sha256')[:4].hex()
        self._prev = OrderedDict()  # session -> (tool names, history hash, message count)
        self._max = max_sessions

    def _h(self, data):
        return hmac.digest(self._key, data, 'sha256')[:16].hex()

    def _json(self, value):
        try:  # no `default=`: an object that cannot be serialised must not hash to something unstable
            return json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode('utf-8', 'surrogatepass')
        except (TypeError, ValueError, RecursionError):
            return None

    def row(self, payload):
        session, request = identifier(payload.get('session_id')), identifier(payload.get('api_request_id'))
        if session is None or request is None:
            return None
        system = payload.get('system_prompt')
        system_hash = self._h(system.encode('utf-8', 'surrogatepass')) if type(system) is str else None
        body = payload.get('request')
        body = body.get('body') if type(body) is dict else None
        tools = body.get('tools', []) if type(body) is dict else None
        tools = None if tools is not None and type(tools) is not list else tools
        data = None if tools is None else self._json(tools)
        tools_hash = None if data is None else self._h(data)
        names = _names(tools) if tools_hash else None
        messages = payload.get('request_messages')
        history = None
        if type(messages) is list:
            if messages and type(messages[0]) is dict and messages[0].get('role') == 'system':
                messages = messages[1:]  # chat-style routes carry the system prompt as message 0
            parts = [self._json(m) for m in messages]
            history = None if None in parts else [self._h(p).encode() for p in parts]
        prev = self._prev.pop(session, None)
        prev_names, prev_hash, prev_count = prev if prev else (None, None, None)
        diff = None
        if names is not None and prev_names is not None:
            added, removed = sorted(set(names) - set(prev_names)), sorted(set(prev_names) - set(names))
            diff = json.dumps({'added': added[:MAX_NAMES], 'removed': removed[:MAX_NAMES]}, separators=(',', ':'))
        full = prefix = None
        if history is not None:
            full = self._h(b''.join(history))
            if prev_count is not None:
                prefix = self._h(b''.join(history[:prev_count]))
        self._prev[session] = (names, full, len(history) if history is not None else None)
        while len(self._prev) > self._max:
            self._prev.popitem(last=False)
        started = payload.get('started_at')
        started = float(started) if type(started) in (int, float) and 0 <= started < 10**11 else None
        return Fingerprint((session, request, started, self.key_id, system_hash, tools_hash, full, prefix,
                            len(history) if history is not None else None,
                            prev_count if prefix is not None else None,
                            len(names) if names is not None else None, diff, time.time() + self._retention))


def _gap(a, b):
    if a['ended_at'] is None or b['started_at'] is None:
        return None
    gap = b['started_at'] - a['ended_at']
    return gap if gap >= 0 else None


def _changed(a, b):
    """Segments whose hashes provably differ between consecutive calls a -> b, and those not comparable."""
    changed, unknown = [], []
    if a['key_id'] is None or b['key_id'] is None or a['key_id'] != b['key_id']:
        return changed, ['system_prompt', 'tool_set', 'history_rewrite']
    for cause, field in (('system_prompt', 'system_hash'), ('tool_set', 'tools_hash')):
        if a[field] is None or b[field] is None:
            unknown.append(cause)
        elif a[field] != b[field]:
            changed.append(cause)
    if None in (a['history_hash'], b['history_prefix_hash']) or b['prev_message_count'] != a['message_count']:
        unknown.append('history_rewrite')
    elif a['history_hash'] != b['history_prefix_hash']:
        changed.append('history_rewrite')
    return changed, unknown


def classify(a, b, ttl=TTL_S):
    """Return (cause, also_changed, gap_s) for call b following call a. Never names a cause without evidence."""
    gap = _gap(a, b)
    changed, _ = _changed(a, b)
    if gap is not None and gap > ttl:
        return 'idle_ttl', changed, gap  # expiry alone explains a full rebuild; hashes are listed, not blamed
    if changed:
        return changed[0], changed[1:], gap
    return 'unknown', [], gap


def report(db_path, ttl=TTL_S, min_lost=MIN_LOST, limit=50):
    from .diagnose import _sid  # pseudonymous session label, as in `diagnose`

    with reader(db_path) as db:
        if db is None:
            return {'ledger': 'not_initialized'}
        fingerprinted = _has_table(db, 'cache_fingerprints')
        fp = ('f.key_id, f.system_hash, f.tools_hash, f.history_hash, f.history_prefix_hash, f.message_count, '
              'f.prev_message_count, f.tool_count, f.tools_diff'
              if fingerprinted else 'NULL key_id, NULL system_hash, NULL tools_hash, NULL history_hash, '
              'NULL history_prefix_hash, NULL message_count, NULL prev_message_count, NULL tool_count, NULL tools_diff')
        join = ('LEFT JOIN cache_fingerprints f ON f.session_id = r.session_id AND f.api_request_id = r.request_id'
                if fingerprinted else '')
        rows = [dict(r) for r in db.execute(
            f'''SELECT r.session_id, r.request_id, r.model, r.provider, r.started_at, r.ended_at,
                       r.cached_input_tokens, r.cache_write_tokens, {fp}
                FROM requests r {join}
                WHERE r.kind = 'main' AND r.outcome = 'success' AND r.session_id IS NOT NULL
                ORDER BY r.started_at, r.ended_at, r.event_id''')]
    sessions = {}
    for r in rows:
        sessions.setdefault(r['session_id'], []).append(r)
    by_cause = {c: {'calls': 0, 'write_tokens': 0} for c in CAUSES}
    skipped = {'no_previous_call': 0, 'no_cache_read_before': 0, 'cache_fields_missing': 0, 'below_threshold': 0}
    busts, pairs = [], 0
    for sid, calls in sessions.items():
        skipped['no_previous_call'] += 1
        for a, b in zip(calls, calls[1:]):
            pairs += 1
            if None in (a['cached_input_tokens'], a['cache_write_tokens'], b['cached_input_tokens'],
                        b['cache_write_tokens']):
                skipped['cache_fields_missing'] += 1
                continue
            if a['cached_input_tokens'] <= 0:
                skipped['no_cache_read_before'] += 1
                continue
            lost = a['cached_input_tokens'] + a['cache_write_tokens'] - b['cached_input_tokens']
            if b['cache_write_tokens'] <= 0 or lost < min_lost:
                skipped['below_threshold'] += 1
                continue
            cause, also, gap = classify(a, b, ttl)
            by_cause[cause]['calls'] += 1
            by_cause[cause]['write_tokens'] += b['cache_write_tokens']
            diff = None
            if b['tools_diff']:
                with suppress(ValueError):
                    diff = json.loads(b['tools_diff'])
            busts.append({'session': _sid(sid), 'request_id': b['request_id'], 'started_at': b['started_at'],
                          'model': b['model'], 'cause': cause, 'also_changed': also,
                          'gap_s': None if gap is None else round(gap, 1), 'lost_read_tokens': lost,
                          'cache_write_tokens': b['cache_write_tokens'],
                          'tool_diff': diff})
    busts.sort(key=lambda x: -x['cache_write_tokens'])
    return {'label': 'diagnosis from keyed hashes; a cause is named only with evidence',
            'ttl_s': ttl, 'min_lost_tokens': min_lost, 'sessions': len(sessions),
            'fingerprint_rows': sum(r['key_id'] is not None for r in rows), 'main_calls': len(rows),
            'consecutive_pairs': pairs, 'busts': sum(c['calls'] for c in by_cause.values()),
            'by_cause': by_cause, 'not_a_bust': skipped, 'top': busts[:limit]}


def render(data):
    if data.get('ledger') == 'not_initialized':
        return 'cachebust: ledger not initialized'
    lines = [f"cache busts: {data['busts']} in {data['consecutive_pairs']} call pairs "
             f"({data['fingerprint_rows']}/{data['main_calls']} calls fingerprinted; ttl {data['ttl_s']}s)"]
    lines += [f"  {c:<16} calls {v['calls']:>4}  write {v['write_tokens']:>10,}" for c, v in data['by_cause'].items()]
    lines += [f"  {b['session']} {b['cause']:<15} lost~{b['lost_read_tokens']:,} write {b['cache_write_tokens']:,}"
              f"{' also ' + ','.join(b['also_changed']) if b['also_changed'] else ''}" for b in data['top'][:10]]
    if not data['fingerprint_rows']:
        lines.append('  no fingerprints: run `tokenscope cachebust on`, restart Hermes; only idle_ttl can be named from timing.')
    return '\n'.join(lines)
