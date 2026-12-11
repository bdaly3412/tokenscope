"""Upgrading the plugin must keep every profile ledger.

The ledger lives at ``<HERMES_HOME>/tokenscope/ledger.sqlite3``, outside the plugin folder, so
`hermes plugins update` / remove + install replace code only. These tests freeze each schema that
has shipped and check that the current observer, writers and readers keep the rows in it.
Do not edit the frozen schemas: add a new constant when the schema changes.
"""

import hashlib
import json
import sqlite3
import time
from contextlib import closing

import pytest

from tokenscope import core
from tokenscope.cli import main
from tokenscope.observer import Observer

HOOK = 'post_api_request'
_REQUESTS = '''CREATE TABLE IF NOT EXISTS requests (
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
# 4ab1b72 (2026-12-01): first observe-only baseline, no retention tables.
SCHEMA_BASELINE = _REQUESTS
# 8ec4978 (2026-12-01) through 0.2.0 / the installed 0.1.0 copy: receipt-time retention.
SCHEMA_RETENTION = _REQUESTS + '''CREATE TABLE IF NOT EXISTS request_receipts (event_id TEXT PRIMARY KEY, retain_until REAL NOT NULL);
CREATE INDEX IF NOT EXISTS request_receipts_expiry ON request_receipts(retain_until);
CREATE TABLE IF NOT EXISTS ledger_retention (legacy_retain_until REAL);
'''
OLD_ROWS = 200
OLD_HEALTH = {'worker_starts': 7, 'duplicates': 3, 'write_errors': 64, 'maintenance_errors': 288}


def _payload(i):
    return {'api_request_id': f'old-{i}', 'session_id': f'session-{i % 5}', 'turn_id': f'turn-{i}',
            'task_id': 'hermes-task' if i % 2 else None, 'model': 'claude-sonnet-5-5', 'started_at': 1000.0 + i,
            'ended_at': 1001.0 + i, 'usage': {'input_tokens': 10, 'cache_read_tokens': 90, 'cache_write_tokens': 0,
                                               'output_tokens': 5}}


def _old_row(i):
    """A row exactly as every shipped writer stored `_payload(i)`, built without today's code.

    The event identity (sha256 of hook, session, request id, start time) is frozen here on purpose: if a
    change alters it, replays of pre-upgrade events would stop deduplicating, and the test catches that.
    """
    event_id = hashlib.sha256(json.dumps([HOOK, f'session-{i % 5}', f'old-{i}', 1000.0 + i]).encode()).hexdigest()
    return (event_id, f'old-{i}', 'main', 'success', f'session-{i % 5}', f'turn-{i}',
            'hermes-task' if i % 2 else None, None, 'claude-sonnet-5-5', None, None, 1000.0 + i, 1001.0 + i,
            None, None, None, 100, 5, 90, 0, None)


def _old_ledger(path, schema, now):
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        with db:
            db.executescript(schema)
            for i in range(OLD_ROWS):
                row = _old_row(i)
                db.execute(f"INSERT INTO requests VALUES ({','.join('?' for _ in row)})", row)
                if schema is SCHEMA_RETENTION:
                    db.execute('INSERT INTO request_receipts VALUES (?, ?)', (row[0], now + 86400))
            if schema is SCHEMA_RETENTION:
                db.execute('INSERT INTO ledger_retention VALUES (NULL)')
            db.executemany('INSERT INTO observer_health VALUES (?, ?)', OLD_HEALTH.items())
            db.execute("INSERT INTO task_bindings VALUES ('hermes-task', 'migration')")


def _snapshot(path):
    with core.reader(path) as db:
        return (sorted(tuple(r) for r in db.execute('SELECT * FROM requests')),
                dict(db.execute('SELECT name, count FROM observer_health')),
                db.execute('SELECT * FROM task_bindings').fetchall())


@pytest.mark.parametrize('schema', [SCHEMA_BASELINE, SCHEMA_RETENTION], ids=['baseline', 'retention'])
def test_upgrade_keeps_rows_counters_and_bindings(tmp_path, monkeypatch, capsys, schema):
    path = tmp_path / 'ledger.sqlite3'
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    _old_ledger(path, schema, now)
    rows, health, bindings = _snapshot(path)
    assert len(rows) == OLD_ROWS

    # Readers work on an old ledger before any writer has migrated it.
    assert core.summary(path)['requests'] == OLD_ROWS
    assert main(['--db', str(path), 'stats']) == 0
    assert json.loads(capsys.readouterr().out)['coverage']['attribution']['explicit'] == OLD_ROWS // 2

    observer = Observer(path)
    callback = observer.callback(HOOK)
    callback(**_payload(0))  # a replay of an old event stays a duplicate
    callback(api_request_id='new-0', started_at=now)
    assert observer.close(timeout=15)

    new_rows, new_health, new_bindings = _snapshot(path)
    assert set(rows) <= set(new_rows) and len(new_rows) == OLD_ROWS + 1  # old rows kept bit for bit
    assert new_bindings == bindings
    added = {'worker_starts': 1, 'duplicates': 1}  # this run's start and its replay
    for name, count in health.items():
        assert new_health[name] == count + added.get(name, 0)  # counters carried over, not reset
    with core.reader(path) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        legacy, = db.execute('SELECT legacy_retain_until FROM ledger_retention').fetchone()
    # Baseline rows have no receipt time: they get one full retention window from the upgrade.
    assert legacy == (now + core.retention_window() if schema is SCHEMA_BASELINE else None)

    # A second start (gateway restart after the update) changes nothing that was already there.
    assert Observer(path).close(timeout=15)
    assert set(new_rows) <= set(_snapshot(path)[0])


def test_upgrade_never_expires_rows_inside_their_window(tmp_path, monkeypatch):
    path = tmp_path / 'ledger.sqlite3'
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', '100')
    _old_ledger(path, SCHEMA_BASELINE, now)
    assert Observer(path).close(timeout=15)
    now += 100
    assert Observer(path).close(timeout=15)
    assert core.summary(path)['requests'] == OLD_ROWS
    now += 1
    for _ in range(OLD_ROWS // 32 + 2):  # housekeeping prunes in bounded batches of 32
        assert Observer(path).close(timeout=15)
    assert core.summary(path)['requests'] == 0
    with core.reader(path) as db:
        assert dict(db.execute('SELECT name, count FROM observer_health'))['pruned'] == OLD_ROWS
