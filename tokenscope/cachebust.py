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
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing, suppress
from pathlib import Path

from .core import Fingerprint, _has_table, connect_writer, identifier, reader, writer_transaction

KEY_FILE, SETTINGS, STATUS = 'cachebust.key', 'cachebust-settings.json', 'cachebust-status.json'
KEY_BYTES = 32
CAUSES = ('system_prompt', 'tool_set', 'history_rewrite', 'idle_ttl', 'unknown')
TTL_S = 300  # Anthropic's default prompt-cache lifetime; the same boundary as diagnose.GAP_BUCKETS[0]
MARKER_TTL_S = {None: 300, '5m': 300, '1h': 3600}  # Anthropic cache_control `ttl` values Hermes sends
MIN_LOST = 1024  # tokens of previously cached prefix that must go unread before a call counts as a bust
MAX_NAMES = 50
# Above this many serialised bytes the history is not hashed: its hashes stay NULL, so it is never blamed. Measured
# in docs/cache-bust.md (serialising and hashing cost about 3.5 ms per MiB), it bounds the hook on a history that
# carries images or attachments.
MAX_HISTORY_BYTES = 2 * 1024**2


# ---- key, settings and status files (beside the ledger, never in it) ----

def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def key_id(key):
    return hmac.digest(key, b'key-id', 'sha256')[:4].hex()


