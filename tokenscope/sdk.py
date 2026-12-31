"""Provider-independent usage recording: ``tokenscope.usage.v1`` events into per-agent ledgers (docs/sdk.md).

Invariants: an event is validated with core's own validators, so the bounds match the Hermes observer; a missing
field is NULL, never 0; free text is never stored (identifiers only, unknown keys rejected, messages never echo a
value); rows go through core's writer and ``insert`` into the unchanged ``requests`` table, and ``event_id`` is the
key, so recording an event twice counts it once. ``input_tokens`` is the TOTAL prompt, cache reads and writes included.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager, suppress

from . import sources
from .core import measurement_health as measurement_health
from .core import (HEALTH_RESERVE, SETUP_COUNTS, SETUP_FIELDS, SETUP_WORDS, SPLIT_COLUMNS, TOKEN_FIELDS, LedgerTooNew, Request, _integer,
                   _timestamp, admit, connect_writer, identifier, insert, insert_setup, maintain, max_ledger_bytes, model_id, retention_window, set_meta, task_name, writer_transaction)

SCHEMA = 'tokenscope.usage.v1'
IDENTIFIERS = ('event_id', 'request_id', 'provider', 'model', 'api_mode', 'session_id', 'turn_id', 'error_type',
               'finish_reason', 'project')
FIELDS = frozenset({'schema', 'agent', 'outcome', 'kind', 'started_at', 'ended_at', 'first_chunk_at', 'retry_count',
                    'status_code', 'task_id', *IDENTIFIERS, *TOKEN_FIELDS, *SPLIT_COLUMNS, *SETUP_FIELDS})
REQUIRED = ('agent', 'event_id', 'outcome', 'started_at')
LEDGER_OUTCOME = {'success': 'success', 'failure': 'failed'}
MAX_WORD = 64  # characters of a setup value: the daily history keeps the values for a year


def _word(value):
    return value if identifier(value) and len(value) <= MAX_WORD else None


def _get(event, name, check, what):
    """The checked value of an optional field: None when absent or null, ValueError when present but invalid."""
    value = event.get(name)
    if value is None:
        return None
    checked = check(value)
    if checked is None:
        raise ValueError(f'{name} must be {what}')
    return checked


def _unknown(keys):
    names = sorted(k[:40] if type(k) is str and identifier(k) else '<invalid>' for k in keys)
    return f'unknown field(s) not allowed: {", ".join(names)}'


def validate(event):
    """Return the normalised event (every field present, missing = None) or raise ValueError. Never echoes values."""
    if type(event) is not dict:
        raise ValueError('event must be a JSON object')
    if unknown := [k for k in event if k not in FIELDS]:
        raise ValueError(_unknown(unknown))
    if event.get('schema', SCHEMA) != SCHEMA:
        raise ValueError(f'schema must be {SCHEMA}')
    for name in REQUIRED:
        if event.get(name) is None:
            raise ValueError(f'missing required field: {name}')
    agent = event['agent']
    if not sources.valid_agent(agent):
        raise ValueError('agent must match [a-z0-9][a-z0-9_-]{0,63} and not be a reserved device name')
    if type(event['outcome']) is not str or event['outcome'] not in LEDGER_OUTCOME:
        raise ValueError('outcome must be success or failure')
    kind = 'main' if event.get('kind') is None else event['kind']  # null = absent = the default
    if type(kind) is not str or kind not in ('main', 'auxiliary'):
        raise ValueError('kind must be main or auxiliary')
    out = {'schema': SCHEMA, 'agent': agent, 'outcome': event['outcome'], 'kind': kind}
    for name in IDENTIFIERS:
        check, extra = (model_id, '; a model may end in one suffix such as [1m]') if name == 'model' else (identifier, '')
        out[name] = _get(event, name, check, f'an identifier (letters, digits, _.:/@+-, max 256, no spaces{extra})')
    for name in ('started_at', 'ended_at', 'first_chunk_at'):
        out[name] = _get(event, name, _timestamp, 'epoch seconds')
    for name in ('retry_count', 'status_code', *TOKEN_FIELDS, *SPLIT_COLUMNS, *SETUP_COUNTS):
        out[name] = _get(event, name, _integer, 'an integer between 0 and 2147483647')
    for name in SETUP_WORDS:
        out[name] = _get(event, name, _word, f'an identifier of at most {MAX_WORD} characters')
    out['task_id'] = _get(event, 'task_id', task_name, 'an identifier that does not start with hermes:, turn: or session:')
    out['request_id'] = out['request_id'] or out['event_id']
    _check_consistent(out)
    return out


def _check_consistent(e):
    started, ended, first = e['started_at'], e['ended_at'], e['first_chunk_at']
    if ended is not None and ended < started:
        raise ValueError('ended_at must not be before started_at')
    if first is not None and (first < started or (ended is not None and first > ended)):
        raise ValueError('first_chunk_at must lie between started_at and ended_at')
    if e['kind'] == 'auxiliary' and (first is not None or e['finish_reason'] is not None):
        raise ValueError('first_chunk_at and finish_reason apply to kind main only')
    if e['outcome'] == 'success' and (e['error_type'] is not None or e['status_code'] is not None):
        raise ValueError('error_type and status_code apply to outcome failure only')
    if e['status_code'] is not None and not 100 <= e['status_code'] <= 599:
        raise ValueError('status_code must be an HTTP status between 100 and 599')
    total, out, cached, wrote, reasoning = (e[k] for k in TOKEN_FIELDS)
    if total is not None and any(v is not None and v > total for v in (cached, wrote)):
        raise ValueError('cached_input_tokens and cache_write_tokens must not exceed input_tokens')
    if total is not None and cached is not None and wrote is not None and cached + wrote > total:
        raise ValueError('cached_input_tokens + cache_write_tokens must not exceed input_tokens')
    five, hour = (e[k] for k in SPLIT_COLUMNS)
    if (five is None) != (hour is None):
        raise ValueError('cache_write_5m_tokens and cache_write_1h_tokens must be given together or not at all')
    if five is not None and (wrote is None or five + hour != wrote):
        raise ValueError('cache_write_5m_tokens + cache_write_1h_tokens must equal cache_write_tokens')
    if out is not None and reasoning is not None and reasoning > out:
        raise ValueError('reasoning_tokens must not exceed output_tokens')


def _row(e):
    """The ``requests`` row for a normalised event, in core's column order (core.project builds the same tuple)."""
    row = Request((e['event_id'], e['request_id'], e['kind'], LEDGER_OUTCOME[e['outcome']], e['session_id'],
                   e['turn_id'], e['task_id'], e['provider'], e['model'], e['api_mode'], None, e['started_at'], e['ended_at'],
                   e['retry_count'], e['error_type'], e['status_code'], *(e[k] for k in TOKEN_FIELDS)))
    if any(e[k] is not None for k in SPLIT_COLUMNS):
        row.split = tuple(e[k] for k in SPLIT_COLUMNS)
    if e['kind'] == 'main' and (e['first_chunk_at'] is not None or e['finish_reason'] is not None):
        row.timing = (e['first_chunk_at'], e['finish_reason'])
    setup = {k: e[k] for k in (*SETUP_FIELDS, 'project') if e[k] is not None}
    row.setup = json.dumps(setup, separators=(',', ':')) if setup else None
    return row


