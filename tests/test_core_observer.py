import json
import sqlite3
import threading

from tokenscope.cli import main
from tokenscope.core import bind_task, inspect_task, record, summary
from tokenscope.observer import Observer


def test_explicit_binding_and_turnless_auxiliary_remain_distinct(tmp_path, capsys):
    db = tmp_path / 'ledger.sqlite3'
    cli = ['--db', str(db)]
    assert main([*cli, 'status']) == 0
    assert json.loads(capsys.readouterr().out)['ledger'] == 'not_initialized'
    assert not db.exists()
    payload = {'api_request_id': 'aux-request', 'aux_task': 'title', 'started_at': 1.0,
               'retry_count': 0, 'error': 'PRIVATE error body', 'error_type': 'RuntimeError'}
    assert record(db, 'post_auxiliary_call', payload)
    assert not record(db, 'post_auxiliary_call', payload)
    assert record(db, 'post_auxiliary_call', {**payload, 'started_at': 2.0, 'retry_count': 1,
                                             'error': None, 'task_id': 'hermes-id',
                                             'usage': {'prompt_tokens': 0, 'output_tokens': 0}})
    bind_task(db, 'hermes-id', 'migration')
    assert main([*cli, 'stats']) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['coverage']['attribution'] == {'explicit': 1, 'inferred': 0, 'unallocated': 1}
    assert data['coverage']['with_usage'] == data['coverage']['without_usage'] == 1
    assert main([*cli, 'task', 'inspect', 'migration']) == 0
    assert json.loads(capsys.readouterr().out)['requests'][0]['task_id'] == 'migration'
    assert main([*cli, 'task', 'export', '--unallocated']) == 0
    exported = capsys.readouterr().out
    assert 'PRIVATE' not in exported
    assert json.loads(exported)[0]['outcome'] == 'failed'
    assert main([*cli, 'doctor']) == 0
    assert json.loads(capsys.readouterr().out)['integrity'] == 'ok'


def test_observer_drops_overflow_and_drains_cleanly(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    release = threading.Event()
    entered = threading.Event()

    class PausedObserver(Observer):
        def _write(self, row):
            entered.set()
            assert release.wait(5)
            super()._write(row)

    observer = PausedObserver(db, capacity=1)
    try:
        enqueue = observer.callback('post_api_request')
        assert enqueue(api_request_id='one', response={'content': 'PRIVATE'}) is None
        assert entered.wait(5)
        enqueue(api_request_id='two', request={'authorization': 'PRIVATE'})
        enqueue(api_request_id='three')
        enqueue()
    finally:
        release.set()
        assert observer.close()
    assert summary(db)['requests'] == 2
    assert 'PRIVATE' not in json.dumps(inspect_task(db, None))
    with sqlite3.connect(db) as conn:
        health = dict(conn.execute('SELECT * FROM observer_health'))
    assert health['dropped'] == health['invalid'] == 1


def test_storage_failure_is_fail_open_and_recovers(tmp_path, caplog):
    db = tmp_path / 'blocked' / 'ledger.sqlite3'
    db.parent.write_text('PRIVATE')
    observer = Observer(db)
    try:
        enqueue = observer.callback('post_api_request')
        enqueue(api_request_id='lost')
        assert observer.queue.all_tasks_done.acquire(timeout=2)
        try:
            assert observer.queue.all_tasks_done.wait_for(lambda: not observer.queue.unfinished_tasks, timeout=5)
        finally:
            observer.queue.all_tasks_done.release()
        db.parent.unlink()
        enqueue(api_request_id='saved')
    finally:
        assert observer.close()
    assert summary(db)['requests'] == 1
    assert 'PRIVATE' not in caplog.text
    with sqlite3.connect(db) as conn:
        assert dict(conn.execute('SELECT * FROM observer_health'))['write_errors'] >= 1
