"""Offline storage check for a proposed, single-writer pilot envelope."""
import json
import time

from tokenscope import core
from tokenscope.observer import Observer


DAY = 86_400
BUDGET = 64 * 1024 * 1024


def test_one_profile_storage_envelope(tmp_path, monkeypatch):
    # Conservative proposed pilot cap: 240 requests/day, 60 per burst. Virtual
    # receipt days exercise retention; writes, concurrent reads and drain are real.
    for name, value in {'QUEUE_CAPACITY': 512, 'RETENTION_SECONDS': 7 * DAY,
                        'MAX_BYTES': BUDGET, 'WRITE_RETRIES': 3}.items():
        monkeypatch.setenv('TOKENSCOPE_' + name, str(value))
    path = tmp_path / 'ledger.sqlite3'
    clock = 1_800_000_000
    monkeypatch.setattr(core.time, 'time', lambda: clock)
    max_bytes = 0

    def event(callback, day, number):
        callback(api_request_id=f'fixture-{day}-{number}', session_id=f'fixture-session-{day}',
                 started_at=clock - 1, ended_at=clock, provider='custom', model='fixture-model',
                 usage={'prompt_tokens': 21, 'completion_tokens': 8})

    def drained(observer):
        with observer.queue.all_tasks_done:
            assert observer.queue.all_tasks_done.wait_for(lambda: not observer.queue.unfinished_tasks, timeout=15)

    def size():
        return sum(p.stat().st_size for p in tmp_path.glob('ledger.sqlite3*'))

    # Seed with a real observer. Close/reopen per virtual day to force the same
    # expiry pass as clean teardown and keep the virtual clock fixed while writing.
    for day in range(8):
        clock += DAY + 1
        observer = Observer(path)
        try:
            callback = observer.callback('post_api_request')
            for burst in range(4):
                if burst == 0 and day:
                    with core.reader(path) as snapshot:
                        assert snapshot is not None
                        before = snapshot.execute('SELECT count(*) FROM requests').fetchone()[0]
                        for i in range(60):
                            event(callback, day, i)
                        drained(observer)
                        max_bytes = max(max_bytes, size())
                        assert snapshot.execute('SELECT count(*) FROM requests').fetchone()[0] == before
                else:
                    for i in range(burst * 60, (burst + 1) * 60):
                        event(callback, day, i)
                    drained(observer)
                    max_bytes = max(max_bytes, size())
            # Replay an unexpired event with the same request identity.
            event(callback, day, 0)
        finally:
            assert observer.close()
        expected = min(day + 1, 7) * 240
        remaining = core.summary(path)['requests']
        if day < 7:
            assert remaining == expected  # Never prune unexpired receipts.
    # The expiry sweep is bounded: one batch of core.PRUNE_BATCH rows per maintenance tick (about a
    # second apart while rows remain), so give every pending batch a tick plus slack for a slow CI host
    # rather than a fixed five seconds; don't confuse one batch with retention failure.
    pending_after_first_pass = remaining - expected
    assert 0 <= pending_after_first_pass <= 240
    maintenance = Observer(path)
    try:
        deadline = time.monotonic() + 5 + 2 * -(-pending_after_first_pass // core.PRUNE_BATCH)
        while core.summary(path)['requests'] > expected and time.monotonic() < deadline:
            time.sleep(.1)
    finally:
        assert maintenance.close()
    assert core.summary(path)['requests'] == expected
    max_bytes = max(max_bytes, size())

    with core.reader(path) as db:
        assert db is not None
        counters = dict(db.execute('SELECT name, count FROM observer_health'))
        assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    assert counters.get('duplicates') == 8
    assert counters.get('pruned') == 240
    assert all(counters.get(key, 0) == 0 for key in
               ('dropped', 'disk_dropped', 'retry_exhausted', 'permanent', 'invalid', 'write_errors', 'maintenance_errors'))
    assert 0 < max_bytes <= BUDGET
    print(json.dumps({'days': 8, 'unique_submitted': 1920, 'requests_per_day': 240,
                      'requests_per_burst': 60, 'retained': 1680, 'counters': counters,
                      'expired_pending_after_first_run': pending_after_first_pass,
                      'max_sampled_ledger_and_sidecars_bytes': max_bytes, 'budget_bytes': BUDGET}))