def ledger_path(home, agent):
    return sources.agent_dir(home, agent) / 'tokenscope' / 'ledger.sqlite3'


# The setup that agents' own files record. Words of the agent itself are kept as they are. One a person may have chosen (an agent or
# a variant they defined) is kept as a keyed hash: that it changed matters, what it says does not. Anything else is dropped.
_WORDS = {
    'effort': {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'},
    'permission_mode': {'default', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'bypassPermissions',  # Claude Code
                        'never', 'on-request', 'on-failure', 'untrusted'},  # Codex approval_policy
    'sandbox': {'read-only', 'workspace-write', 'danger-full-access', 'external-sandbox'},
    'mode': {'default', 'plan', 'build', 'general', 'explore'},
    'cache_ttl': {'5m', '1h'}}
_VERSION = re.compile(r'\d+(\.\d+){1,3}([-+][A-Za-z0-9.+-]{1,32})?', re.ASCII)
SETUP_KEY = 'setup.key'


def setup_key(home, agent, dry_run=False):
    """A function that gives the key of `setup_word`, made beside the agent's ledger when it is first needed (a dry run makes none)."""
    found = []

    def key():
        if not found:
            from .cachebust import load_key  # local: only an ingest needs it
            found.append(os.urandom(32) if dry_run else None)
            with suppress(OSError):  # without a key such words are unknown; the write of the calls says what is wrong
                found[0] = found[0] or load_key(ledger_path(sources.hermes_home(home), agent).parent, name=SETUP_KEY)
        return found[0]
    return key


def setup_hash(name, text, key):
    """'other-' and a keyed hash of ``text``, or None without a key."""
    secret = key()
    return secret and 'other-' + hmac.new(secret, f'{name}\n{text}'.encode('utf-8', 'surrogatepass'), 'sha256').hexdigest()[:8]


def setup_word(name, value, key):
    """What an event may say of the word an agent's file holds for the setup field ``name``; None when it holds none."""
    if type(value) is not str or not value:
        return None
    if name == 'agent_version':
        return value if len(value) <= MAX_WORD and _VERSION.fullmatch(value) else None
    return value if value in _WORDS[name] else setup_hash(name, value, key)


# Sources that may describe the same request, by event id prefix: Claude Code's transcripts, its OTLP export. Everything else
# (an SDK event that carries the provider's request id) is a third one, ''.
SOURCES = ('cc-', 'otlp-')


def request_hash(request_id):
    """What a transcript row stores for its provider request id: enough to recognise the request, not the id itself."""
    return 'rq-' + hashlib.sha256(request_id.encode()).hexdigest()[:32]


def _source(event_id):
    return next((prefix for prefix in SOURCES if event_id.startswith(prefix)), '')


def _drop_twins(db, rows):
    """``rows`` without the answered requests that another source already recorded for this agent, in the ledger or earlier in
    the same batch: the first record stays. Within one source only ``event_id`` decides. A row whose request id is just its
    event id names no request."""
    def key(event_id, request_id):  # a transcript row holds the hash, the others the id itself
        return request_id if event_id.startswith('cc-') else request_hash(request_id)
    requests = [row[:2] for row in rows if row[3] == 'success' and row[1] != row[0]]
    if not requests:
        return rows
    named, seen = {_source(event_id) for event_id, _ in requests}, {}
    for prefix in ('', *SOURCES):
        if named == {prefix}:
            continue  # nothing in this batch could be a twin of these
        inside = 'event_id >= ? AND event_id < ?'  # '.' follows '-': a range on the primary key
        where, args = (inside, [prefix, prefix[:-1] + '.']) if prefix else (
            ' AND '.join(f'NOT ({inside})' for _ in SOURCES), [x for p in SOURCES for x in (p, p[:-1] + '.')])
        if 'cc-' not in named and len(requests) <= 100:  # a live call: look for its own id only (a hash does not tell the id)
            where += f" AND request_id IN ({','.join('?' for _ in requests)})"
            args += [request_hash(rid) if prefix == 'cc-' else rid for _, rid in requests]
        seen[prefix] = {key(*r) for r in db.execute(
            f"SELECT event_id, request_id FROM requests WHERE {where} AND outcome = 'success' AND request_id <> event_id", args)}
    kept = []
    for row in rows:
        if row[3] == 'success' and row[1] != row[0]:
            source, k = _source(row[0]), key(*row[:2])
            if any(k in keys for other, keys in seen.items() if other != source):
                continue
            seen.setdefault(source, set()).add(k)
        kept.append(row)
    return kept


def record_many(events, home=None):
    """Write events; return ``(written, rejected)``. ``rejected`` is ``[(index into events, reason)]``; ``written``
    counts new rows only (a repeated event_id, or a request another source of the agent recorded, is a no-op). One connection and transaction per agent, committed agent
    by agent: if a later agent's write fails, earlier agents keep their rows (a rerun is idempotent). After each write
    one bounded batch of expired rows is pruned (core.maintain), so agent ledgers honour the retention window too."""
    home, rejected, by_agent = sources.hermes_home(home), [], {}
    for i, event in enumerate(events):
        try:
            e = validate(event)
        except ValueError as error:
            rejected.append((i, str(error)))
        else:
            by_agent.setdefault(e['agent'], []).append(_row(e))
    written, retention, max_bytes = 0, retention_window(), max_ledger_bytes()
    for agent, rows in by_agent.items():
        path = ledger_path(home, agent)
        with closing(connect_writer(path, max_bytes=max_bytes, retention_seconds=retention)) as db:
            with writer_transaction(db):
                saved = described = 0
                for row in _drop_twins(db, rows):
                    if insert(db, row, retention):
                        saved += 1
                        if row[6] is not None:  # the caller named the task: an explicit binding (core.ATTRIBUTED), not an inferred id
                            db.execute('INSERT INTO task_bindings VALUES (?, ?) ON CONFLICT DO NOTHING', (row[6], row[6]))
                    described += insert_setup(db, row)
                set_meta(db, {'last_ingest_at': repr(time.time())})  # the batch was accepted, new or already recorded
                if saved or described:
                    admit(db, path.resolve(), max_bytes, reserve=HEALTH_RESERVE)
            written += saved
            with suppress(OSError, sqlite3.Error):  # housekeeping only: never fails a write that committed
                maintain(db, path.resolve(), max_bytes)
    return written, rejected


def record(event, home=None):
    """Write one event; True when new, False when its event_id was already recorded. Raises ValueError if invalid."""
    written, rejected = record_many([event], home)
    if rejected:
        raise ValueError(rejected[0][1])
    return bool(written)


def home_health(home=None, *, days=7):
    """``tokenscope health`` as data (``tokenscope.health.v1``): facts and reasons over every ledger under ``home``."""
    from . import health  # local: it loads the report modules, which a recorder does not need

    return health.view(home, days=days)


def history(home=None, *, profile=None, days=28, store=None):
    """``tokenscope history --json`` as data (``tokenscope.history.v1``, docs/history.md). Reads only. ``profile``: a name such as
    ``agent:my-bot`` or several; ``store``: the experiments file, as ``--store``."""
    from . import history as report  # local: it loads the report modules, which a recorder does not need

    if type(days) is not int or not report.MIN_PERIOD <= days <= report.MAX_PERIOD:
        raise ValueError(f'days must be an integer {report.MIN_PERIOD}-{report.MAX_PERIOD}')
    return report.build(sources.hermes_home(home), [profile] if type(profile) is str else profile, days, store=store)


def update_history(home=None, *, profile=None):
    """``tokenscope history update``: add the ledgers' calls to the daily history before they expire. {profile: 'updated', or why it
    was not}. It reads whole ledgers, so call it from a job, not beside a measured call."""
    from . import history as report

    return dict(report.update(sources.hermes_home(home), [profile] if type(profile) is str else profile, timeout=10))


def define_task(task_id, *, parent=None, project=None, home=None, replace=False):
    """Record a task that may span agents, with its parent task and project (docs/v2-attribution.md). True when new."""
    from . import tasks  # local: only callers that use tasks load the reports it builds on

    return tasks.define(task_id, parent, project, home, replace)


def bind_task(task_id, profile, *, session=None, start=None, end=None, events=None, attempt=None, agent_version=None,
              config_version=None, home=None):
    """Tie calls of ``profile`` (``agent:<name>`` or a Hermes profile) to a task: a session, the part of one between ``start``
    and ``end``, named event ids, or a period (inferred). Returns the binding id. An event's own ``task_id`` needs no binding."""
    from . import tasks

    return tasks.bind(task_id, profile, session, start, end, events, attempt, agent_version, config_version, home)


@contextmanager
def track(agent, *, home=None, **fields):
    """Time a call and record it. Yields a dict: the caller sets ``input_tokens`` etc. on it. An exception becomes
    outcome failure (type name only) and is re-raised. Recording problems are logged, never raised: telemetry must
    not break the call it measures."""
    began, own_start = time.monotonic(), 'started_at' not in fields
    event = {'agent': agent, 'event_id': uuid.uuid4().hex, 'started_at': time.time(), **fields}
    try:
        yield event
    except BaseException as error:
        status = getattr(error, 'status_code', None)
        event.update(outcome='failure', error_type=type(error).__name__,
                     status_code=status if type(status) is int and 100 <= status <= 599 else None)
        raise
    else:
        event['outcome'] = 'success'
    finally:
        # Timing our own start: ended_at = started_at + monotonic elapsed, so a wall-clock step cannot invert it.
        event['ended_at'] = (event['started_at'] + (time.monotonic() - began)
                             if own_start and type(event['started_at']) is float else time.time())
        try:
            record(event, home)
        except LedgerTooNew:
            pass  # connect_writer already warned once for the process; a warning per call would flood the log
        except Exception as error:  # noqa: BLE001 - never mask the caller's exception or break its call
            logging.getLogger('tokenscope').warning('usage not recorded: %s', type(error).__name__)
