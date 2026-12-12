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
                if schema is not SCHEMA_BASELINE:
                    db.execute('INSERT INTO request_receipts VALUES (?, ?)', (row[0], now + 86400))
            if schema is not SCHEMA_BASELINE:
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


# First pre-release draft of the 0.3 fingerprint table (feat/cache-bust before review; never in a release). Kept
# frozen: a ledger written by it gains the later columns and the expiry index in place.
SCHEMA_CACHE_FINGERPRINTS = SCHEMA_RETENTION + '''CREATE TABLE IF NOT EXISTS cache_fingerprints (
    session_id TEXT NOT NULL, api_request_id TEXT NOT NULL, started_at REAL, key_id TEXT,
    system_hash TEXT, tools_hash TEXT, history_hash TEXT, history_prefix_hash TEXT,
    message_count INTEGER, prev_message_count INTEGER, tool_count INTEGER, tools_diff TEXT,
    retain_until REAL NOT NULL, PRIMARY KEY (session_id, api_request_id)
);
'''


@pytest.mark.parametrize('schema', [SCHEMA_BASELINE, SCHEMA_RETENTION], ids=['baseline', 'retention'])
def test_upgrade_adds_fingerprint_table_and_a_reader_of_the_old_schema_still_works(tmp_path, schema):
    path = tmp_path / 'ledger.sqlite3'
    now = time.time()
    _old_ledger(path, schema, now)
    rows, _, _ = _snapshot(path)
    with core.reader(path) as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='cache_fingerprints'").fetchone() is None
    from tokenscope.cachebust import report
    assert report(path)['fingerprint_rows'] == 0  # the new reader copes with a ledger no writer has migrated

    assert Observer(path).close(timeout=15)  # any new writer start migrates
    with core.reader(path) as db:
        columns = [r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')]
    assert tuple(columns) == core.FINGERPRINT_COLUMNS
    with core.reader(path) as db:
        assert core._has_table(db, 'cache_fingerprints_expiry')  # the expiry index
    assert set(rows) <= set(_snapshot(path)[0])
    # What an older plugin version does against a ledger that has the new table: it ignores it.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT count(*) FROM requests').fetchone()[0] == OLD_ROWS
    assert core.summary(path)['requests'] == OLD_ROWS


def test_new_schema_ledger_reopens_unchanged(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    now = time.time()
    _old_ledger(path, SCHEMA_CACHE_FINGERPRINTS, now)
    before = _snapshot(path)
    assert Observer(path).close(timeout=15)
    assert set(before[0]) <= set(_snapshot(path)[0])
    with core.reader(path) as db:
        assert tuple(r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')) == core.FINGERPRINT_COLUMNS
        assert core._has_table(db, 'cache_fingerprints_expiry')


def test_ledger_over_budget_still_opens_after_upgrade_and_recovers(tmp_path, monkeypatch):
    """The fingerprint migration is not gated by the disk budget, so a ledger over it (here: a WAL left behind by a
    crash, which another open connection stops SQLite reclaiming on close) still opens. Housekeeping then
    checkpoints and prunes, as it did before the table existed."""
    path = tmp_path / 'ledger.sqlite3'
    now = time.time()
    _old_ledger(path, SCHEMA_RETENTION, now)
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        pages, page = db.execute('PRAGMA page_count').fetchone()[0], db.execute('PRAGMA page_size').fetchone()[0]
    # admit()'s estimate for this ledger with an empty WAL, plus room for the migration and one prune batch
    budget = core.ledger_bytes(path) + 2 * pages * (page + 24) + 96 * 1024 + 64 * 1024
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute('PRAGMA wal_autocheckpoint=0')
        for i in range(60):  # rewrite pages and end where they started: only the WAL grows
            db.execute('UPDATE requests SET model = ?', ('scratch' if i % 2 == 0 else 'claude-sonnet-5-5',))
        wal = (tmp_path / 'ledger.sqlite3-wal').read_bytes()  # what a crash would leave behind
    (tmp_path / 'ledger.sqlite3-wal').write_bytes(wal)
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(budget))
    monkeypatch.setattr(time, 'time', lambda: now + 2 * 86400)  # every old row has expired
    with closing(sqlite3.connect(path)) as other:  # e.g. an idle dashboard or CLI connection
        assert other.execute('SELECT count(*) FROM requests').fetchone()[0] == OLD_ROWS
        assert core.ledger_bytes(path) > budget
        with pytest.raises(core.LedgerFull):  # what gating the new table on the budget refused
            core.admit(other, path, budget)
        for _ in range(3):
            assert Observer(path).close(timeout=15)
        assert core.ledger_bytes(path) <= budget
    with core.reader(path) as db:
        assert core._has_table(db, 'cache_fingerprints')
        left = db.execute('SELECT count(*) FROM requests').fetchone()[0]
        counts = dict(db.execute('SELECT name, count FROM observer_health'))
    assert left < OLD_ROWS and counts['pruned'] == OLD_ROWS - left
