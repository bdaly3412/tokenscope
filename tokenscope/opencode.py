"""Read-only OpenCode session source (docs/opencode.md).

Usage rows: one ``tokenscope.usage.v1`` event per assistant message and per completed compaction, written through
``sdk.record_files`` as agent ``opencode`` (idempotent on ``event_id``). OpenCode v2 keeps sessions in a SQLite database (``opencode.db`` under its
XDG data directory); v1 stored JSON files, which this adapter does not read. Invariants: the database is opened
read-only and only ever queried; no prompt, reply, tool content, error message, path or title is read or written
(the SQL extracts only timestamps, token counts, identifiers and status fields); unreadable databases and rows that
cannot be mapped are skipped and counted, errors never echo content. A missing token field stays NULL: unknown is not
zero. Reports read tool inputs, outputs and the session directory in memory (``load_tool_results``, ``session_meta``);
none of it is stored.
"""

import hashlib
import itertools
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from . import capture, core, sdk, sources
from .claudecode import _int, combine, complete, new_context

AGENT = 'opencode'

_COLUMNS = """SELECT session_id, id,
    json_extract(data, '$.time.created'), json_extract(data, '$.time.firstToken'),
    json_extract(data, '$.time.streamed'), json_extract(data, '$.time.completed'),
    json_extract(data, '$.model.providerID'), json_extract(data, '$.model.id'),
    json_extract(data, '$.tokens.input'), json_extract(data, '$.tokens.output'), json_extract(data, '$.tokens.reasoning'),
    json_extract(data, '$.tokens.cache.read'), json_extract(data, '$.tokens.cache.write'),
    json_extract(data, '$.error.type'), json_extract(data, '$.error.status'), json_extract(data, '$.finish'),
    type, json_extract(data, '$.status'), json_extract(data, '$.agent'), json_extract(data, '$.model.variant'), {version}
    FROM session_message m WHERE type IN ('assistant', 'compaction')"""


def default_dir(arg=None):
    """OpenCode data directory: --opencode-dir, else $OPENCODE_DATA_DIR, else $XDG_DATA_HOME/opencode, else
    ~/.local/share/opencode."""
    if arg:
        return Path(arg)
    if os.environ.get('OPENCODE_DATA_DIR'):
        return Path(os.environ['OPENCODE_DATA_DIR'])
    xdg = os.environ.get('XDG_DATA_HOME')
    return Path(xdg) / 'opencode' if xdg else Path.home() / '.local' / 'share' / 'opencode'


def databases(data_dir, skipped):
    """``opencode*.db`` files directly under the data directory (per-release-channel databases included). A plain file
    only; links and unreadable entries are counted, not followed."""
    root = Path(data_dir)
    if root.is_file() and root.name.endswith('.db'):  # --opencode-dir may point at the database file itself
        return [root]
    try:
        names = sorted(os.listdir(root))
    except OSError:
        skipped['unreadable_dir'] += 1
        return []
    found = []
    for name in names:
        path = root / name
        if not (name == 'opencode.db' or (name.startswith('opencode-') and name.endswith('.db'))):
            continue
        if os.path.islink(path) or not path.is_file():
            skipped['link'] += 1
        else:
            found.append(path)
    return found


def _ro(path):
    """Open the database strictly read-only: the database file is never modified. (SQLite may still create its ``-shm``
    sidecar when OpenCode keeps the database in WAL mode.)"""
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)  # as_uri escapes ? # % in the path
    db.text_factory = lambda raw: raw.decode('utf-8', 'replace')  # one text that is no UTF-8 must not cost the whole database
    return db


def _ms(v):
    """Epoch seconds of a millisecond timestamp (a JSON number), else None."""
    if type(v) in (int, float) and 0 < v < 32503680000000:  # 3000-01-01 in ms; later values are not trusted
        return v / 1000
    return None


def _num(v):
    return int(v) if type(v) in (int, float) and 0 <= v <= 2**31 - 1 and int(v) == v else None


def _text(v):
    return v if type(v) is str and sdk.identifier(v) else None


