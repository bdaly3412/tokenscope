"""Read-only Claude Code transcript source (docs/claude-code.md).

Usage rows: one ``tokenscope.usage.v1`` event per API response, written through ``sdk.record_files`` as agent
``claude-code`` (idempotent on ``event_id``). Tool results: ``load_tool_results`` has the shape of
``sources.load_tool_results`` and is computed at report time, never stored. Invariants: transcripts are only read;
no prompt, reply, tool content, path, command line or file name is written anywhere (a Read path and Bash family
live in memory for one report); unreadable or unknown lines are skipped and counted, errors never echo content.
"""

import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter
from contextlib import closing, nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path

from . import core, fanout, sdk, sources
from .sources import _words, command_family, distinctive

AGENT = 'claude-code'
SHELLS = ('Bash', 'PowerShell')
COMPACT = 'compact_boundary'
IN_PROGRESS = 120  # seconds: a transcript modified this recently may hold a response that is still streaming


def default_dir(arg=None):
    """Transcript directory: --claude-dir, else $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects. A directory
    that has a ``projects`` child (a Claude config dir) resolves to that child."""
    base = Path(arg) if arg else Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
    return base / 'projects' if (base / 'projects').is_dir() or not arg else base


def _s(v):
    """``v`` if it is a str, else None: transcript values are untrusted and may be any JSON type."""
    return v if type(v) is str else None


_isjunction = getattr(os.path, 'isjunction', lambda p: False)  # Python 3.12+; older: junctions are not detected


def transcripts(claude_dir, skipped=None, suffixes=('.jsonl',), sessions=None):
    """Every ``*.jsonl`` under the directory: ``<slug>/<session>.jsonl`` and ``<slug>/<session>/subagents/*.jsonl``.
    Symlinks and junctions (files or directories) and anything resolving outside the directory are not followed;
    they are counted in ``skipped['link']``, unreadable directories in ``skipped['unreadable_dir']``. ``sessions``: only the
    files named after one of these, the others are not looked at."""
    skipped = Counter() if skipped is None else skipped
    root = Path(claude_dir)
    try:
        real = root.resolve()
    except (OSError, RuntimeError):
        skipped['unreadable_dir'] += 1
        return []

    def link(path):
        return os.path.islink(path) or _isjunction(path)

    def escapes(path):  # also catches junctions on Python < 3.12, where isjunction is missing
        try:
            return not Path(path).resolve().is_relative_to(real)
        except (OSError, RuntimeError):
            return True

    found = []
    for here, dirs, names in os.walk(root, followlinks=False, onerror=lambda e: skipped.update(['unreadable_dir'])):
        kept = [d for d in dirs if not (link(os.path.join(here, d)) or escapes(os.path.join(here, d)))]
        skipped['link'] += len(dirs) - len(kept)
        dirs[:] = kept
        for n in names:
            if not n.endswith(suffixes) or sessions is not None and os.path.splitext(n)[0] not in sessions:
                continue
            path = Path(here, n)
            try:
                if link(path):  # one that is no link is inside, as its directory is
                    skipped['link'] += 1
                elif path.is_file():
                    found.append(path)
            except (OSError, RuntimeError):
                skipped['unreadable_file'] += 1
    return sorted(found)


MAX_LINE = 16 * 1024 * 1024  # characters; a longer transcript line is skipped without being held in memory


_BLOB = '{"type":"api-request-blob","sessionId":"'
_HOLE = '\0\ufeff'  # before the first line after a power cut (the end of the file reads as NUL bytes), and a byte order mark


def _lines(path, skipped, keep=None, opener=open):
    """JSON objects of one transcript, streamed (only lines containing a ``keep`` substring, if given). Corrupt, oversize or non-object lines are counted, never shown."""
    try:
        with opener(path, encoding='utf-8', errors='replace') as fh:
            while raw := fh.readline(MAX_LINE):
                if not raw.endswith('\n') and len(raw) >= MAX_LINE:
                    while (chunk := fh.readline(1 << 20)) and not chunk.endswith('\n'):
                        pass  # drain the rest of the line
                    skipped['oversize_line'] += 1
                    continue
                if not raw.strip():
                    continue
                if raw.startswith(_BLOB) and raw.endswith('}\n'):
                    # a stored request body, tens of megabytes of them: no report reads more than whose it is
                    sid = raw[len(_BLOB):raw.find('"', len(_BLOB))]
                    if '\\' not in sid:  # an escaped id is left to the parser
                        if not keep:
                            yield {'type': 'api-request-blob', 'sessionId': sid}
                        continue
                if keep and not any(k in raw for k in keep):
                    continue
                try:
                    obj = json.loads(raw.lstrip(_HOLE) if raw[0] in _HOLE else raw)
                except (ValueError, RecursionError):
                    obj = None
                if type(obj) is dict:
                    yield obj
                else:
                    skipped['corrupt_line'] += 1
    except OSError:
        skipped['unreadable_file'] += 1


def _epoch(text):
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def _int(v):
    return v if type(v) is int and v >= 0 else None


PARTS = ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')
SPLIT = ('ephemeral_5m_input_tokens', 'ephemeral_1h_input_tokens')  # under usage.cache_creation: the write's TTL split


def _split(usage):
    cc = usage.get('cache_creation')
    return [_int(cc.get(k)) for k in SPLIT] if type(cc) is dict else [None, None]


