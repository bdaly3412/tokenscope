import json
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from tokenscope import core
from tokenscope.core import connect_writer, inspect_task, record, summary


def test_ledger_is_idempotent_and_tracks_reported_usage(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    report = {'api_request_id': 'turn-1:api:1', 'session_id': 'session-1',
              'provider': 'anthropic', 'api_mode': 'anthropic_messages',
              'usage': {'input_tokens': 4, 'prompt_tokens': 13, 'output_tokens': 6,
                        'cache_read_tokens': 7, 'cache_write_tokens': 2, 'reasoning_tokens': 3}}
    assert record(db, 'post_api_request', report)
    assert not record(db, 'post_api_request', report)
    assert record(db, 'api_request_error', {**report, 'usage': None, 'ended_at': 18.5,
                                         'error': {'type': 'RateLimitError', 'message': 'not stored'},
                                         'status_code': 429})
    data = summary(db)
    assert json.loads(json.dumps(data)) == data
    assert (data['requests'], data['input_tokens'], data['output_tokens'], data['cached_input_tokens']) == (2, 13, 6, 7)
    assert (data['cache_write_tokens'], data['reasoning_tokens']) == (2, 3)
    assert data['coverage']['with_usage'] == 1
    assert data['coverage']['failed'] == 1
    assert data['tasks'][0]['attribution'] == 'inferred'
    assert data['account']['quota_remaining'] is None
    with sqlite3.connect(db) as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone() == ('wal',)


def test_auxiliary_stream_handoff_is_not_a_confirmed_completion(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    assert record(db, 'post_auxiliary_call', {'api_request_id': 'stream', 'aux_task': 'vision',
                                             'streaming': True, 'usage': None, 'error': None})
    assert inspect_task(db, None)[0]['outcome'] == 'stream_handoff'
    assert summary(db)['coverage']['stream_handoffs'] == 1


def test_main_retries_can_share_a_logical_id(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    common = {'api_request_id': 'turn:api:1', 'started_at': 1.0, 'retry_count': 0}
    for ended in (2.0, 3.0):
        assert record(db, 'api_request_error', {**common, 'ended_at': ended})
        assert not record(db, 'api_request_error', {**common, 'ended_at': ended})
    assert record(db, 'post_api_request', common)
    assert record(db, 'post_api_request', {**common, 'started_at': 4.0})
    assert summary(db)['requests'] == 4


def test_stats_cli_preserves_field_coverage_and_failed_only_task(tmp_path, capsys):
    from tokenscope.cli import main
    from tokenscope.core import connect_writer

    db = tmp_path / 'ledger.sqlite3'
    for initialize in (False, True):
        if initialize:
            connect_writer(db).close()
        empty = summary(db)
        assert empty['requests'] == 0
        assert empty['input_tokens'] is None
        assert empty['field_coverage']['input_tokens'] == 0

    assert record(db, 'post_api_request', {
        'api_request_id': 'partial-1', 'task_id': 'partial',
        'usage': {'prompt_tokens': 0, 'output_tokens': 8},
    })
    assert record(db, 'post_api_request', {
        'api_request_id': 'partial-2', 'task_id': 'partial',
        'usage': {'prompt_tokens': 0},
    })
    assert record(db, 'api_request_error', {
        'api_request_id': 'failed-1', 'task_id': 'failed-only',
    })
    assert main(['--db', str(db), 'stats']) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['requests'] == 3
    assert data['input_tokens'] == 0
    assert data['field_coverage']['input_tokens'] == 2
    assert data['output_tokens'] == 8
    assert data['field_coverage']['output_tokens'] == 1
    assert data['cached_input_tokens'] is None
    assert data['field_coverage']['cached_input_tokens'] == 0
    rows = {row['task_id']: row for row in data['tasks']}
    mixed = rows['hermes:partial']
    assert (mixed['input_tokens'], mixed['field_coverage']['input_tokens'], mixed['requests']) == (0, 2, 2)
    assert (mixed['output_tokens'], mixed['field_coverage']['output_tokens']) == (8, 1)
    failed = rows['hermes:failed-only']
    assert failed['failed'] == failed['requests'] == 1
    assert failed['input_tokens'] is None and failed['field_coverage']['input_tokens'] == 0


def test_text_for_a_terminal_keeps_line_breaks_and_escapes_what_acts_on_it():
    assert core.plain('a\x07\x1b[31m\n\tb\u202e\U000e0001\ud800\u00e9') == 'a\\u0007\\u001b[31m\n\tb\\u202e\\udb40\\udc01\\ud800\u00e9'


def test_a_ledger_over_the_default_limit_gets_room_for_a_quarter_more(monkeypatch):
    """What it holds, and what one write of all of it takes beside it, doubled from the default until a quarter more fits."""
    monkeypatch.setattr(core, '_stored_settings', lambda db: {})
    monkeypatch.delenv(core.MAX_BYTES, raising=False)
    monkeypatch.setattr(core, '_budget', lambda pages, size: 0)
    mib = 1024**2

    def limit(need):  # a database of so many pages of one byte
        answers = iter([(need - core.HEALTH_RESERVE,), (1,)])
        return core._outgrown(SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchone=lambda: next(answers))))
    assert [limit(int(n * mib)) for n in (64, 65, 65.1, 102.4, 102.5, 204.9)] == [None, None, 128 * mib, 128 * mib, 256 * mib, 512 * mib]


def test_the_ends_of_the_range_of_a_ledger_setting_are_in_it(monkeypatch):
    for name, (low, high) in core.LEDGER_SETTINGS.items():
        for value in (low, high):
            monkeypatch.setenv(name, str(value))
            assert core.ledger_setting(name) == (value, 'environment')
        for value in (low - 1, high + 1):
            monkeypatch.setenv(name, str(value))
            with pytest.raises(ValueError, match=f'between {low} and {high}'):
                core.ledger_setting(name)


@pytest.mark.skipif(os.name != 'posix', reason='file modes')
def test_only_you_can_read_a_ledger(tmp_path):
    """It says which models were used and when. A ledger of an earlier version is closed to others once, by its upgrade."""
    db_path = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    modes = lambda: {p.name: p.stat().st_mode & 0o777 for p in db_path.parent.iterdir()}  # noqa: E731
    before = os.umask(0o022)
    try:
        with closing(connect_writer(db_path)) as db:
            assert set(modes().values()) == {0o600} and len(modes()) == 3  # the write-ahead log and its index too
            db.execute('PRAGMA user_version = 4')
        with closing(sqlite3.connect(db_path)) as db:  # as an earlier version left it, still open in another process
            db.execute('SELECT count(*) FROM requests')
            for p in db_path.parent.iterdir():
                p.chmod(0o644)
            connect_writer(db_path).close()
            assert set(modes().values()) == {0o600}
            db_path.chmod(0o640)  # someone shares it on purpose
            connect_writer(db_path).close()
            assert modes()[db_path.name] == 0o640
    finally:
        os.umask(before)