def _uncovered(db):
    """How many sessions report output tokens of their own and have no assistant message: a format this reader does not
    know, or messages that are gone."""
    if 'tokens_output' not in _columns(db, 'session_v2'):
        return 0
    # One pass over the messages: a lookup for each session is quadratic where OpenCode has no index on session_id.
    return db.execute("SELECT count(*) FROM session_v2 WHERE tokens_output > 0 AND id NOT IN (SELECT session_id FROM "
                      "session_message WHERE type = 'assistant' AND session_id IS NOT NULL)").fetchone()[0]


def _totals(db):
    """{session id: (usage dict of the session's own totals, created, updated)}. OpenCode adds up every request there, also
    those it stores no message for."""
    names = ('tokens_input', 'tokens_output', 'tokens_reasoning', 'tokens_cache_read', 'tokens_cache_write', 'time_created', 'time_updated')
    if not {'id', *names} <= _columns(db, 'session_v2'):
        return {}
    out = {}
    for sid, *counts, created, updated in db.execute(f"SELECT id, {', '.join(names)} FROM session_v2"):
        inp, visible, think, read, write = map(_big, counts)
        if _text(sid):
            out[sid] = ({'input_tokens': None if None in (inp, read, write) else inp + read + write, 'cached_input_tokens': read,
                         'output_tokens': None if None in (visible, think) else visible + think, 'cache_write_tokens': write},
                        _ms(created), _ms(updated))
    return out


def _big(v):
    """A session's sum, which may exceed what one call can hold (_num)."""
    return v if type(v) is int and v >= 0 else None


def _captured(totals, events):
    """capture.save's `found`: every session with a total, against the events the ledger takes."""
    calls, found = defaultdict(list), {}
    for e in events:
        calls[e['session_id']].append(e)
    for sid, (total, first, last) in totals.items():
        if any(total.values()) or sid in calls:
            found[sid] = dict(missing=capture.shortfall(total, calls[sid]), first=first, last=last)
    return found