def _event_id(rid, mid):
    return 'cc-' + hashlib.sha256(f'{rid or ""}\n{mid or ""}'.encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def _event(obj, ts):
    """Partial event for an assistant line (key = (message.id, requestId)); unknown parts stay None. ``_p`` holds
    the three input parts until ``_final`` sums them."""
    msg, usage = obj['message'], obj['message']['usage']
    rid, mid = _s(obj.get('requestId')), _s(msg.get('id'))
    return {'event_id': _event_id(rid, mid), 'request_id': sdk.request_hash(rid) if rid else None, 'model': _s(msg.get('model')), 'session_id': _s(obj.get('sessionId')),
            'started_at': ts, 'output_tokens': _int(usage.get('output_tokens')), '_p': [_int(usage.get(k)) for k in PARTS],
            '_w': _split(usage)}


def _claim(claims, obj):
    """Note which session says it made this line's response: {session: said by its own line}. A branched session copies its
    parent's lines under its own id and names the parent in ``forkedFrom``."""
    fork = obj.get('forkedFrom')
    origin = _s(fork.get('sessionId')) if type(fork) is dict else None
    sid = origin or _s(obj.get('sessionId'))
    if sid:
        claims[sid] = claims.get(sid) or not origin


def _owner(claims):
    """The session that made the response, or None when lines name several without saying which copied it."""
    own = [sid for sid, itself in claims.items() if itself] or list(claims)
    return own[0] if len(own) == 1 else None


def _fill(a, b):
    """``a`` with its unknown counts taken from ``b``, or None if a count known in both differs."""
    if any(None not in pair and pair[0] != pair[1] for pair in zip(a, b)):
        return None
    return [y if x is None else x for x, y in zip(a, b)]


def _merge(old, e):
    """Fold another line/file of the same response into ``old``: first timestamp, largest known output_tokens, any
    identifier the earlier lines lacked. Input parts are filled in only from a copy that agrees on every part both know.
    Copies that disagree are never mixed: one is kept with its own cache-write split, the first unless only the other
    has all parts."""
    old['started_at'] = min(old['started_at'], e['started_at'])
    old['output_tokens'] = max((n for n in (old['output_tokens'], e['output_tokens']) if n is not None), default=None)
    parts = _fill(old['_p'], e['_p'])
    if parts is not None:
        split = _fill(old['_w'], e['_w']) or old['_w']
        adds_up = (s for s in (old['_w'], e['_w'], split) if None not in s and sum(s) == parts[2])
        old['_p'], old['_w'] = parts, next(adds_up, split)
    elif None in old['_p'] and None not in e['_p']:
        old['_p'], old['_w'] = e['_p'], e['_w']
    for k in ('model', 'session_id'):
        old[k] = old[k] if old[k] is not None else e[k]
    if not any(old.get(k) is not None for k in core.SETUP_FIELDS):  # one line's setup, never a mix of two
        old.update((k, e[k]) for k in core.SETUP_FIELDS if k in e)


def _final(e):
    parts, split = e.pop('_p'), e.pop('_w')
    if None in split or parts[2] is None or sum(split) != parts[2]:
        split = [None, None]  # a half split, or one that does not add up to a known total, is not trusted; the total stays
    return {'agent': AGENT, 'outcome': 'success', 'provider': 'anthropic', **e,
            'input_tokens': None if None in parts else sum(parts), 'cached_input_tokens': parts[1],
            'cache_write_tokens': parts[2], 'cache_write_5m_tokens': split[0], 'cache_write_1h_tokens': split[1]}


class _Setup:
    """How Claude Code was set up at each point of one transcript (docs/claude-code.md, "Setup"). What no line said is unknown."""

    def __init__(self, key):
        self.key, self.mode, self.names, self.tools, self.memory, self.hash = key, None, None, None, None, None

    def read(self, obj):
        """Take in a line that is not a response. Names and texts stay in memory: only a count and a keyed hash are kept."""
        self.mode = _s(obj.get('permissionMode')) or self.mode
        att = obj.get('attachment')
        kind = att.get('type') if type(att) is dict else None
        if kind == 'deferred_tools_delta':
            self.names = (self.names or set()).union(_strs(att.get('addedNames'))).difference(_strs(att.get('removedNames')))
        elif kind == 'prompt_snapshot' and type(att.get('tools')) is list:
            self.tools = {_s(t.get('name')) or '' for t in att['tools'] if type(t) is dict}
        elif kind == 'instructions' and type(att.get('files')) is list:
            if self.memory is None or att.get('changed') is not True:
                self.memory = {}
            for name in _strs(att.get('removed')):
                self.memory.pop(name, None)
            # the user's own CLAUDE.md files; a project's belong to the project, and automatic memory changes by itself
            self.memory.update((_s(f.get('path')), _s(f.get('content')) or '') for f in att['files']
                               if type(f) is dict and f.get('type') == 'User')
            texts = '\n'.join(sorted(self.memory.values()))
            self.hash = sdk.setup_hash('instructions', texts, self.key) if texts else 'none'

    def at(self, obj):
        """The setup fields of a response line."""
        listed = None if self.names is None and self.tools is None else (self.names or set()) | (self.tools or set())
        word = lambda name, value: sdk.setup_word(name, value, self.key)  # noqa: E731
        ttl = _s(obj.get('promptCacheRequested'))
        return {'agent_version': word('agent_version', obj.get('version')), 'effort': word('effort', obj.get('effort')),
                'permission_mode': word('permission_mode', self.mode), 'cache_ttl': ttl if ttl in ('5m', '1h') else None,
                'mcp_servers': None if listed is None else len({n.split('__')[1] for n in listed if n.startswith('mcp__') and n.count('__') > 1}),
                'instructions': self.hash}


def _file_events(path, skipped, found, claims, key, name, holders):
    """Fold one file's assistant lines into ``found`` {event_id: event}, and who made them into ``claims`` {event_id: _claim}. ``holders``
    gets ``name``, the file's, for each. Repeated lines of one response (same
    message.id + requestId; one per content block, output_tokens grows while streaming) merge into one event. Returns
    the event_id of the file's last response (the one that may still be streaming)."""
    last, setup = None, _Setup(key)
    for obj in _lines(path, skipped):
        msg = obj.get('message')
        if obj.get('type') != 'assistant' or type(msg) is not dict:
            setup.read(obj)
            continue
        usage = msg.get('usage')
        if type(usage) is not dict or not any(_int(usage.get(k)) is not None for k in (*PARTS, 'output_tokens')):
            skipped['no_usage'] += 1
        elif (_s(msg.get('model')) or '').startswith('<'):
            skipped['synthetic_model'] += 1
        elif not (_s(obj.get('requestId')) or _s(msg.get('id'))):
            skipped['no_response_id'] += 1
        elif (ts := _epoch(obj.get('timestamp'))) is None:
            skipped['bad_timestamp'] += 1
        else:
            e = {**_event(obj, ts), **setup.at(obj)}
            last = e['event_id']
            _claim(claims.setdefault(last, {}), obj)
            files = holders.setdefault(last, [])
            if name not in files[-1:]:
                files.append(name)
            if e['event_id'] in found:
                skipped['merged_repeat_lines'] += 1  # informational: not a lost call
                _merge(found[e['event_id']], e)
            else:
                found[e['event_id']] = e
    return last


def ingest(claude_dir, home=None, since_days=None, dry_run=False, now=None, changed=False):
    """Scan, map and (unless dry_run) record. Returns counts only. Responses merge across files before dedupe; the
    newest response of a file modified within IN_PROGRESS seconds may still be streaming and is left for a later run.
    ``changed``: skip the files that match the checkpoint of an earlier run. A file with a response left for later is never
    in it, and one that grew is read again, so a response stored mid-stream is still completed."""
    now = now or time.time()
    since = now - since_days * 86400 if since_days else None
    skipped, found, claims, deferred = Counter(), {}, {}, set()
    holders = {}  # response: the files that hold it, by their name in the checkpoint
    key = sdk.setup_key(home, AGENT, dry_run)
    files, marks = transcripts(claude_dir, skipped), {}
    done = sdk.load_checkpoint(home, AGENT, now) if changed else {}
    for path in files:
        name, mark, bad = sdk.file_key(path, claude_dir), None, skipped['unreadable_file']
        with suppress(OSError):  # reading it says what is wrong
            mark = sdk.file_mark(path)  # before the read: what is written during it is read next time
        if mark is None or done.get(name) != mark:
            last = _file_events(path, skipped, found, claims, key, name, holders)
            try:
                if last and abs(now - path.stat().st_mtime) < IN_PROGRESS:  # later than that: a clock that was ahead
                    deferred.add(last)
                    continue
            except OSError:
                skipped['unreadable_file'] += 1
        if mark and skipped['unreadable_file'] == bad:
            marks[name] = mark
    skipped['in_progress'] = len(deferred & found.keys())
    for eid in deferred:  # a branch that also holds it is read again, as the file it was left for may be gone by then
        for name in holders[eid]:
            marks.pop(name, None)
    events, early = [], []
    for eid, e in found.items():
        if eid in deferred:
            continue
        e = _final(dict(e, session_id=_owner(claims[eid])))
        if since is not None and e['started_at'] < since:  # judged on the response's first line, never mid-response
            skipped['before_since'] += 1
            early.append(e)
            continue
        try:
            sdk.validate(e)
            events.append(e)
        except ValueError:
            skipped['rejected_invalid'] += 1
    out, upgraded, issues = {}, 0, []
    stored = sdk.ingest_files(AGENT, events, home, out, skipped, folder=claude_dir, since=since, dry_run=dry_run, now=now, early=early)
    if stored:  # some were already stored: complete any that were stored mid-stream
        try:
            upgraded = _upgrade(stored, home)
        except (OSError, sqlite3.Error) as exc:  # the new rows are committed; report, don't fail
            upgraded = None
            issues.append(f'upgrade skipped: {type(exc).__name__}')
    if not dry_run and since is None and not issues:
        sdk.save_checkpoint(home, AGENT, marks)
    merged = skipped.pop('merged_repeat_lines', 0)  # repeated lines of one response: informational, not skipped calls
    skipped = {k: v for k, v in sorted(skipped.items()) if v}
    return {'files': len(files), 'merged_lines': merged, **out, 'upgraded': upgraded, 'skipped': skipped,
            'dry_run': dry_run, **({'issues': issues} if issues else {})}


# A stored response is only ever completed, never rewritten: output_tokens grows while a response streams, so a larger
# value is the more complete one. The input group (total, cache read, cache write) is filled only as a whole: when the
# stored total is unknown and the event's is known, so a known total never gains parts that do not add up to it and an
# event without a total changes nothing in the group. The cache-write split is whichever adds up to the resulting write
# total, the stored one first, else unknown (a NULL half or total matches nothing). Only that fill may replace a known
# part (a stored split that never added up is also dropped when the output grows), and no row is added. Re-running ingest stays idempotent and an older copy of a transcript cannot undo a later run.
_GROW = '(:out IS NOT NULL AND (output_tokens IS NULL OR output_tokens < :out))'
_FILL = '(input_tokens IS NULL AND :inp IS NOT NULL)'
_WRITE = f'(CASE WHEN {_FILL} THEN :write ELSE cache_write_tokens END)'  # the write total after this update
_UPGRADE = f"""UPDATE requests SET
    output_tokens = CASE WHEN {_GROW} THEN :out ELSE output_tokens END,
    input_tokens = CASE WHEN {_FILL} THEN :inp ELSE input_tokens END,
    cached_input_tokens = CASE WHEN {_FILL} THEN :cached ELSE cached_input_tokens END,
    cache_write_tokens = {_WRITE},
    cache_write_5m_tokens = CASE {_WRITE} WHEN cache_write_5m_tokens + cache_write_1h_tokens THEN cache_write_5m_tokens
                                          WHEN :w5 + :w1 THEN :w5 END,
    cache_write_1h_tokens = CASE {_WRITE} WHEN cache_write_5m_tokens + cache_write_1h_tokens THEN cache_write_1h_tokens
                                          WHEN :w5 + :w1 THEN :w1 END
WHERE event_id = :id AND ({_GROW} OR {_FILL}
    OR (cache_write_5m_tokens IS NULL AND cache_write_1h_tokens IS NULL AND {_WRITE} = :w5 + :w1))"""
_UPGRADE_BATCH = 500  # statements per transaction: a re-ingest of a long history never holds the writer lock long


def _upgrade(events, home):
    """Complete already-stored rows of these events (see _UPGRADE); returns how many rows changed. Only events that
    pass ``sdk.validate`` are used, and only their normalised fields."""
    path = sdk.ledger_path(sources.hermes_home(home), AGENT)
    if not path.is_file():
        return 0
    params = []
    for event in events:
        try:
            e = sdk.validate(event)
        except ValueError:
            continue
        params.append({'id': e['event_id'], 'out': e['output_tokens'], 'inp': e['input_tokens'],
                       'cached': e['cached_input_tokens'], 'write': e['cache_write_tokens'],
                       'w5': e['cache_write_5m_tokens'], 'w1': e['cache_write_1h_tokens']})
    if not params:
        return 0
    changed = 0
    with closing(core.connect_writer(path)) as db:
        max_bytes = core.max_ledger_bytes(db)
        for i in range(0, len(params), _UPGRADE_BATCH):
            with core.writer_transaction(db):
                for p in params[i:i + _UPGRADE_BATCH]:
                    changed += db.execute(_UPGRADE, p).rowcount
                if changed:
                    core.admit(db, path.resolve(), max_bytes, reserve=core.HEALTH_RESERVE)
        with suppress(OSError, sqlite3.Error):  # housekeeping only, as in sdk.record_many
            core.maintain(db, path.resolve(), max_bytes)
    return changed


# --- completing rows of the other adapters (Codex, OpenCode) ------------------------------------------------------

INPUT_GROUP = ('input_tokens', 'cached_input_tokens', 'cache_write_tokens')
_FILLABLE = ('model', 'provider', 'session_id', 'turn_id', 'ended_at', 'first_chunk_at', 'finish_reason')
_STORED = (*INPUT_GROUP, 'output_tokens', 'reasoning_tokens', 'model', 'provider', 'session_id', 'turn_id', 'ended_at',
           'error_type', 'status_code', 'outcome', 'started_at')


def combine(old, new):
    """``old`` (a new dict) completed by ``new``, two observations of one response: unknowns are filled, output_tokens may
    only grow (a finished stream), nothing known is lowered or erased. Input counts are filled only from an observation
    that agrees on every input count both know, and only while cache reads plus writes fit in the total."""
    out = dict(old)
    parts = _fill([old.get(k) for k in INPUT_GROUP], [new.get(k) for k in INPUT_GROUP])
    if parts is not None and (parts[0] is None or (parts[1] or 0) + (parts[2] or 0) <= parts[0]):
        out.update(zip(INPUT_GROUP, parts))
    was, now = old.get('output_tokens'), new.get('output_tokens')
    grown = now is not None and (was is None or now > was)
    if grown:
        out['output_tokens'] = now
    think, more = old.get('reasoning_tokens'), new.get('reasoning_tokens')
    if more is not None and (think is None or grown and more > think):
        if out.get('output_tokens') is None or more <= out['output_tokens']:
            out['reasoning_tokens'] = more
    for k in _FILLABLE:
        if out.get(k) is None and new.get(k) is not None:
            if k != 'ended_at' or out.get('started_at') is None or new[k] >= out['started_at']:
                out[k] = new[k]
    if old.get('outcome') == new.get('outcome') and old.get('outcome') != 'success':
        for k in ('error_type', 'status_code'):
            if out.get(k) is None and new.get(k) is not None:
                out[k] = new[k]
    return out


def complete(events, home):
    """Fill the stored rows of these events with what a later read knows (see ``combine``); returns how many rows
    changed. No row is added, so repeating it is safe."""
    changed, batches = 0, {}
    for event in events:
        with suppress(ValueError):
            e = sdk.validate(event)
            e['outcome'] = sdk.LEDGER_OUTCOME[e['outcome']]  # the word the ledger stores
            batches.setdefault(e['agent'], []).append(e)
    for agent, rows in batches.items():
        path = sdk.ledger_path(sources.hermes_home(home), agent)
        if path.is_file():
            changed += _complete(path, rows)
    return changed


def _complete(path, events):
    changed = 0
    select = (f"SELECT {', '.join('r.' + k for k in _STORED)}, t.first_chunk_at, t.finish_reason FROM requests r "
              'LEFT JOIN request_timing t ON t.event_id = r.event_id WHERE r.event_id = ?')
    columns = [k for k in _STORED if k not in ('outcome', 'started_at')]
    update = f"UPDATE requests SET {', '.join(k + ' = ?' for k in columns)} WHERE event_id = ?"
    with closing(core.connect_writer(path)) as db:
        max_bytes = core.max_ledger_bytes(db)
        for i in range(0, len(events), _UPGRADE_BATCH):
            with core.writer_transaction(db):
                wrote = 0
                for e in events[i:i + _UPGRADE_BATCH]:
                    row = db.execute(select, (e['event_id'],)).fetchone()
                    if row is None:
                        continue
                    old = dict(zip((*_STORED, 'first_chunk_at', 'finish_reason'), row))
                    new = combine(old, e)
                    if new == old:
                        continue
                    db.execute(update, [new[k] for k in columns] + [e['event_id']])
                    if (new['first_chunk_at'], new['finish_reason']) != (old['first_chunk_at'], old['finish_reason']):
                        db.execute('INSERT OR REPLACE INTO request_timing VALUES (?, ?, ?)',
                                   (e['event_id'], new['first_chunk_at'], new['finish_reason']))
                    wrote += 1
                if wrote:
                    core.admit(db, path.resolve(), max_bytes, reserve=core.HEALTH_RESERVE)
                changed += wrote
        with suppress(OSError, sqlite3.Error):  # housekeeping only, as in sdk.record_many
            core.maintain(db, path.resolve(), max_bytes)
    return changed


# --- session metadata (report time, in memory only) -----------------------------------------------------------

_MAIN = {}  # (directory, session id) -> (transcript path, (size, mtime), ids): a poll re-reads only a file that changed


_GONE = {}  # (directory, session id) -> when its transcript was last not found
GONE_S = 60  # a poll does not list the whole folder again for this long; a transcript that appears is seen after it


def main_calls(claude_dir, sid):
    """Event ids and request hashes of the responses in the session's own transcript, not in its subagents' files, or
    None when that transcript is not there."""
    key = (str(claude_dir), sid)
    path, stamp, ids = _MAIN.get(key, (None, None, None))
    if path is None:
        if time.monotonic() - _GONE.get(key, -GONE_S) < GONE_S:
            return None
        path = next((p for p in transcripts(claude_dir, None, ('.jsonl',), {sid}) if p.parent.name != 'subagents'), None)
        if path is None:
            if len(_GONE) >= 1024:
                _GONE.clear()
            _GONE[key] = time.monotonic()
            return None
    try:
        st = path.stat()
    except OSError:
        _MAIN.pop(key, None)
        return None
    if stamp != (st.st_size, st.st_mtime_ns):
        stats, ids = Counter(), set()
        for obj in _lines(path, stats, ('"assistant"',)):
            msg = obj.get('message')
            if obj.get('type') == 'assistant' and type(msg) is dict and obj.get('isSidechain') is not True:  # older builds
                rid, mid = _s(obj.get('requestId')), _s(msg.get('id'))
                ids.add(_event_id(rid, mid))
                if rid:
                    ids.add(sdk.request_hash(rid))
        if stats['unreadable_file']:
            return None
        if len(_MAIN) >= 64:
            _MAIN.clear()
        _MAIN[key] = (path, (st.st_size, st.st_mtime_ns), ids)
    return ids


_META = threading.Lock()


def session_meta(claude_dir, wanted):
    """{session id: dict(cwd, parent, parent_known)} from the main transcript of each wanted session. A subagent's calls
    carry its parent's session id, so there is no child session to name."""
    out, cache = {}, sources.file_cache()
    with nullcontext() if cache is None else _META:  # hundreds of small reads: threads doing them side by side are far slower
        for path in transcripts(claude_dir, sessions=wanted):
            if path.parent.name == 'subagents':
                continue
            state = None if cache is None else sources.file_state(path)  # an empty cache is false
            cwd = cache.get_or_compute(('cwd', state), lambda path=path: _cwd(path)) if state else _cwd(path)
            if cwd:
                out[path.stem] = dict(cwd=cwd, parent=None, parent_known=False)
    return out


def _cwd(path):
    """The folder the first line that names one gives, or ''."""
    return next((obj['cwd'] for obj in _lines(path, Counter(), ('"cwd"',)) if _s(obj.get('cwd'))), '')


def run(args):
    """CLI handler for ``tokenscope ingest claude-code``."""
    try:
        out = ingest(default_dir(args.claude_dir), args.home, args.since, args.dry_run)
    except (OSError, sqlite3.Error) as exc:
        print(f'tokenscope ingest claude-code: could not write ledger: {core.why(exc)}', file=sys.stderr)
        return 2
    except ValueError:  # an invalid TOKENSCOPE_MAX_BYTES / TOKENSCOPE_RETENTION_SECONDS setting; fixed text, never event data
        print('tokenscope ingest claude-code: invalid TOKENSCOPE_MAX_BYTES or TOKENSCOPE_RETENTION_SECONDS setting',
              file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        skips = ', '.join(f'{k} {v}' for k, v in out['skipped'].items()) or 'none'
        print(f"files {out['files']}, calls {out['calls']}, written {out['written']}, "
              f"duplicates {out['duplicates']}, skipped: {skips}" + (' (dry run: nothing written)' if args.dry_run else '') + sdk.full_text(out))
    return 0


# --- tool results (report time, in memory only) ---------------------------------------------------------------

def _text(content):
    """(text, images) of a tool_result content: a string, or a list whose text parts are joined."""
    if isinstance(content, str):
        return content, 0
    parts = content if isinstance(content, list) else []
    return ('\n'.join(p['text'] for p in parts if type(p) is dict and type(p.get('text')) is str),
            sum(type(p) is dict and p.get('type') == 'image' for p in parts))


def _dump(v):
    try:
        return json.dumps(v)
    except (ValueError, RecursionError, TypeError):
        return ''


def named_for(path, sessions):
    """Whether a transcript, or a subagent's, has the name of one of these sessions. A branched session's file repeats lines of its
    parent, which the parent's own file has too."""
    return (path.parent.parent.name if path.parent.name == 'subagents' else path.stem) in sessions


def load_tool_results(claude_dir, since=None, big_tokens=20_000, stats=None, read=None, sessions=None):
    """One dict per tool_result block, as ``sources.load_tool_results``: session, tool, chars, ts, later_calls
    (deduped assistant API calls after it in the same context, up to a compaction boundary), bounded (such a
    boundary exists), path (Read file_path, forward slashes), family (shell tools), unreferenced (results >=
    big_tokens: no later assistant text/tool input shares a distinctive identifier). A subagent is its own
    context (session = '<sessionId>:<agentId>'). ``stats`` (a Counter) gets 'images', 'corrupt_line', 'oversize_line', 'link'.
    ``read``, a set, receives the session ids whose lines were read. A file last written over a day before ``since``
    cannot hold a result of the window and is not opened. ``sessions``: only the transcripts ``named_for`` them."""
    stats = Counter() if stats is None else stats
    paths = []
    for path in transcripts(claude_dir, stats):
        if sessions is not None and not named_for(path, sessions):
            continue
        if since is not None:
            try:
                if path.stat().st_mtime < since - 86400:
                    continue
            except OSError:
                pass  # opening it says what is wrong
        paths.append(path)
    out = []
    for rows, seen, counted in _results(paths, since, big_tokens):
        out += rows
        stats.update(counted)
        if read is not None:
            read.update(seen)
    return out


def _results(paths, since, big_tokens):
    """``_file_results`` of each path. Where scans are shared, a file is read for all windows at once and kept until it
    changes, and ``since`` is applied here: nothing a row says depends on where a window starts."""
    cache = sources.file_cache()
    if cache is None:
        return fanout.each(_file_results, paths, since, big_tokens)
    keys = [(sources.file_state(p), big_tokens) for p in paths]
    found = [cache.peek(k) for k in keys]
    if None in found:  # else there is nothing to wait for: another range may be read for long, and others wait for this answer
        with fanout.ONE:  # whoever waits here finds what was read meanwhile
            keys = [(sources.file_state(p), big_tokens) for p in paths]
            found = [cache.peek(k) for k in keys]
            missing = [i for i, hit in enumerate(found) if hit is None]
            for i, value in zip(missing, fanout.each(_file_results, [paths[i] for i in missing], None, big_tokens)):
                found[i] = value
                if keys[i][0] is not None and not value[2]['unreadable_file']:
                    cache.put(keys[i], value)
    # copies: callers add to their rows
    return [([dict(r) for r in rows if since is None or (r['ts'] or 0) >= since], seen, counted) for rows, seen, counted in found]


def _file_results(path, since, big_tokens):
    """(tool results, session ids read, skip counts) of one transcript."""
    stats, out, read = Counter(), [], set()
    ctx, uses, calls = {}, {}, set()  # ctx key -> [epoch, calls in epoch {epoch: n}]; tool_use id -> (name, path, family)
    agent = path.stem if path.parent.name == 'subagents' else ''
    pending, rows = {}, []  # ctx -> [(row, remaining ids, seen)]; (row, ctx, epoch, n_at_result)
    for obj in _lines(path, stats):
        kind, msg = obj.get('type'), obj.get('message')
        key = (_s(obj.get('sessionId')) or 'unknown', agent)  # not obj['agentId']: some user lines of a subagent file lack it
        st = ctx.setdefault(key, [0, Counter()])
        read.add(key[0])
        if kind == 'system' and obj.get('subtype') == COMPACT or obj.get('isCompactSummary') is True:
            st[0] += 1
        elif kind == 'assistant' and type(msg) is dict:
            content = msg.get('content')
            blocks = [b for b in content if type(b) is dict] if isinstance(content, list) else []
            for b in blocks:
                if b.get('type') == 'tool_use' and type(b.get('id')) is str:
                    arg = b.get('input') if type(b.get('input')) is dict else {}
                    name = _s(b.get('name')) or 'unknown'
                    p = arg.get('file_path') if name == 'Read' else None
                    fam = command_family(arg.get('command')) if name in SHELLS else None
                    uses[b['id']] = (name, p.replace('\\', '/') if type(p) is str else None, fam)
            call = (_s(msg.get('id')), _s(obj.get('requestId')))
            if not ((_s(msg.get('model')) or '').startswith('<') or call == (None, None)) \
                    and (key, call) not in calls:
                calls.add((key, call))
                st[1][st[0]] += 1
            if pending.get(key):
                text = ' '.join(_s(b.get('text')) or _dump(b.get('input')) for b in blocks
                                if b.get('type') in ('text', 'tool_use')).replace('\\\\', '/').replace('\\', '/').lower()
                words = _words(text)
                for item in list(pending[key]):
                    item[2] = True
                    if item[1] & words:
                        item[0]['unreferenced'] = False
                        pending[key].remove(item)
        elif kind == 'user' and type(msg) is dict and isinstance(msg.get('content'), list):
            ts = _epoch(obj.get('timestamp'))
            for b in msg['content']:
                if type(b) is not dict or b.get('type') != 'tool_result':
                    continue
                text, images = _text(b.get('content'))
                stats['images'] += images
                name, p, fam = uses.get(_s(b.get('tool_use_id')), ('unknown', None, None))
                if since is not None and (ts or 0) < since:
                    continue
                row = dict(session=f'{key[0]}:{key[1]}' if key[1] else key[0], tool=name, chars=len(text), ts=ts,
                           later_calls=0, bounded=False, path=p)
                if fam is not None:
                    row['family'] = fam
                if images:
                    row['images'] = images
                if len(text) // 4 >= big_tokens:
                    ids = set(distinctive(text))
                    row['unreferenced'] = None
                    if len(ids) >= 3:
                        pending.setdefault(key, []).append([row, ids, False])
                rows.append((row, key, st[0], st[1][st[0]]))
    for item in (i for items in pending.values() for i in items):
        item[0]['unreferenced'] = None if not item[2] else True
    for row, key, epoch, n in rows:
        st = ctx[key]
        row['later_calls'] = st[1][epoch] - n
        row['bounded'] = st[0] > epoch
        out.append(row)
    return out, read, stats


# --- what each context held and what was loaded into it (report time, in memory only) ------------------------------

# `attachment` lines name what Claude Code added to a context. Attachment type -> (kind, names field, texts field).
_LISTINGS = {'deferred_tools_delta': ('tools', 'addedNames', 'addedLines'),
             'agent_listing_delta': ('agents', 'addedTypes', 'addedLines'),
             'mcp_instructions_delta': ('mcp_servers', 'addedNames', 'addedBlocks')}
_SKILL_LINE = re.compile(r'- ([A-Za-z0-9_.:-]{1,200})(?:: |$)')
_COMMAND = re.compile(r'<command-name>/?([A-Za-z0-9_.:-]{1,200})</command-name>')
_CONTEXT_KEEP = ('"assistant"', '"attachment"', COMPACT, 'isCompactSummary', '<command-name>', '"api-request"', '"api-request-shape"')
# Attachments whose text goes to the model but is no listing. Type -> field.
_NOTES = {'sandbox_instructions': 'content', 'auto_mode_rules': 'text', 'model': 'text', 'session_context': 'context',
          'hook_additional_context': 'content'}


def _strs(v):
    return [x for x in v if type(x) is str] if type(v) is list else []


def listed_names(text):
    """{name: characters} of a `- name: description` listing; lines without a name belong to the one above."""
    sizes, name = {}, None
    for line in text.split('\n'):
        hit = _SKILL_LINE.match(line)
        name = hit.group(1) if hit else name
        if name is not None:
            sizes[name] = sizes.get(name, 0) + len(line) + 1
    return sizes


def _listed(att):
    """(kind, characters added to the context, {name: characters}) of one attachment, or None when it is not a kind read
    here. Memory files have no name: their paths are private."""
    kind = _s(att.get('type'))
    if kind in _LISTINGS:
        what, names, texts = _LISTINGS[kind]
        names, texts = _strs(att.get(names)), _strs(att.get(texts))
        paired = len(names) == len(texts)
        return what, sum(map(len, texts or names)), {n: len(texts[i]) if paired else None for i, n in enumerate(names)}
    if kind == 'skill_listing' and _s(att.get('content')):
        return 'skills', len(att['content']), listed_names(att['content'])
    if kind == 'instructions':  # the CLAUDE.md and memory files a session starts with
        files = att.get('files')
        size = sum(len(_s(f.get('content')) or '') for f in files if type(f) is dict) if type(files) is list else 0
        return ('memory_files', size, {}) if size else None
    if kind == 'nested_memory':
        inner = att.get('content')
        text = _s(inner.get('content')) if type(inner) is dict else _s(inner)
        return ('memory_files', len(text), {}) if text else None
    if kind in _NOTES:
        note = att.get(_NOTES[kind])
        size = sum(map(len, [note] if type(note) is str else _strs(note)))
        return ('instructions', size, {}) if size else None
    return None


def new_context(session):
    """What a session file says about one context, for `composition`. Sizes are characters.

    - ``loaded`` [(kind, ts, chars, {name: chars})]: listings and instructions that entered as text.
    - ``defined`` [dict(component, name, chars, ts, until, lasting)]: system prompt blocks and tool definitions, sent from
      ``ts`` and, when they were taken out again, up to ``until``. ``lasting``: a compaction does not remove it.
    - ``changes`` [(ts, cause, tool diff or None)]: a recorded change of the system prompt or the tools between requests.
    - ``start``: what the first request held. ``chars`` of everything recorded, ``sized`` False when a part has no recorded
      size, ``by`` the time of its response (None until it is seen), ``missing`` the parts the source does not record."""
    return dict(session=session, compactions=[], loaded=[], defined=[], changes=[], mixed=False, complete=True,
                start=dict(chars=0, sized=True, by=None, missing=[]))


def digest(text):
    return hashlib.sha256(text.encode('utf-8', 'replace')).digest()


def _shape(shape):
    """{component: {(name, digest): characters}} of a recorded request's system prompt and tools. A deferred tool is not in
    the prompt until it is looked up, and a cache marker is not content."""
    system, tools = shape.get('system'), shape.get('tools')
    texts = [system] if type(system) is str else [_s(b.get('text')) or '' for b in system if type(b) is dict] if type(system) is list else []
    out = {'system prompt': {(None, digest(t)): len(t) for t in texts if t}, 'tool definitions': {}}
    for t in tools if type(tools) is list else ():
        if type(t) is dict and t.get('defer_loading') is not True:
            text = json.dumps({k: v for k, v in t.items() if k != 'cache_control'}, separators=(',', ':'), ensure_ascii=False)
            out['tool definitions'][_s(t.get('name')) or 'unknown', digest(text)] = len(text)
    return out


def _define(ctx, live, shape, ts):
    """Bring ``ctx['defined']`` up to the shape of the request sent at ``ts``. ``live``: what the one before held."""
    for component, cause in (('system prompt', 'system_prompt'), ('tool definitions', 'tool_set')):
        had, has = live.get(component), shape[component]
        if had is not None and had.keys() != has.keys():
            old, new = ({n for n, _ in x} for x in (had, has))
            ctx['changes'].append((ts, cause, dict(added=sorted(new - old), removed=sorted(old - new)) if cause == 'tool_set' else None))
        for key in (had or {}).keys() - has.keys():
            had[key]['until'] = ts
        live[component] = {k: (had or {}).get(k) or dict(component=component, name=k[0], chars=n, ts=ts, until=None, lasting=True)
                           for k, n in has.items()}
        ctx['defined'] += [d for k, d in live[component].items() if k not in (had or {})]


def _uses(obj, used):
    """Add to ``used`` {(kind, name)} what this line shows being used: a tool call, or a command the user typed."""
    msg = obj.get('message')
    content = msg.get('content') if type(msg) is dict else None
    if obj.get('type') == 'user':
        texts = [content] if type(content) is str else [_s(b.get('text')) or '' for b in content or () if type(b) is dict] \
            if type(content) in (str, list) else []
        used.update(('skills', n) for t in texts for n in _COMMAND.findall(t))
        return
    for b in content if type(content) is list else ():
        if type(b) is not dict or b.get('type') != 'tool_use':
            continue
        name, arg = _s(b.get('name')) or '', b.get('input') if type(b.get('input')) is dict else {}
        used.add(('tools', name))
        if name.startswith('mcp__') and name.count('__') > 1:
            used.add(('mcp_servers', name.split('__')[1]))
        elif name == 'Skill':
            used.update(('skills', n.lstrip('/')) for n in (_s(arg.get('skill')), _s(arg.get('command'))) if n)
        elif name in ('Agent', 'Task'):
            used.add(('agents', _s(arg.get('subagent_type')) or 'general-purpose'))


def load_contexts(claude_dir, wanted, named=False):
    """How the transcripts of the ``wanted`` sessions divide into contexts, and what was loaded into each. Returns
    ``(events, contexts, used)``:

    - ``events`` {event_id: contexts whose file holds that response}. The ledger gives a subagent's calls its parent's
      session id; this says which calls belong together. A branched session's file also holds its parent's.
    - ``contexts`` {'<sessionId>' or '<sessionId>:<agent file>': ``new_context``}. ``mixed``: an older transcript that keeps
      subagent lines in the main file. ``complete`` is False when a line could not be read, so a use may have been missed.
    - ``used`` {sessionId: {(kind, name)}}.

    Attachment and `api-request` lines are internal to Claude Code. They were checked against versions 2.1.355 and 2.1.358,
    `nested_memory` was not; they are read defensively, and one in another shape is left out.

    ``named``: read only the transcripts ``named_for`` a wanted session."""
    events, contexts, used = {}, {}, {}
    paths = [p for p in transcripts(claude_dir) if not named or named_for(p, wanted)]
    for seen, found, names_of in fanout.each(_file_contexts, paths, wanted):
        for event, keys in seen.items():
            events.setdefault(event, set()).update(keys)
        for sid, names in names_of.items():
            used.setdefault(sid, set()).update(names)
        for key, ctx in found.items():
            _join(contexts, key, ctx)
    return events, contexts, used


def _join(contexts, key, new):
    """Add one file's part of a context. Two files can hold the same one (a session resumed in another folder)."""
    old = contexts.setdefault(key, new)
    if old is new:
        return
    for k in ('compactions', 'loaded', 'changes'):
        old[k] += new[k]
    had, start = sum(d['chars'] for d in old['defined']), old['start']
    old['defined'] += new['defined']
    old['mixed'] |= new['mixed']
    old['complete'] &= new['complete']
    start['chars'] += new['start']['chars']
    start['sized'] &= new['start']['sized']
    if new['start']['by'] is not None:  # the first request's definitions include what earlier files defined
        start.update(by=new['start']['by'], missing=new['start']['missing'], chars=start['chars'] + had)


def _file_contexts(path, wanted):
    """``load_contexts`` of one transcript."""
    events, contexts, used = {}, {}, {}
    agent = path.stem if path.parent.name == 'subagents' else ''
    stats, here, shapes, live, sent = Counter(), set(), {}, {}, None
    keep = [*_CONTEXT_KEEP, '"user"']  # `_lines` looks at this list for every line: user text matters up to the first response
    for obj in _lines(path, stats, keep):
        sid = _s(obj.get('sessionId'))
        if sid not in wanted:
            continue
        key = f'{sid}:{agent}' if agent else sid
        here.add(key)
        ctx = contexts.setdefault(key, new_context(sid))
        kind, msg, ts = obj.get('type'), obj.get('message'), _epoch(obj.get('timestamp'))
        start = ctx['start'] if '"user"' in keep else None
        if kind == 'system' and obj.get('subtype') == COMPACT or obj.get('isCompactSummary') is True:
            if ts is not None:
                ctx['compactions'].append(ts)
        elif kind == 'api-request-shape' and type(obj.get('shape')) is dict:
            shapes[_s(obj.get('shapeHash'))] = _shape(obj['shape'])
        elif kind == 'api-request':
            sent = (shapes.get(_s(obj.get('shapeHash'))), ts)
        elif kind == 'attachment' and type(obj.get('attachment')) is dict:
            att, got = obj['attachment'], _listed(obj['attachment'])
            if got and ts is not None:
                ctx['loaded'].append((got[0], ts, *got[1:]))
                if start:
                    start['chars'] += got[1]
            elif att.get('type') == 'invoked_skills' and type(att.get('skills')) is list:
                used.setdefault(sid, set()).update(
                    ('skills', s['name']) for s in att['skills'] if type(s) is dict and type(s.get('name')) is str)
        elif kind in ('assistant', 'user') and type(msg) is dict:
            _uses(obj, used.setdefault(sid, set()))
            if kind == 'user' and start:
                content = msg.get('content')
                start['chars'] += len(_text(content)[0])
                start['sized'] &= type(content) is str or type(content) is list and all(
                    type(b) is dict and b.get('type') == 'text' for b in content)
            rid, mid = _s(obj.get('requestId')), _s(msg.get('id'))
            if kind == 'assistant' and (rid or mid):
                events.setdefault(_event_id(rid, mid), set()).add(key)
                ctx['mixed'] |= obj.get('isSidechain') is True and not agent
                if (_s(msg.get('model')) or '').startswith('<'):
                    continue  # written by Claude Code itself: no request stands behind it
                shape, at = sent or (None, None)
                if shape and at is not None:
                    _define(ctx, live.setdefault(key, {}), shape, at)
                sent = None  # further lines of this response, or one without a recorded request
                if start and ts is not None:
                    start['by'] = ts
                    start['chars'] += sum(d['chars'] for d in ctx['defined'])
                    start['missing'] = [] if shape else ['system prompt', 'tool definitions']
                    keep.remove('"user"')
    if any(stats[k] for k in ('corrupt_line', 'oversize_line', 'unreadable_file')):
        for key in here:
            contexts[key]['complete'] = False
    return events, contexts, used
