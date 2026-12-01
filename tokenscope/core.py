"""SQLite ledger and read-only reporting for the Hermes observer contract."""

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

HOOKS = ('post_api_request', 'api_request_error', 'post_auxiliary_call')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS requests (
    event_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, kind TEXT NOT NULL,
    outcome TEXT NOT NULL, session_id TEXT, turn_id TEXT, hermes_task_id TEXT,
    provider TEXT, model TEXT, api_mode TEXT, aux_task TEXT, started_at REAL,
    ended_at REAL, retry_count INTEGER, error_type TEXT, status_code INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
    cache_write_tokens INTEGER, reasoning_tokens INTEGER
);
CREATE TABLE IF NOT EXISTS task_bindings (hermes_task_id TEXT PRIMARY KEY, task_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observer_health (name TEXT PRIMARY KEY, count INTEGER NOT NULL);
'''
TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
COVERAGE_FIELDS = ('with_usage', 'failed', 'auxiliary', 'stream_handoffs')
IDENTIFIER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:/@+\-]{0,255}', re.ASCII)


def identifier(value):
    if type(value) is str and len(value) <= 256 and '://' not in value and IDENTIFIER.fullmatch(value):
        return value
    return None


def _integer(value):
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _timestamp(value):
    return float(value) if type(value) in (float, int) and 0 <= value < 10**11 and math.isfinite(value) else None


def _usage(value):
    # Hermes delivers canonical buckets, not the wire payload. Do not renormalize by route.
    if type(value) is not dict:
        return (None,) * len(TOKEN_FIELDS)
    uncached, output, read, write, reasoning = (
        _integer(value.get(key)) for key in
        ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'reasoning_tokens')
    )
    total = _integer(value.get('prompt_tokens'))
    if uncached is not None and read is not None and write is not None:
        computed = uncached + read + write
        if total is not None and total != computed:
            return (None,) * len(TOKEN_FIELDS)
        total = computed
    return total, output, read, write, reasoning


def project(hook, payload):
    """Select and validate metadata before queuing. Never retain hook objects or free text."""
    if hook not in HOOKS:
        raise ValueError('unsupported hook')
    request_id = identifier(payload.get('api_request_id'))
    if request_id is None:
        raise ValueError('missing request identity')
    session, turn, task, provider, model, mode, aux_task = (
        identifier(payload.get(k)) for k in
        ('session_id', 'turn_id', 'task_id', 'provider', 'model', 'api_mode', 'aux_task')
    )
    error = payload.get('error')
    aux = hook == 'post_auxiliary_call'
    failed = hook == 'api_request_error' or (aux and error is not None)
    error_type = identifier(payload.get('error_type')) if failed else None
    if hook == 'api_request_error' and type(error) is dict:
        error_type = identifier(error.get('type'))
    started = _timestamp(payload.get('started_at'))
    ended = _timestamp(payload.get('ended_at'))
    retry = _integer(payload.get('retry_count'))
    # Main retries share a logical ID and start time. Only their error completions
    # carry an attempt timestamp; aux starts are per attempt, including fallbacks.
    key = [hook, session, request_id, started]
    if aux:
        key.append(retry)
    elif failed:
        key.extend((ended, retry))
    event_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    status = _integer(payload.get('status_code')) if failed else None
    if status is not None and not 100 <= status <= 599:
        status = None
    outcome = ('failed' if failed else 'stream_handoff' if aux and payload.get('streaming') is True else 'success')
    return (event_id, request_id, 'auxiliary' if aux else 'main', outcome,
            session, turn, task, provider, model, mode, aux_task if aux else None, started, ended, retry,
            error_type, status, *_usage(payload.get('usage')))


def connect_writer(db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=1)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        return db
    except BaseException:
        db.close()
        raise


def insert(db, row):
    placeholders = ','.join('?' for _ in row)
    return db.execute(f'INSERT INTO requests VALUES ({placeholders}) ON CONFLICT(event_id) DO NOTHING', row).rowcount == 1


def record(db_path, hook, payload):
    """Synchronously insert one Hermes completion (mainly for import/tests)."""
    row = project(hook, payload)
    with closing(connect_writer(db_path)) as db, db:
        return insert(db, row)


def bind_task(db_path, hermes_task_id, task_id):
    """Explicitly attribute past and future requests under a Hermes task ID."""
    if (identifier(hermes_task_id) is None or identifier(task_id) is None
            or task_id.startswith(('hermes:', 'turn:', 'session:'))):
        raise ValueError('invalid task identifier')
    with closing(connect_writer(db_path)) as db, db:
        db.execute('''INSERT INTO task_bindings VALUES (?, ?)
                      ON CONFLICT(hermes_task_id) DO UPDATE SET task_id = excluded.task_id''',
                   (hermes_task_id, task_id))


@contextmanager
def reader(db_path):
    path = Path(db_path).resolve()
    if not path.exists():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        yield db


ATTRIBUTED = '''
WITH attributed AS (
    SELECT r.*, CASE WHEN b.task_id IS NOT NULL THEN 'explicit'
                     WHEN coalesce(r.hermes_task_id, r.turn_id, r.session_id) IS NOT NULL THEN 'inferred'
                     ELSE 'unallocated' END AS attribution,
           CASE WHEN b.task_id IS NOT NULL THEN b.task_id
                WHEN r.hermes_task_id IS NOT NULL THEN 'hermes:' || r.hermes_task_id
                WHEN r.turn_id IS NOT NULL THEN 'turn:' || r.turn_id
                WHEN r.session_id IS NOT NULL THEN 'session:' || r.session_id END AS task_id
    FROM requests r LEFT JOIN task_bindings b ON r.hermes_task_id = b.hermes_task_id
)
'''
USAGE_PRESENT = ' OR '.join(f'{field} IS NOT NULL' for field in TOKEN_FIELDS)
TOTALS = ', '.join(['count(*) AS requests', *(f'CASE WHEN count(*)=0 THEN 0 ELSE sum({k}) END AS {k}' for k in TOKEN_FIELDS),
                    f'count(CASE WHEN {USAGE_PRESENT} THEN 1 END) AS with_usage',
                    'count(CASE WHEN outcome = \'failed\' THEN 1 END) AS failed',
                    'count(CASE WHEN kind = \'auxiliary\' THEN 1 END) AS auxiliary',
                    'count(CASE WHEN outcome = \'stream_handoff\' THEN 1 END) AS stream_handoffs'])


def summary(db_path):
    """Return observed totals, attributed task totals and partial-coverage diagnostics."""
    with reader(db_path) as db:
        if db is None:
            totals = dict.fromkeys(('requests', *TOKEN_FIELDS, *COVERAGE_FIELDS), 0)
            tasks = []
        else:
            totals = dict(db.execute(f'SELECT {TOTALS} FROM requests').fetchone())
            tasks = [dict(row) for row in db.execute(ATTRIBUTED + f'''
                SELECT task_id, attribution, {TOTALS} FROM attributed
                GROUP BY attribution, task_id ORDER BY attribution, task_id''')]
    coverage = {key: totals.pop(key) for key in COVERAGE_FIELDS}
    coverage['without_usage'] = totals['requests'] - coverage['with_usage']
    coverage['scope'] = 'observed_hermes_request_events'
    coverage['account_complete'] = False
    coverage['attribution'] = dict.fromkeys(('explicit', 'inferred', 'unallocated'), 0)
    for task in tasks:
        coverage['attribution'][task['attribution']] += task['requests']
    return {**totals, 'tasks': tasks, 'coverage': coverage,
            'account': dict.fromkeys(('identity', 'plan', 'quota_remaining', 'actual_cost'))}


def inspect_task(db_path, task_id):
    """Read metadata for a task (None selects the unallocated bucket)."""
    with reader(db_path) as db:
        return [] if db is None else [dict(row) for row in db.execute(ATTRIBUTED + '''
            SELECT * FROM attributed WHERE task_id IS ? ORDER BY started_at, ended_at, event_id''', (task_id,))]