def _rows(db, skipped, sessions=None):
    """Assistant-message and compaction rows of one database, without any message content: the SELECT extracts only the
    mapped fields, so prompt, reply, tool and error text never leaves the database file. ``sessions``: only theirs."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if 'session_message' not in tables:  # an OpenCode v1.x install has no SQLite database at all; an older v2 schema differs
        skipped['no_session_message_table'] += 1
        return
    known = {'id', 'version'} <= _columns(db, 'session_v2')
    version = '(SELECT s.version FROM session_v2 s WHERE s.id = m.session_id)' if known else 'NULL'
    query = f'{_COLUMNS.format(version=version)} AND json_valid(data)'
    if sessions is not None:
        for slots, chunk in _chunks(sessions):
            yield from db.execute(f'{query} AND m.session_id IN ({slots})', chunk)
        return
    skipped['corrupt_json'] += db.execute(
        "SELECT count(*) FROM session_message WHERE type IN ('assistant', 'compaction') AND NOT json_valid(data)").fetchone()[0]
    skipped['session_usage_without_messages'] += _uncovered(db)
    yield from db.execute(query)


def _event(row, skipped, key):
    """One usage event of an assistant or compaction row (a compaction is its own model call, ``auxiliary``), or None
    when the row cannot or must not be recorded. ``input_tokens``
    is the total prompt: OpenCode's ``input`` is the non-cached part, so read and write are added; any missing part
    keeps the total unknown. ``output_tokens`` likewise: OpenCode's ``output`` is the visible part only, so
    ``reasoning`` is added."""
    session, mid, created, first, streamed, completed, provider, model, inp, out, reasoning, cread, cwrite, \
        errtype, status, finish, kind, state, mode, variant, version = row
    compaction = kind == 'compaction'
    tokens_known = any(_num(v) is not None for v in (inp, out, reasoning, cread, cwrite))
    if not tokens_known and not errtype:
        if not compaction:  # a compaction without counts is only a boundary
            skipped['no_usage'] += 1
        return None
    started = _ms(created)
    if started is None:
        skipped['bad_timestamp'] += 1
        return None
    ended = _ms(completed) or _ms(streamed)
    done = state == 'completed' if compaction else ended is not None  # a compaction records no completion time
    if not done and not errtype:
        skipped['in_progress'] += 1  # no completion time yet: the response is still streaming or was cut off
        return None
    parts = [_num(inp), _num(cread), _num(cwrite)]
    visible, think = _num(out), _num(reasoning)
    digest = hashlib.sha256(f'{session}\n{mid}'.encode()).hexdigest()[:32]
    return {'agent': AGENT, 'outcome': 'failure' if errtype else 'success', 'kind': 'auxiliary' if compaction else 'main',
            'event_id': f'oc-{digest}', 'provider': _text(provider), 'model': sdk.model_id(model),
            'session_id': _text(session), 'started_at': started, 'ended_at': ended, 'first_chunk_at': None if compaction else _ms(first),
            'finish_reason': None if compaction else _text(finish), 'error_type': _text(errtype) if errtype else None,
            'status_code': _int(status) if errtype else None,
            'input_tokens': None if None in parts else sum(parts), 'cached_input_tokens': parts[1],
            'cache_write_tokens': parts[2], 'output_tokens': None if None in (visible, think) else visible + think,
            'reasoning_tokens': think, 'agent_version': sdk.setup_word('agent_version', version, key),
            'effort': sdk.setup_word('effort', variant, key), 'mode': sdk.setup_word('mode', mode, key)}


# --- tool results and session metadata (report time, in memory only) ---------------------------------------------

_BATCH = 500  # session ids per query


def _columns(db, table):
    return {r[1] for r in db.execute(f'PRAGMA table_info({table})')}


def _chunks(wanted):
    ids = sorted(wanted)
    for i in range(0, len(ids), _BATCH):
        chunk = ids[i:i + _BATCH]
        yield ','.join('?' * len(chunk)), chunk


def _dict(v):
    return v if type(v) is dict else {}


def _json(text):
    try:
        return _dict(json.loads(text)) or None
    except (ValueError, TypeError, RecursionError):
        return None


def main_calls(data_dir, sid):
    """Whether this session is a chat and not a subagent's (the session table's parent_id); None when it does not say."""
    meta = session_meta(data_dir, {sid}).get(sid)
    return None if meta is None or not meta['parent_known'] else meta['parent'] is None


def session_meta(data_dir, wanted):
    """{session id: dict(cwd, parent, parent_known)} from the session table (directory, parent_id)."""
    out = {}
    for path in databases(data_dir, Counter()):
        try:
            with closing(_ro(path)) as db:
                for table in ('session_v2', 'session'):
                    there = _columns(db, table)
                    if 'id' not in there:
                        continue
                    cwd = 'directory' if 'directory' in there else 'NULL'
                    parent = 'parent_id' if 'parent_id' in there else 'NULL'
                    for marks, chunk in _chunks(wanted):
                        for sid, directory, up in db.execute(
                                f'SELECT id, {cwd}, {parent} FROM {table} WHERE id IN ({marks})', chunk):
                            out.setdefault(sid, {'cwd': directory if type(directory) is str else None,
                                                 'parent': up if type(up) is str and up else None,
                                                 'parent_known': 'parent_id' in there})
        except (OSError, sqlite3.Error):
            continue
    return out


def _tool(item, call_id):
    """What a tool item says: call id, tool, input, output text (None when a finished call's output is in no shape read
    here), image count, whether it finished and when."""
    state = _dict(item.get('state'))
    status = state.get('status')
    content = state.get('content') if type(state.get('content')) is list else None
    images = sum(type(p) is dict and p.get('type') in ('file', 'image') for p in content or ())
    text = state.get('output') if type(state.get('output')) is str else None
    if text is None and content is not None:
        text = '\n'.join(p['text'] for p in content if type(p) is dict and type(p.get('text')) is str)
    if status == 'error':
        err = state.get('error')
        err = err.get('message') if type(err) is dict else err
        text = err if type(err) is str else text
    cid = next((v for v in (call_id, item.get('callID'), item.get('id')) if type(v) is str and v), None)
    when = _dict(state.get('time') or item.get('time'))
    return dict(cid=cid, name=sources.tool_name(item.get('tool') or item.get('name')), args=_dict(state.get('input')),
                text=text, images=images, finished=status in ('completed', 'error'),
                ended=_ms(when.get('completed') or when.get('end')))


def _session_results(sid, messages, parts, since, big, stats, seen, again):
    """Result rows of one session in one database. ``again``: another database held this session already, so a call
    without an id could be a copy and is not counted."""
    context = sources.ToolContext(big)
    for mid, kind, created, raw in messages:
        if kind == 'compaction':
            context.compact()
            continue
        data = _json(raw)
        if data is None:
            stats['corrupt_json'] += 1
            continue
        content = [p for p in data.get('content') or () if type(p) is dict] if type(data.get('content')) is list else []
        context.call()  # this message's own request came before its tool results
        context.later_text(' '.join(p['text'] for p in content if type(p.get('text')) is str))
        tools = [_tool(p, None) for p in content if p.get('type') == 'tool']
        in_content = bool(tools)
        for part_type, call_id, raw_part in parts.get(mid, ()):
            item = _json(raw_part)
            if part_type == 'text':  # OpenCode 2.6 keeps a message's text here, not in ``content``
                if item is not None and type(item.get('text')) is str:
                    context.later_text(item['text'])
                continue
            t = _tool(item, call_id) if item is not None else None
            if t is not None and (t['cid'] is not None or not in_content):  # without ids the two copies look alike
                tools.append(t)
        context.later_text(' '.join(v for t in tools for v in t['args'].values() if type(v) is str))
        done = _ms(_dict(data.get('time')).get('completed'))
        for t in tools:
            key = (sid, t['cid'])
            if not t['finished'] or (again if t['cid'] is None else key in seen):
                continue
            if t['text'] is None:
                stats['unreadable_result'] += 1
                continue
            seen.add(key)
            stats['images'] += t['images']
            ts = t['ended'] or done or _ms(created)
            args, path, family = t['args'], None, None
            if t['name'] == 'read':  # a whole-file read: its path is what R02 compares, in memory only
                path = next((args[k] for k in ('filePath', 'path') if type(args.get(k)) is str), None)
            elif t['name'] in ('bash', 'shell'):  # 'shell' since OpenCode 2.6
                family = sources.command_family(args.get('command'))
            row = context.result(sid, t['name'], t['text'], ts, path=path.replace('\\', '/') if path else None,
                                 family=family, keep=since is None or (ts or 0) >= since)
            if row is not None and t['images']:
                row['images'] = t['images']
    return context.close()


def load_tool_results(data_dir, wanted, since=None, big_tokens=20_000, stats=None):
    """``(rows, read)``: one dict per finished tool call of the wanted sessions, as ``sources.load_tool_results``, and the
    session ids that have assistant messages here. Tool parts are read from a message's ``content`` and from
    ``session_part``. Sizes are characters of the recorded output or error."""
    stats = Counter() if stats is None else stats
    out, read, seen = [], set(), set()
    for path in databases(data_dir, Counter()):
        try:
            with closing(_ro(path)) as db:
                there, extra = _columns(db, 'session_message'), _columns(db, 'session_part')
                if not {'id', 'session_id', 'type', 'seq', 'data'} <= there:
                    continue
                created = 'time_created' if 'time_created' in there else 'NULL'
                here = wanted
                if since is not None and created != 'NULL':  # only sessions with a message near the window are parsed
                    here = set(wanted) & {r[0] for r in db.execute(
                        'SELECT DISTINCT session_id FROM session_message WHERE time_created >= ?', (int((since - 86400) * 1000),))}
                for marks, chunk in _chunks(here):
                    parts = defaultdict(list)
                    if {'message_id', 'session_id', 'type', 'data'} <= extra:
                        cid = 'call_id' if 'call_id' in extra else 'NULL'
                        order = ', ordinal' if 'ordinal' in extra else ''
                        for mid, part_type, call_id, data in db.execute(
                                f"SELECT message_id, type, {cid}, data FROM session_part WHERE type IN ('tool', 'text') "
                                f'AND session_id IN ({marks}) ORDER BY message_id{order}', chunk):
                            parts[mid].append((part_type, call_id, data))
                    rows = db.execute(f"SELECT session_id, id, type, {created}, data FROM session_message "
                                      f"WHERE type IN ('assistant', 'compaction') AND session_id IN ({marks}) "
                                      'ORDER BY session_id, seq', chunk)
                    for sid, group in itertools.groupby(rows, key=lambda r: r[0]):
                        out += _session_results(sid, (r[1:] for r in group), parts, since, big_tokens, stats, seen,
                                                sid in read)
                        read.add(sid)
        except (OSError, sqlite3.Error):
            stats['unreadable_db'] += 1
    return out, read


# Instruction blocks OpenCode records by hash. Key -> kind; every other one is an instruction.
_BLOCKS = {'core/skill-guidance': 'skills', 'core/mcp-guidance': 'mcp_servers', 'core/instructions': 'memory_files'}


def _chars(v):
    """Characters of every string inside a JSON value, without its keys."""
    return len(v) if type(v) is str else sum(map(_chars, v.values() if type(v) is dict else v)) if type(v) in (dict, list) else 0


def _block(ctx, key, value, ts):
    """Add one instruction block to ``ctx``; return its characters."""
    items = [x for x in value if type(x) is dict] if type(value) is list else []
    if key == 'core/codemode' and type(value) is dict:  # the catalogue of tools that the `execute` tool can call
        size, blocks = _chars(value.get('header')), value.get('blocks')
        for b in blocks if type(blocks) is list else ():
            path = b.get('path') if type(b) is dict and b.get('_tag') == 'tool' else None
            if type(path) is list and path and all(type(x) is str for x in path):
                ctx['defined'].append(dict(component='tool definitions', name='.'.join(path), chars=_chars(b.get('text')), ts=ts,
                                           until=None, lasting=True))
            elif type(b) is dict:
                size += _chars(b.get('text'))
        ctx['loaded'].append(('instructions', ts, size, {}))
        return size + sum(d['chars'] for d in ctx['defined'])
    kind, size = _BLOCKS.get(key, 'instructions'), _chars(value)
    name = {'skills': 'id', 'mcp_servers': 'server'}.get(kind)
    ctx['loaded'].append((kind, ts, size, {x[name]: _chars(x) for x in items if type(x.get(name)) is str} if name else {}))
    return size


def _uses(item, call_id, used):
    """Add to ``used`` {(kind, name)} what one tool item shows being used, calls made inside an `execute` script included."""
    t, state = _tool(item, call_id), _dict(item.get('state'))
    inner = _dict(state.get('metadata')).get('toolCalls')
    names = [t['name']] + [c['tool'] for c in (inner if type(inner) is list else ()) if type(c) is dict and type(c.get('tool')) is str]
    used.update(('tools', n) for n in names)
    used.update(('mcp_servers', n[:m.start()]) for n in names for m in re.finditer(r'[._]', n))  # server.tool, or server_tool
    if t['name'] == 'skill':
        used.update(('skills', t['args'][k]) for k in ('id', 'name') if type(t['args'].get(k)) is str)


def _instructions(db, ctx, sid, rows, blobs):
    """Add the recorded instruction blocks of one session to ``ctx``; True when they were in its first request."""
    row = db.execute('SELECT epoch_start, initial_values FROM instruction_state WHERE session_id = ?', (sid,)).fetchone()
    values = _json(row[1]) if row and type(row[0]) is int else None
    if not values:
        return False
    before = [r for r in rows if r[0] <= row[0]]
    first = not any(r[1] == 'assistant' for r in before)  # nothing was answered before these were set
    since = 0 if first else _ms(before[-1][2])
    for key, ref in values.items() if since is not None else ():
        if ref not in blobs:
            got = db.execute('SELECT value FROM instruction_blob WHERE hash = ?', (ref,)).fetchone() if type(ref) is str else None
            try:
                blobs[ref] = json.loads(got[0]) if got else None
            except (TypeError, ValueError, RecursionError):
                blobs[ref] = None
        if blobs[ref] is None:
            first = False  # a block without its text: the size of the start is not known
        else:
            ctx['start']['chars'] += _block(ctx, key, blobs[ref], since)
    return first


def _session_context(db, sid, blobs, tables):
    """(context, used) of one session in one database, or None when it holds no message of it."""
    rows = db.execute("SELECT seq, type, time_created, data FROM session_message WHERE session_id = ? AND (type IN ('user', "
                      "'synthetic', 'system', 'compaction') OR id = (SELECT id FROM session_message WHERE session_id = ? "
                      "AND type = 'assistant' ORDER BY seq LIMIT 1)) ORDER BY seq", (sid, sid)).fetchall()
    if not rows:
        return None
    ctx, used = new_context(sid), set()
    start = ctx['start']
    start['missing'] = ['system prompt', 'built-in tool definitions']
    if not (tables['state'] and _instructions(db, ctx, sid, rows, blobs)):
        start['missing'].append('instructions')
        start['chars'] = 0
    if tables['fork'] and db.execute('SELECT 1 FROM session_v2 WHERE id = ? AND fork_session_id IS NOT NULL', (sid,)).fetchone():
        start['sized'] = False  # a fork starts with its parent's history
    for _, kind, created, raw in rows:
        data, ts = _json(raw), _ms(created)
        if data is None or ts is None:
            ctx['complete'] = False
        elif kind == 'assistant':
            start['by'] = _ms(_dict(data.get('time')).get('created')) or ts
        elif kind == 'compaction':
            ctx['compactions'].append(ts)
        else:
            size = _chars(data.get('text'))
            if start['by'] is None:
                start['chars'] += size
                start['sized'] &= not data.get('files')
            if kind == 'system' and size:  # a changed instruction, appended to the conversation
                ctx['loaded'].append(('instructions', ts, size, {}))
    items = [(cid, _json(raw)) for cid, raw in db.execute(
        f"SELECT {tables['call']}, data FROM session_part WHERE session_id = ? AND type = 'tool'", (sid,))] if tables['parts'] else []
    for (raw,) in db.execute("SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant'", (sid,)):
        data = _json(raw)
        content = data.get('content') if data else None
        items += [(None, x) for x in content if type(x) is dict and x.get('type') == 'tool'] if type(content) is list else []
        ctx['complete'] &= data is not None
    for cid, item in items:
        if item is None:
            ctx['complete'] = False
        else:
            _uses(item, cid, used)
    return ctx, used


def load_contexts(data_dir, wanted):
    """``(contexts, used)`` of the wanted sessions, as ``claudecode.load_contexts``: one session is one context.

    `instruction_state` names, by hash, the blocks in force since `epoch_start` (the session's start, or its last compaction);
    `instruction_blob` holds them. What came before that is not recorded. OpenCode's own prompt and the definitions of its
    built-in tools are in no table. Checked against OpenCode 2.6.6 and 2.6.7."""
    contexts, used = {}, {}
    for path in databases(data_dir, Counter()):
        try:
            with closing(_ro(path)) as db:
                if not {'id', 'session_id', 'type', 'seq', 'data', 'time_created'} <= _columns(db, 'session_message'):
                    continue
                parts = _columns(db, 'session_part')
                tables = dict(fork='fork_session_id' in _columns(db, 'session_v2'), parts={'session_id', 'type', 'data'} <= parts,
                              call='call_id' if 'call_id' in parts else 'NULL',
                              state={'session_id', 'epoch_start', 'initial_values'} <= _columns(db, 'instruction_state')
                              and {'hash', 'value'} <= _columns(db, 'instruction_blob'))
                blobs = {}
                for sid in sorted(set(wanted) - contexts.keys()):
                    got = _session_context(db, sid, blobs, tables)
                    if got:
                        contexts[sid], used[sid] = got
        except (OSError, sqlite3.Error):
            continue
    return contexts, used


def marks(data_dir, files):
    """{key: size and mtime} of the databases and their write-ahead logs, where OpenCode's newest messages are."""
    out = {}
    for path in files:
        for part in (path, Path(f'{path}-wal')):
            try:
                out[sdk.file_key(part, data_dir)] = sdk.file_mark(part)
            except FileNotFoundError:
                pass  # no log: the database holds everything
    return out


def _touched(files, since):
    """The sessions with a message made or updated since then, or a total that was. None when a database cannot say."""
    out = set()
    try:
        for path in files:
            with closing(_ro(path)) as db:
                if not {'session_id', 'time_created', 'time_updated'} <= _columns(db, 'session_message'):
                    return None
                out.update(r[0] for r in db.execute('SELECT DISTINCT session_id FROM session_message WHERE time_updated >= ?1 OR '
                                                    'time_created >= ?1', (since * 1000,)))
                if {'id', 'time_updated'} <= _columns(db, 'session_v2'):
                    out.update(r[0] for r in db.execute('SELECT id FROM session_v2 WHERE time_updated >= ?', (since * 1000,)))
    except (OSError, sqlite3.Error):
        return None
    return out


def ingest(data_dir, home=None, since_days=None, dry_run=False, now=None, changed=False):
    """Scan, map and (unless dry_run) record. Returns counts only. One response counts once even across per-channel
    database copies; ``sdk.record_files`` deduplicates on re-runs. ``changed``: read only the sessions that
    changed since a day before the last read, so a message that was still being written then is read again whatever its update
    time says. A session is read whole, because its total is compared with all of its calls."""
    now = now or time.time()
    since = now - since_days * 86400 if since_days else None
    skipped, found, totals, taken, key = Counter(), {}, {}, [], sdk.setup_key(home, AGENT, dry_run)
    files = databases(data_dir, skipped)
    last = sdk.last_read(home, AGENT, data_dir, now) if changed else None
    known = {} if last is None else sdk.load_checkpoint(home, AGENT, now)
    # a database that was not here at the last read, such as one copied in, holds sessions of any age
    sessions = _touched(files, min(last, now) - 86400) if known and all(sdk.file_key(p, data_dir) in known for p in files) else None
    try:
        seen = marks(data_dir, files)  # before the read: what is written during it is read next time
    except OSError:
        seen = None
    for path in files:
        try:
            with closing(_ro(path)) as db:
                db.execute('BEGIN')  # one moment for the messages and the totals they are compared with
                for row in _rows(db, skipped, sessions):
                    e = _event(row, skipped, key)
                    if e is not None:  # another channel database's copy only fills what the first did not know
                        old = found.get(e['event_id'])
                        found[e['event_id']] = e if old is None else combine(old, e)
                for sid, new in _totals(db).items():  # of two copies the one that counted more
                    if sessions is not None and sid not in sessions:
                        continue
                    if sid not in totals or (new[0]['output_tokens'] or 0) > (totals[sid][0]['output_tokens'] or 0):
                        totals[sid] = new
        except (OSError, sqlite3.Error):
            skipped['unreadable_db'] += 1
    events, early = [], []
    for e in found.values():
        try:
            sdk.validate(e)
            taken.append(e)
        except ValueError:
            if since is None or e['started_at'] >= since:
                skipped['rejected_invalid'] += 1
                continue
        if since is not None and e['started_at'] < since:
            skipped['before_since'] += 1
            early.append(e)
        else:
            events.append(e)
    captured = _captured(totals, taken)  # whatever `since` leaves out: it is about the source, not about this run
    out, upgraded, issues = {}, 0, []
    stored = sdk.ingest_files(AGENT, events, home, out, skipped, folder=data_dir, since=since, dry_run=dry_run, now=now, early=early)
    if stored:  # some were already stored: fill what this read knows and the row does not
        try:
            upgraded = complete(stored, home)
        except (OSError, sqlite3.Error) as exc:  # the new rows are committed; report, don't fail
            upgraded = None
            issues.append(f'upgrade skipped: {type(exc).__name__}')
    if captured and not dry_run:
        try:
            capture.save(sdk.ledger_path(sources.hermes_home(home), AGENT), captured, now=now)
        except (OSError, sqlite3.Error) as exc:
            issues.append(f'capture check not kept: {type(exc).__name__}')
    if seen is not None and not dry_run and since is None and not issues and not skipped['unreadable_db']:
        sdk.save_checkpoint(home, AGENT, seen)
    skipped = {k: v for k, v in sorted(skipped.items()) if v}
    return {'files': len(files), **out, 'upgraded': upgraded, 'skipped': skipped,
            'capture': capture.summary(captured), 'dry_run': dry_run, **({'issues': issues} if issues else {})}


def run(args):
    """CLI handler for ``tokenscope ingest opencode``."""
    try:
        out = ingest(default_dir(args.opencode_dir), args.home, args.since, args.dry_run)
    except (OSError, sqlite3.Error) as exc:
        print(f'tokenscope ingest opencode: could not write ledger: {core.why(exc)}', file=sys.stderr)
        return 2
    except ValueError:  # an invalid TOKENSCOPE_MAX_BYTES / TOKENSCOPE_RETENTION_SECONDS setting; fixed text only
        print('tokenscope ingest opencode: invalid TOKENSCOPE_MAX_BYTES or TOKENSCOPE_RETENTION_SECONDS setting',
              file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        skips = ', '.join(f'{k} {v}' for k, v in out['skipped'].items()) or 'none'
        print(f"files {out['files']}, calls {out['calls']}, written {out['written']}, "
              f"duplicates {out['duplicates']}, skipped: {skips}" + (' (dry run: nothing written)' if args.dry_run else '') + sdk.full_text(out))
        if out['capture']['sessions_compared']:
            print(capture.compared(AGENT, out['capture']))
    return 0