def load_key(data_dir, create=True):
    """Per-ledger random key, in a file beside the ledger so an exported ledger alone cannot confirm a guess.

    The key is written to a temporary file and hard-linked into place, so the final name only ever holds a whole
    key and two starts racing to create it agree on one. A file of the wrong length (a crash under an earlier
    build) is re-read briefly, then moved aside to ``cachebust.key.invalid`` and replaced.
    """
    path = Path(data_dir) / KEY_FILE
    for _ in range(3):
        key = _read(path)
        if key is None or len(key) == KEY_BYTES:
            break
        time.sleep(0.05)
    if key is not None and len(key) == KEY_BYTES:
        return key
    if not create:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    if key is not None:
        again = _read(path)
        if again is not None and len(again) == KEY_BYTES:
            return again
        with suppress(OSError):
            os.replace(path, path.with_name(KEY_FILE + '.invalid'))
    new = os.urandom(KEY_BYTES)
    tmp = path.with_name(f'{KEY_FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)  # atomic, and never replaces a key another start already placed
        except FileExistsError:
            return load_key(data_dir, create=False)
        except OSError:  # no hard links on this filesystem: replace, but only while there is still no key
            if path.exists():
                return load_key(data_dir, create=False)
            os.replace(tmp, path)
        return new
    finally:
        with suppress(OSError):
            tmp.unlink()


def enabled(data_dir):
    try:
        raw = json.loads((Path(data_dir) / SETTINGS).read_text(encoding='utf-8'))
        return raw.get('enabled') is True
    except (OSError, ValueError, AttributeError):
        return False


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp')
    try:
        tmp.write_text(json.dumps(data), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        with suppress(OSError):
            tmp.unlink()


def set_enabled(data_dir, on):
    """Write the opt-in flag (and, when turning on, create the key). Takes effect at the next Hermes start."""
    _write_json(Path(data_dir) / SETTINGS, {'enabled': bool(on)})
    if on:
        load_key(data_dir)


def write_status(data_dir, registered, key=None, error=None):
    """Written by the plugin at load, so `cachebust status` reports what the running hook actually did."""
    _write_json(Path(data_dir) / STATUS, {'hook_registered': bool(registered), 'key_id': key,
                                          'error': error, 'at': round(time.time(), 3)})


def clear_status(data_dir):
    with suppress(OSError):
        (Path(data_dir) / STATUS).unlink()


def status(data_dir):
    try:
        hook = json.loads((Path(data_dir) / STATUS).read_text(encoding='utf-8'))
        hook = hook if type(hook) is dict else None
    except (OSError, ValueError):
        hook = None
    key = load_key(data_dir, create=False)
    current = key_id(key) if key else None
    return {'enabled': enabled(data_dir), 'key_valid': key is not None, 'key_id': current, 'hook': hook,
            'hook_uses_current_key': None if not hook or not current
            else hook.get('hook_registered') is True and hook.get('key_id') == current}


def delete_fingerprints(db_path, wait_s=2.0):
    """Delete every stored digest. Return (rows deleted, None), or (None, reason) when that was not possible now.

    Opens the ledger as the CLI's other writers do and waits up to ``wait_s`` for a busy one. No disk admission: a
    delete only frees pages, and a privacy request must not be refused because the ledger is full. The WAL is
    checkpointed straight after.
    """
    path = Path(db_path)
    if not path.is_file():
        return 0, None
    deadline = time.monotonic() + wait_s
    while True:
        try:
            with closing(connect_writer(path)) as db:
                with writer_transaction(db):
                    deleted = db.execute('DELETE FROM cache_fingerprints').rowcount
                with suppress(sqlite3.Error):
                    db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                return deleted, None
        except (OSError, sqlite3.Error) as error:
            busy = (getattr(error, 'sqlite_errorcode', 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            if not busy:
                return None, f'ledger unavailable ({type(error).__name__})'
            if time.monotonic() >= deadline:
                return None, 'ledger busy'
            time.sleep(0.1)


def forget(data_dir, db_path, wait_s=2.0):
    """`cachebust off`: delete the key (old digests can no longer confirm a guess) and the stored digests."""
    removed = False
    for name in (KEY_FILE, KEY_FILE + '.invalid'):
        with suppress(FileNotFoundError):
            (Path(data_dir) / name).unlink()
            removed = removed or name == KEY_FILE
    rows, reason = delete_fingerprints(db_path, wait_s)
    out = {'key_deleted': removed, 'fingerprint_rows_deleted': rows}
    if reason:
        out['fingerprint_rows_note'] = f'{reason}: stored digests were not deleted now; they expire with retention'
    return out


# ---- hook side ----

def _names(tools):
    out = []
    for tool in tools:
        if type(tool) is dict:
            fn = tool.get('function')
            name = identifier(tool.get('name') or (fn.get('name') if type(fn) is dict else None))
            if name:
                out.append(name)
    return out


class _TooBig(Exception):
    pass


class _Canon:
    """Removes request-local cache decoration, so it never looks like a content change.

    Drops every ``cache_control`` key (recording its TTL) and turns a list that is exactly one plain text part into
    that string: Hermes sends a marked string message as ``[{'type': 'text', 'text': s, 'cache_control': m}]`` and
    the same message unmarked as ``s``. Multi-part content (a scaffold split) stays a list: it is different
    provider content. ``limit`` bounds the characters visited, so an oversized history is abandoned early.
    """

    def __init__(self, ttls, limit=None):
        self.ttls, self.left = ttls, limit

    def __call__(self, value):
        t = type(value)
        if t is str:
            if self.left is not None:
                self.left -= len(value)
                if self.left < 0:
                    raise _TooBig
            return value
        if t is dict:
            out = {}
            for k, v in value.items():
                if k == 'cache_control':
                    ttl = v.get('ttl') if type(v) is dict else False
                    seconds = MARKER_TTL_S.get(ttl) if ttl is None or type(ttl) is str else None
                    if seconds:  # an unrecognised ttl is not guessed
                        self.ttls.add(seconds)
                    continue
                out[k] = self(v)
            return out
        if t is list or t is tuple:
            items = [self(v) for v in value]
            if len(items) == 1:
                part = items[0]
                if type(part) is dict and len(part) == 2 and part.get('type') == 'text' and type(part.get('text')) is str:
                    return part['text']
            return items
        return value


def _json(value):
    # No `default=`: an object that cannot be serialised must not hash to something unstable.
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8', 'surrogatepass')


class Fingerprinter:
    """Builds ``Fingerprint`` rows. State is per session, in memory, bounded; a restart loses only the diff.

    Delegated subagents run on other threads and share one instance: the session map is guarded by a lock, the
    hashing is not.
    """

    def __init__(self, key, retention_seconds, max_sessions=64, max_history_bytes=MAX_HISTORY_BYTES):
        if type(key) is not bytes or len(key) != KEY_BYTES:
            raise ValueError('cache-bust key must be 32 bytes')
        self._key = key
        self._retention = retention_seconds
        self.key_id = key_id(key)
        # session -> (last api_request_id, (id, state) before it, state after it); state = (tool names, history
        # hash, message count). A retry reuses its api_request_id, so it is compared with the state before that id.
        self._prev = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_sessions
        self._max_history = max_history_bytes

    def _h(self, label, data):
        # The label separates segments, so equal bytes in two segments never give equal digests.
        return hmac.digest(self._key, label + b'\0' + data, 'sha256')[:16].hex()

    def _segment(self, label, value, ttls):
        try:
            return self._h(label, _json(_Canon(ttls)(value)))
        except (TypeError, ValueError, RecursionError):
            return None

    def _history(self, messages, ttls):
        canon, left = _Canon(ttls, self._max_history), self._max_history
        out = []
        try:
            for m in messages:
                data = _json(canon(m))
                left -= len(data)
                if left < 0:
                    return None
                out.append(self._h(b'msg', data).encode())
        except (_TooBig, TypeError, ValueError, RecursionError):
            return None
        return out

    def row(self, payload):
        session, request = identifier(payload.get('session_id')), identifier(payload.get('api_request_id'))
        if session is None or request is None:
            return None
        ttls = set()
        system = payload.get('system_prompt')  # a str, or (native Anthropic) a list of text blocks
        system_hash = self._segment(b'system', system, ttls) if type(system) in (str, list) else None
        body = payload.get('request')
        body = body.get('body') if type(body) is dict else None
        tools = body.get('tools', []) if type(body) is dict else None
        tools_hash = self._segment(b'tools', tools, ttls) if type(tools) is list else None
        names = _names(tools) if tools_hash else None
        messages = payload.get('request_messages')
        history = None
        if type(messages) is list:
            if messages and type(messages[0]) is dict and messages[0].get('role') == 'system':
                messages = messages[1:]  # chat-style routes carry the system prompt as message 0
            history = self._history(messages, ttls)
        full = None if history is None else self._h(b'history', b''.join(history))
        state = (names, full, None if history is None else len(history))
        with self._lock:
            last = self._prev.pop(session, None)
            if last is None:
                base_id, base = None, None
            elif last[0] == request:
                base_id, base = last[1]
            else:
                base_id, base = last[0], last[2]
            self._prev[session] = (request, (base_id, base), state)
            while len(self._prev) > self._max:
                self._prev.popitem(last=False)
        base_names, _, base_count = base if base else (None, None, None)
        diff = None
        if names is not None and base_names is not None:
            added, removed = sorted(set(names) - set(base_names)), sorted(set(base_names) - set(names))
            diff = {'added': added[:MAX_NAMES], 'removed': removed[:MAX_NAMES]}
            if len(added) > MAX_NAMES or len(removed) > MAX_NAMES:
                diff['truncated'] = True
            diff = json.dumps(diff, separators=(',', ':'))
        prefix = None
        if history is not None and base_count is not None:
            # Same label as the full history hash: it is compared with the previous request's full hash.
            prefix = self._h(b'history', b''.join(history[:base_count]))
        started = payload.get('started_at')
        started = float(started) if type(started) in (int, float) and 0 <= started < 10**11 else None
        return Fingerprint((session, request, started, self.key_id, system_hash, tools_hash, full, prefix,
                            state[2], base_count if prefix is not None else None,
                            len(tools) if tools_hash else None, diff, time.time() + self._retention,
                            base_id, max(ttls) if ttls else None))


# ---- read side ----

def _gap(a, b):
    if a['ended_at'] is None or b['started_at'] is None:
        return None
    gap = b['started_at'] - a['ended_at']
    return gap if gap >= 0 else None


def _chained(a, b):
    """b's tool diff and history prefix were taken against a (not against a failed attempt or another call)."""
    return b['prev_api_request_id'] is not None and b['prev_api_request_id'] == a['request_id']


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
    if (not _chained(a, b) or None in (a['history_hash'], b['history_prefix_hash'])
            or b['prev_message_count'] != a['message_count']):
        unknown.append('history_rewrite')
    elif a['history_hash'] != b['history_prefix_hash']:
        changed.append('history_rewrite')
    return changed, unknown


def cache_ttl(a, b, ttl=TTL_S):
    """Cache lifetime for the pair: the earlier call's markers (they set how long its entries live), else the later
    call's, else ``ttl``. Returns (seconds, 'request' | 'default')."""
    for row in (a, b):
        if row.get('cache_ttl_s'):
            return row['cache_ttl_s'], 'request'
    return ttl, 'default'


def classify(a, b, ttl=TTL_S):
    """Return (cause, also_changed, gap_s) for call b following call a. Never names a cause without evidence."""
    gap = _gap(a, b)
    changed, _ = _changed(a, b)
    if gap is not None and gap > cache_ttl(a, b, ttl)[0]:
        return 'idle_ttl', changed, gap  # expiry alone explains a full rebuild; hashes are listed, not blamed
    if changed:
        return changed[0], changed[1:], gap
    return 'unknown', [], gap


FINGERPRINT_FIELDS = ('key_id', 'system_hash', 'tools_hash', 'history_hash', 'history_prefix_hash', 'message_count',
                      'prev_message_count', 'tool_count', 'tools_diff', 'prev_api_request_id', 'cache_ttl_s')


def report(db_path, ttl=TTL_S, min_lost=MIN_LOST, limit=50):
    from .diagnose import _sid  # pseudonymous session label, as in `diagnose`

    with reader(db_path) as db:
        if db is None:
            return {'ledger': 'not_initialized'}
        columns = ({r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')}
                   if _has_table(db, 'cache_fingerprints') else set())
        fp = ', '.join(f'f.{c}' if c in columns else f'NULL AS {c}' for c in FINGERPRINT_FIELDS)
        join = ('LEFT JOIN cache_fingerprints f ON f.session_id = r.session_id AND f.api_request_id = r.request_id'
                if columns else '')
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
            used_ttl, ttl_source = cache_ttl(a, b, ttl)
            by_cause[cause]['calls'] += 1
            by_cause[cause]['write_tokens'] += b['cache_write_tokens']
            diff = None
            if b['tools_diff'] and _chained(a, b):  # a diff taken against another call would mislead
                with suppress(ValueError):
                    diff = json.loads(b['tools_diff'])
            busts.append({'session': _sid(sid), 'request_id': b['request_id'], 'started_at': b['started_at'],
                          'model': b['model'], 'cause': cause, 'also_changed': also,
                          'gap_s': None if gap is None else round(gap, 1), 'ttl_s': used_ttl,
                          'ttl_source': ttl_source, 'lost_read_tokens': lost,
                          'cache_write_tokens': b['cache_write_tokens'], 'tool_diff': diff})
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
             f"({data['fingerprint_rows']}/{data['main_calls']} calls fingerprinted; default ttl {data['ttl_s']}s)"]
    lines += [f"  {c:<16} calls {v['calls']:>4}  write {v['write_tokens']:>10,}" for c, v in data['by_cause'].items()]
    lines += [f"  {b['session']} {b['cause']:<15} lost~{b['lost_read_tokens']:,} write {b['cache_write_tokens']:,}"
              f"{' also ' + ','.join(b['also_changed']) if b['also_changed'] else ''}" for b in data['top'][:10]]
    if not data['fingerprint_rows']:
        lines.append('  no fingerprints: run `tokenscope cachebust on`, restart Hermes; only idle_ttl can be named from timing.')
    return '\n'.join(lines)
