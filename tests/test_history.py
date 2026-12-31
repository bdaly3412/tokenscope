"""#142: daily aggregates that outlive the ledger's rows. Missing stays missing, and a comparison must be able to say it cannot tell.

Rows go through the real writer into SQLite. T is a fixed noon UTC; a day is a UTC day.
"""
import json
import os
import random
import sqlite3
import subprocess
import sys
import threading
import time
from collections import defaultdict
from contextlib import closing
from types import SimpleNamespace
from pathlib import Path

import pytest
from test_json_schemas import SCHEMAS, check
from test_measurement_integrity import Ledger, usage

from tokenscope import core, experiment as ex, history, measure, outcomes, sdk, sources
from tokenscope.cli import main
from tokenscope.diagnose import DEFAULT_WEIGHTS

DAY = history.DAY
T = 20_600 * DAY + DAY // 2
D = T // DAY
SMALL, LARGE = usage(20_000, 15_000, 1_000, 200), usage(40_000, 30_000, 2_000, 200)
COUNTERS = core.TOKEN_FIELDS


def ledger(home, profile='default'):
    return (home if profile == 'default' else home / 'profiles' / profile) / 'tokenscope' / 'ledger.sqlite3'


def store(home, profile='default'):
    return history.path_of(ledger(home, profile))


def put(home, *calls, profile='default'):
    """calls: (id, time, usage or None, session id)."""
    led = Ledger(home, profile)
    for eid, t, use, sid in calls:
        led.ok(sid, t, use)
        led.rows[-1][1]['api_request_id'] = eid
    led.write()


def sql(path, statement, *args):
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(statement, args).fetchall()


def prune(home, where='1', profile='default'):
    """As core.maintain: the rows go, and the ledger counts them."""
    with closing(sqlite3.connect(ledger(home, profile))) as db, db:
        n = db.execute(f'DELETE FROM requests WHERE {where}').rowcount
        db.execute('DELETE FROM request_receipts WHERE event_id NOT IN (SELECT event_id FROM requests)')
        core.add_health(db, {'pruned': n})
    return n


def roll(home, now=T, profile='default'):
    return history.roll(ledger(home, profile), now=now)


def usage_rows(home, day=None):
    with closing(sqlite3.connect(store(home))) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('SELECT * FROM usage' + ('' if day is None else f' WHERE day = {day}'))]


def dump(home):
    """Everything stored except when it was last looked at."""
    with closing(sqlite3.connect(store(home))) as db:
        return {t: sorted(map(repr, db.execute(f'SELECT * FROM {t}' + (" WHERE name != 'rolled_at'" if t == 'meta' else ''))))
                for t in ('meta', 'day', 'usage', 'session', 'gap', 'config')}


def gaps(home):
    return {(why, first, last): n for first, last, why, n in sql(store(home), 'SELECT * FROM gap')}


def daily(home, day, now=T):
    d = history.build(home, now=now, store=home / 'none.json')
    return next(x for x in d['daily'] if x['day'] == history.day_text(day))


# ---- what a day holds --------------------------------------------------------------------------------------------------

def test_an_unreported_counter_stays_null_with_its_calls_counted_beside_the_sum(tmp_path):
    put(tmp_path, ('a', T - DAY, usage(1000, 600, 100, 10), 's'), ('b', T - DAY, usage(3000, 0, 0, 30), 's'), ('c', T - DAY, None, 's'),
        ('d', T - DAY, dict(prompt_tokens=500, output_tokens=5), 's'))
    roll(tmp_path)
    rows = sources.load_attempts(tmp_path)
    groups = usage_rows(tmp_path)
    for k in COUNTERS:
        reported = [r[k] for r in rows if r[k] is not None]
        assert sum(g['calls'] for g in groups if g[k] is not None) == len(reported)
        assert sum(g[k] for g in groups if g[k] is not None) == sum(reported)
    assert any(all(g[k] is None for k in COUNTERS) and g['calls'] == 1 for g in groups)
    p = history.build(tmp_path, now=T, store=tmp_path / 'none')['periods']['after']
    assert p['tokens']['cache_write_tokens'] == dict(reported=100, calls_reporting=2, calls_not_reporting=2)
    assert p['calls'] == 4 and p['unknown_usage_calls'] == 2 and p['weighted_bounds'][1] is None
    assert p['weighted'] == 535 + 3150  # 300 + 60 + 125 + 50, and 3000 + 150


def test_the_bounds_of_a_day_are_the_sum_of_the_bounds_of_its_calls(tmp_path):
    rng = random.Random(5)
    put(tmp_path, *[(f'e{i}', T - DAY, usage(1000), f's{i % 9}') for i in range(400)])
    with closing(sqlite3.connect(ledger(tmp_path))) as db, db:  # every pattern of missing counters, and contradictions
        for i in range(1, 401):
            size = rng.randrange(2000, 9000)
            values = [size, rng.randrange(500), rng.randrange(1000), rng.randrange(900), rng.randrange(100)]
            values = [None if rng.random() < 0.2 else v for v in values]
            if i % 40 == 0:
                values[0], values[2] = 100, 5000
            db.execute('UPDATE requests SET input_tokens=?, output_tokens=?, cached_input_tokens=?, cache_write_tokens=?, reasoning_tokens=? WHERE rowid=?',
                       (*values, i))
    roll(tmp_path)
    rows = sources.load_attempts(tmp_path)
    split = [c for i, g in enumerate(usage_rows(tmp_path)) for c in history._calls(dict(g, profile='default'), i, T)]
    assert len(split) == 400
    for only in (lambda r: True, measure.usage_known, lambda r: r['output_tokens'] is not None and r['input_tokens'] is not None):
        lo, hi = measure.add(measure.bounds(r, DEFAULT_WEIGHTS) for r in rows if only(r))
        again = measure.add(measure.bounds(c, DEFAULT_WEIGHTS) for c in split if only(c) or c['input_tokens'] == 0 and only(dict(c, input_tokens=1)))
        if only(dict.fromkeys(COUNTERS)):
            assert again == pytest.approx((lo, hi))
            assert measure.add(measure.bounds(g, DEFAULT_WEIGHTS) for g in usage_rows(tmp_path)) == pytest.approx((lo, hi))
    assert sum(map(measure.usage_known, split)) == sum(map(measure.usage_known, rows))
    known = [measure.add(measure.bounds(r, DEFAULT_WEIGHTS) for r in some if measure.usage_known(r)) for some in (rows, split)]
    assert known[0] == pytest.approx(known[1])


def test_calls_without_a_usable_time_are_in_no_day(tmp_path):
    put(tmp_path, ('a', T - DAY, SMALL, 's'), ('b', T + 900 * DAY, SMALL, 's'), ('c', T - DAY, SMALL, 's'))
    sql(ledger(tmp_path), 'UPDATE requests SET started_at = NULL WHERE rowid = 3')
    roll(tmp_path)
    assert sorted(sql(store(tmp_path), 'SELECT day, calls FROM day')) == [(-1, 2), (D - 1, 1)]
    assert '2 calls without a usable start time are in no day' in history.build(tmp_path, now=T, store=tmp_path / 'none')['notes']


# ---- rolling up again --------------------------------------------------------------------------------------------------

def test_rolling_up_again_changes_nothing(tmp_path):
    put(tmp_path, *[(f'e{i}', T - i * DAY / 3, SMALL if i % 4 else None, f's{i % 5}') for i in range(20)])
    assert roll(tmp_path) is True
    first = dump(tmp_path)
    roll(tmp_path)
    roll(tmp_path, T + 60)
    assert dump(tmp_path) == first
    assert history.roll(ledger(tmp_path), max_age=3600, now=T + 120) is False


def test_a_late_row_and_a_completed_counter_reach_the_day_while_its_rows_exist(tmp_path):
    put(tmp_path, ('a', T - 2 * DAY, None, 's'), ('b', T - 2 * DAY, SMALL, 's'))
    roll(tmp_path)
    sql(ledger(tmp_path), 'UPDATE requests SET input_tokens = 700, output_tokens = 7, cached_input_tokens = 0, cache_write_tokens = 0 '
                          'WHERE input_tokens IS NULL')
    put(tmp_path, ('late', T - 2 * DAY, SMALL, 's2'))
    roll(tmp_path)
    rows = usage_rows(tmp_path, D - 2)
    assert sum(r['calls'] for r in rows) == 3 and sum(r['input_tokens'] for r in rows) == 700 + 2 * 20_000
    assert gaps(tmp_path) == {}


def test_a_day_is_never_lowered_erased_or_counted_twice_after_its_rows_are_pruned(tmp_path):
    calls = [(f'e{i}', T - 2 * DAY + i, SMALL, 's') for i in range(6)]
    put(tmp_path, *calls)
    roll(tmp_path)
    first = usage_rows(tmp_path, D - 2)
    prune(tmp_path, 'rowid <= 4')
    roll(tmp_path)
    assert usage_rows(tmp_path, D - 2) == first
    put(tmp_path, *calls)  # the transcripts are ingested again: calls that were counted, now with less than is known here
    sql(ledger(tmp_path), 'UPDATE requests SET input_tokens = NULL')
    prune(tmp_path, 'rowid = 5')
    put(tmp_path, ('new', T - 2 * DAY + 50, SMALL, 's'))
    roll(tmp_path)
    for _ in range(2):
        rows = usage_rows(tmp_path, D - 2)
        assert sum(r['calls'] for r in rows) == 7 and sum(r['input_tokens'] for r in rows) == 7 * 20_000
        prune(tmp_path)
        roll(tmp_path)
    assert gaps(tmp_path) == {}  # every pruned row had been counted, so the day is still whole


def batch(name, n, use=SMALL):
    return [(f'{name}{i}', T + i, use, 's') for i in range(n)]


def expired(home, *calls, after):
    """The calls are counted on day D, their rows expire a week later, and the clock moves on to `after` days."""
    put(home, *calls)
    roll(home)
    prune(home)
    roll(home, T + 8 * DAY)
    roll(home, T + after * DAY)
    return T + after * DAY


def close(home, day=D):
    """As versions that kept no digests after 35 days, and as _trim above the size limit."""
    sql(store(home), 'UPDATE day SET seen = NULL, gone = NULL WHERE day = ?', day)


@pytest.mark.parametrize('after', [8, 36, 390])
@pytest.mark.parametrize('n', [5, 10, 11])
def test_late_calls_are_added_however_many_and_however_late(tmp_path, n, after):
    now = expired(tmp_path, *batch('old', 10), after=after)
    put(tmp_path, *batch('new', n))
    for _ in range(2):  # their rows expire too
        roll(tmp_path, now)
        rows = usage_rows(tmp_path, D)
        assert sum(r['calls'] for r in rows) == 10 + n and sum(r['input_tokens'] for r in rows) == (10 + n) * 20_000
        assert sql(store(tmp_path), 'SELECT calls FROM day WHERE day = ?', D) == [(10 + n,)] and gaps(tmp_path) == {}
        prune(tmp_path)


@pytest.mark.parametrize('after', [8, 36, 390])
def test_counted_calls_that_come_again_change_nothing_alone_or_among_new_ones(tmp_path, after):
    now = expired(tmp_path, *batch('old', 10), after=after)
    before = usage_rows(tmp_path, D)
    for part in (4, 10):
        put(tmp_path, *batch('old', part))
        roll(tmp_path, now)
        assert usage_rows(tmp_path, D) == before
        prune(tmp_path)
        roll(tmp_path, now)
        assert usage_rows(tmp_path, D) == before and gaps(tmp_path) == {}
    put(tmp_path, *batch('old', 6), *batch('new', 3))
    for _ in range(2):
        roll(tmp_path, now)
        assert sum(r['calls'] for r in usage_rows(tmp_path, D)) == 13 and gaps(tmp_path) == {}
        prune(tmp_path)


@pytest.mark.parametrize('names', [[('new', 5)], [('new', 10)], [('new', 11)], [('old', 10)], [('old', 5), ('new', 5)]])
def test_any_row_on_a_day_without_digests_marks_it_and_changes_no_sum(tmp_path, names):
    now = expired(tmp_path, ('first', T - 2 * DAY, SMALL, 's'), *batch('old', 10), after=40)
    close(tmp_path)
    before = usage_rows(tmp_path, D)
    roll(tmp_path, now)
    assert gaps(tmp_path) == {} and daily(tmp_path, D, now)['weighted_bounds'][1] is not None  # nothing came: still whole
    put(tmp_path, *(c for name, n in names for c in batch(name, n)))
    for _ in range(2):
        roll(tmp_path, now)
        x = daily(tmp_path, D, now)
        assert usage_rows(tmp_path, D) == before and gaps(tmp_path) == {('late', D, D): 0}
        assert x['calls'] == 10 and x['weighted_bounds'][1] is None and history.GAPS['late'] in x['partly_recorded']['default']
        prune(tmp_path)


def test_late_rows_an_earlier_version_let_pass_are_marked_on_the_first_update(tmp_path):
    now = expired(tmp_path, *batch('old', 10), after=40)
    close(tmp_path)
    put(tmp_path, *batch('new', 5))
    with closing(sqlite3.connect(ledger(tmp_path))) as db:  # what that version stored after it had looked at the five rows
        sig = db.execute(f"SELECT {history._SIG.replace('min(event_id), max(event_id), ', '')} FROM requests").fetchone()
    sql(store(tmp_path), 'UPDATE day SET live = 5, sig = ? WHERE day = ?', json.dumps(sig), D)
    roll(tmp_path, now)
    assert gaps(tmp_path) == {('late', D, D): 0}


def test_other_calls_in_an_emptied_ledger_are_not_taken_for_the_counted_ones(tmp_path):
    put(tmp_path, *batch('old', 10, None))
    roll(tmp_path)
    prune(tmp_path)
    put(tmp_path, *batch('new', 10, None))  # the same row numbers, and no usage to tell them apart
    roll(tmp_path)
    assert sum(r['calls'] for r in usage_rows(tmp_path, D)) == 20


def test_every_late_compression_is_counted(tmp_path):
    def compressions(name, n):
        put(tmp_path, *batch(name, n))
        sql(ledger(tmp_path), "UPDATE requests SET kind = 'auxiliary', aux_task = 'compression'")
    compressions('old', 5)
    roll(tmp_path)
    prune(tmp_path)
    roll(tmp_path, T + 8 * DAY)
    compressions('new', 3)
    roll(tmp_path, T + 40 * DAY)
    assert sql(store(tmp_path), 'SELECT compressions FROM day WHERE day = ?', D) == [(8,)]


# ---- what is missing stays marked --------------------------------------------------------------------------------------

def test_rows_pruned_before_the_first_roll_mark_every_day_they_may_have_been_in_for_ever(tmp_path):
    put(tmp_path, ('a', T - 9 * DAY, SMALL, 's'), ('b', T - 8 * DAY, SMALL, 's'), ('c', T - 2 * DAY, SMALL, 's'))
    prune(tmp_path, f'started_at < {T - 8.5 * DAY}')
    roll(tmp_path)
    (key, n), = gaps(tmp_path).items()
    assert key[:2] == ('pruned', 0) and key[2] >= D - 8 and n == 1
    for now in (T, T + 5 * DAY):
        roll(tmp_path, now)
        x = daily(tmp_path, D - 8, now)
        assert x['calls'] == 1 and history.GAPS['pruned'] in x['partly_recorded']['default'] and x['weighted_bounds'][1] is None


def test_rows_that_came_and_went_between_two_rolls_are_a_gap(tmp_path):
    put(tmp_path, ('a', T - DAY, SMALL, 's'))
    roll(tmp_path)
    put(tmp_path, ('b', T + 60, SMALL, 's'), ('c', T + 70, SMALL, 's'))
    prune(tmp_path, f'started_at > {T}')
    roll(tmp_path, T + 20 * DAY)
    # calls are recorded as they are made: these came after the last roll, less a day, and expired at least 7 days before this one
    assert gaps(tmp_path) == {('pruned', D - 1, D + 13): 2}


def test_dropped_calls_and_a_replaced_ledger_mark_their_days(tmp_path):
    put(tmp_path, ('a', T - DAY, SMALL, 's'))
    roll(tmp_path)
    with closing(sqlite3.connect(ledger(tmp_path))) as db, db:
        core.add_health(db, {'dropped': 3})
    roll(tmp_path, T + DAY)
    assert gaps(tmp_path) == {('dropped', D, D + 1): 3}
    for p in ledger(tmp_path).parent.glob('ledger.sqlite3*'):
        p.unlink()
    put(tmp_path, ('z', T + DAY, SMALL, 's'))
    roll(tmp_path, T + 2 * DAY)
    assert gaps(tmp_path)['replaced', D + 1, D + 2] == 1
    assert sum(r['calls'] for r in usage_rows(tmp_path)) == 2  # the day of the lost ledger is kept
    d = history.build(tmp_path, now=T + 3 * DAY, store=tmp_path / 'none')
    assert d['periods']['after']['may_be_missing_calls'] == dict(pruned=0, replaced=1, dropped=3)
    assert d['periods']['after']['weighted_bounds'][1] is None


def test_the_first_day_and_an_unfinished_day_are_partial_and_a_day_before_the_record_is_not_zero(tmp_path):
    put(tmp_path, *[(f'e{i}', T - 3 * DAY + i * DAY, SMALL, 's') for i in range(3)])
    roll(tmp_path, T - DAY)
    ledger(tmp_path).rename(tmp_path / 'away')  # so that only the store speaks
    x = {k: daily(tmp_path, D - k) for k in (4, 3, 2, 1)}
    assert x[4]['calls'] is None and x[4]['weighted'] is None
    assert x[3]['partly_recorded'] == {'default': ['the record starts during this day']}
    assert x[2]['partly_recorded'] == {} and x[2]['calls'] == 1 and x[2]['weighted_bounds'][1] is not None
    assert x[1]['partly_recorded'] == {'default': ['it had not ended when it was last recorded']}


def test_a_day_without_calls_inside_the_record_is_zero_calls(tmp_path):
    put(tmp_path, ('a', T - 9 * DAY, SMALL, 's'), ('b', T - 3 * DAY, SMALL, 's'))
    roll(tmp_path)
    x = daily(tmp_path, D - 5)
    assert x['calls'] == 0 and x['weighted'] == 0 and x['partly_recorded'] == {}


# ---- writers, crashes, damaged stores ----------------------------------------------------------------------------------

def test_many_writers_at_once_count_every_call_once(tmp_path):
    put(tmp_path, *[(f'e{i}', T - i * 600, SMALL, f's{i % 7}') for i in range(300)])
    errors = []

    def work():
        try:
            history.roll(ledger(tmp_path), now=T, timeout=30)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and sum(r['calls'] for r in usage_rows(tmp_path)) == 300 and gaps(tmp_path) == {}


def test_a_failure_half_way_leaves_the_store_as_it_was(tmp_path, monkeypatch):
    put(tmp_path, ('a', T - DAY, SMALL, 's'))
    roll(tmp_path)
    before = dump(tmp_path)
    put(tmp_path, ('b', T - DAY, SMALL, 's'), ('c', T - 2 * DAY, SMALL, 's'))
    monkeypatch.setattr(history, '_roll_config', lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        roll(tmp_path)
    assert dump(tmp_path) == before
    monkeypatch.undo()
    roll(tmp_path)
    assert sum(r['calls'] for r in usage_rows(tmp_path)) == 3


KILLED = '''
import os, sys
from tokenscope import history

def die(db, now):
    db.execute('PRAGMA cache_size = 1')  # so that changed pages reach the file before the commit that never comes
    db.execute('UPDATE usage SET calls = calls + 1000')
    os._exit(9)

history._trim = die
history.roll(sys.argv[1], now=float(sys.argv[2]))
'''


def test_a_process_killed_inside_the_transaction_loses_nothing(tmp_path):
    put(tmp_path, ('a', T - DAY, SMALL, 's'))
    roll(tmp_path)
    put(tmp_path, *[(f'n{i}', T - DAY + i, SMALL, f's{i}') for i in range(3000)])
    done = subprocess.run([sys.executable, '-c', KILLED, str(ledger(tmp_path)), str(T)], cwd=Path(__file__).parents[1], timeout=60)
    assert done.returncode == 9
    roll(tmp_path)  # rolls the journal back, if one was left
    assert sum(r['calls'] for r in usage_rows(tmp_path)) == 3001 and gaps(tmp_path) == {}


def spoil(path, how):
    if how == 'garbage':
        path.write_bytes(b'not a database at all' * 100)
    elif how == 'torn':
        path.write_bytes(path.read_bytes()[:-5000] + b'\0' * 700)
    elif how == 'newer':
        sql(path, 'PRAGMA user_version = 99')
    elif how == 'foreign':
        path.unlink()
        sql(path, 'CREATE TABLE something (x)')


@pytest.mark.parametrize('how', ['garbage', 'torn', 'newer', 'foreign'])
def test_a_store_that_cannot_be_used_is_reported_and_left_alone(tmp_path, how):
    put(tmp_path, *[(f'e{i}', T - i * 3000, SMALL, f's{i}') for i in range(200)])
    roll(tmp_path)
    spoil(store(tmp_path), how)
    before = store(tmp_path).read_bytes()
    with pytest.raises((history.HistoryError, sqlite3.DatabaseError)):
        roll(tmp_path)
    (name, what), = history.failed(history.update(tmp_path, now=T))
    assert name == 'default' and {'newer': 'newer tokenscope', 'foreign': 'not a tokenscope history'}.get(how, 'damaged') in what
    d = history.build(tmp_path, now=T, store=tmp_path / 'none')
    assert d['answer'] == 'cannot_tell' and any('the history of default cannot be used' in r for r in d['reasons'])
    assert d['store']['profiles'][0]['usable'] is False
    assert main(['history', 'update', '--home', str(tmp_path)]) == 2
    assert store(tmp_path).read_bytes() == before


def test_a_newer_ledger_is_not_rolled_up(tmp_path):
    put(tmp_path, ('a', T - DAY, SMALL, 's'))
    sql(ledger(tmp_path), f'PRAGMA user_version = {core.LEDGER_SCHEMA_VERSION + 1}')
    with pytest.raises(history.HistoryError, match='newer tokenscope'):
        roll(tmp_path)


# ---- limits ------------------------------------------------------------------------------------------------------------

def test_days_older_than_the_limit_go_and_are_not_reported_as_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(history, 'MAX_DAYS', 40)
    put(tmp_path, *[(f'e{i}', T - i * DAY, SMALL, f's{i}') for i in range(60)])
    roll(tmp_path)
    roll(tmp_path, T + 10 * DAY)
    assert sql(store(tmp_path), 'SELECT min(day), count(*) FROM day') == [(D - 30, 31)]
    assert gaps(tmp_path) == {}  # the rows are still in the ledger: nothing was lost or replaced
    prune(tmp_path, f'started_at < {T - 45 * DAY}')
    roll(tmp_path, T + 10 * DAY)
    assert gaps(tmp_path) == {}
    assert daily(tmp_path, D - 32, T + 10 * DAY)['calls'] is None


@pytest.mark.parametrize('rolls', [1, 2])
def test_a_store_over_its_size_loses_its_oldest_days_only(tmp_path, monkeypatch, rolls):
    put(tmp_path, *[(f'e{i}', T - (i % 20) * DAY, SMALL, f's{i}') for i in range(4000)])
    roll(tmp_path)
    full = store(tmp_path).stat().st_size
    monkeypatch.setattr(history, 'MAX_BYTES', full // 2)
    for _ in range(rolls):
        roll(tmp_path)
        days = [d for d, in sql(store(tmp_path), 'SELECT day FROM day ORDER BY day')]
        assert store(tmp_path).stat().st_size <= full // 2
        assert days == list(range(days[0], D + 1)) and 1 < len(days) < 20 and gaps(tmp_path) == {}
    prune(tmp_path)
    roll(tmp_path)
    assert gaps(tmp_path) == {}
    assert daily(tmp_path, days[0] - 1)['calls'] is None


def test_above_its_size_the_store_gives_up_old_digests_before_any_day_and_such_a_day_is_marked(tmp_path, monkeypatch):
    now = T + 60 * DAY
    put(tmp_path, *[(f'd{d}-{i}', T + d * DAY + i, SMALL, 's') for d in range(60) for i in range(600)])
    roll(tmp_path, now)
    prune(tmp_path)
    roll(tmp_path, now)
    full, before = store(tmp_path).stat().st_size, usage_rows(tmp_path)
    assert sql(store(tmp_path), 'SELECT sum(length(seen)), sum(length(gone)) FROM day') == [(60 * 600 * history.DIGEST, 0)]
    monkeypatch.setattr(history, 'MAX_BYTES', full - 8 * 4096)
    roll(tmp_path, now)
    closed = [d for d, in sql(store(tmp_path), 'SELECT day FROM day WHERE seen IS NULL ORDER BY day')]
    assert closed == list(range(D, D + len(closed))) and 0 < len(closed) < 24  # the oldest, and no more than it takes
    assert store(tmp_path).stat().st_size <= full - 8 * 4096 and usage_rows(tmp_path) == before and gaps(tmp_path) == {}
    put(tmp_path, *[(f'late{d}', T + d * DAY, SMALL, 's') for d in (0, 50)])
    roll(tmp_path, now)
    assert gaps(tmp_path) == {('late', D, D): 0}
    assert [sum(r['calls'] for r in usage_rows(tmp_path, D + d)) for d in (0, 50)] == [600, 601]
    prune(tmp_path)
    roll(tmp_path, now)
    monkeypatch.setattr(history, 'MAX_BYTES', full // 3)  # then whole days, never the digests of the last 35
    roll(tmp_path, now)
    (first, unclosed), = sql(store(tmp_path), 'SELECT min(day), min(seen IS NOT NULL) FROM day')
    assert first > D + 60 - history.CLOSE_DAYS and unclosed == 1


def test_a_day_with_too_many_groups_keeps_its_sums_but_no_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(history, 'MAX_GROUPS', 50)
    put(tmp_path, *[(f'e{i}', T - DAY, SMALL, f's{i}') for i in range(80)])
    roll(tmp_path)
    row, = usage_rows(tmp_path)
    assert row['session'] is None and row['calls'] == 80 and row['input_tokens'] == 80 * 20_000


# ---- privacy -----------------------------------------------------------------------------------------------------------

def test_no_id_path_or_text_reaches_the_store(tmp_path):
    put(tmp_path, ('EVENT-secret', T - DAY, SMALL, 'SESSION-secret'))
    with closing(sqlite3.connect(tmp_path / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at, title)')
        db.execute("INSERT INTO sessions VALUES ('SESSION-secret', 'm', '/PATH-secret/x', '/PATH-secret/PROJECT-secret', 'PARENT-secret', ?, "
                   "'TITLE-secret')", (T - DAY,))
    (tmp_path / 'config.yaml').write_text('model: m\napi_key: KEY-secret\ncompression:\n  threshold: 0.5\n', encoding='utf-8')
    roll(tmp_path)
    assert b'secret' not in store(tmp_path).read_bytes()
    assert sql(store(tmp_path), 'SELECT project IS NOT NULL, parent IS NOT NULL FROM session') == [(1, 1)]
    if os.name == 'posix':
        assert store(tmp_path).stat().st_mode & 0o077 == 0


# ---- the question ------------------------------------------------------------------------------------------------------

def world(home, before=LARGE, after=SMALL, *, n=60, project=('alpha', 'alpha'), model=('m', 'm'), passed=(None, None), days=28, reported=1.0):
    """n sessions of two calls in each period, spread over its days, with an outcome each unless passed is None.
    The record starts two days before the earlier period."""
    rng, first = random.Random(3), D - 2 * days
    home.mkdir(exist_ok=True)
    led, meta, tasks = Ledger(home), [('warm', 'alpha', (first - 2) * DAY)], []
    led.ok('warm', (first - 2) * DAY, SMALL)
    for side, use in enumerate((before, after)):
        for i in range(n):
            sid, t = f'{"ba"[side]}{i}', (first + side * days) * DAY + (i + 0.3) * days * DAY / n
            meta.append((sid, project[side], t))
            for k in range(2):
                more = rng.randrange(400)
                grown = dict(use, input_tokens=use['input_tokens'] + more, prompt_tokens=use['prompt_tokens'] + more)
                led.ok(sid, t + 40 * k, grown if rng.random() < reported else None)
                led.rows[-1][1]['model'] = model[side]
            if passed[side] is not None:
                tasks.append(dict(id=sid, passed=i < passed[side] * n, session_id=sid, recorded_at=t + 100, kind='test'))
    led.write()
    with closing(sqlite3.connect(home / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        db.executemany('INSERT INTO sessions VALUES (?,NULL,NULL,?,NULL,?)', [(s, f'/w/{p}', t) for s, p, t in meta])
    with open(outcomes.store_path(home), 'a', encoding='utf-8') as f:
        f.writelines(json.dumps(t) + '\n' for t in tasks)


def ask(home, now=T, **kw):
    d = json.loads(json.dumps(history.build(home, now=now, store=home / 'none.json', **kw)))
    problems = check(SCHEMAS / 'history.json', d)
    assert not problems, problems
    assert history.render(d, daily=True)
    return d


def test_yes_from_the_store_alone_after_every_row_is_gone(tmp_path):
    world(tmp_path, passed=(1, 1))
    roll(tmp_path)
    live = ask(tmp_path)
    prune(tmp_path)
    sql(tmp_path / 'state.db', 'DELETE FROM sessions')
    roll(tmp_path)
    d = ask(tmp_path)
    assert d['answer'] == 'yes' and d['verdict'] == 'improved', d['reasons']
    assert d['cost']['rel'] < -0.3 and d['quality']['status'] == 'held'
    assert d == dict(live, store=d['store'])
    assert d['periods']['after']['outcomes'] == {'test': dict(accepted=60, rejected=0)}
    assert d['periods']['before']['tasks']['weighted_per_success'] > d['periods']['after']['tasks']['weighted_per_success']


def test_no_when_it_got_dearer_or_worse(tmp_path):
    world(tmp_path / 'a', SMALL, LARGE, passed=(1, 1))
    world(tmp_path / 'b', passed=(1, 0.4))
    a, b = ask(tmp_path / 'a'), ask(tmp_path / 'b')
    assert a['answer'] == 'no' and a['verdict'].startswith(('worse', 'rejected')), a['reasons']
    assert b['answer'] == 'no' and b['verdict'].startswith('rejected'), b['reasons']


@pytest.mark.parametrize('change, reason', [
    (dict(passed=(None, None)), 'no outcomes recorded'),
    (dict(project=('alpha', 'beta')), 'the project mix shifted'),
    (dict(model=('m', 'n')), 'the model mix shifted'),
    (dict(reported=0.5), 'usage'),
    (dict(n=3), 'too little data')])
def test_cannot_tell_and_why(tmp_path, change, reason):
    world(tmp_path, **{'passed': (1, 1), **change})
    d = ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and any(reason in r for r in d['reasons']), d['reasons']


@pytest.mark.parametrize('breach', ['pruned', 'dropped', 'short record', 'unreadable'])
def test_a_period_that_is_not_wholly_recorded_gets_no_change_figure(tmp_path, breach):
    world(tmp_path, passed=(1, 1))
    if breach == 'short record':
        prune(tmp_path, f'started_at < {(D - 40) * DAY}')
        sql(ledger(tmp_path), 'DELETE FROM observer_health')  # as if they had never been recorded
    roll(tmp_path)
    if breach == 'pruned':
        sql(store(tmp_path), "INSERT INTO gap VALUES (?, ?, 'pruned', 1)", D - 5, D - 5)
    if breach == 'dropped':
        sql(store(tmp_path), "INSERT INTO gap VALUES (?, ?, 'dropped', 1)", D - 30, D - 30)
    if breach == 'unreadable':
        spoil(store(tmp_path), 'garbage')
    d = ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and d['verdict'] is None
    assert d['cost']['rel'] is None and d['cost']['interval_rel'] is None and d['cost']['verdict'] == 'withheld'
    assert 'CANNOT TELL' in history.render(d) and '90% interval' not in history.render(d)
    if breach in ('pruned', 'dropped'):  # the period that the calls may be missing from, and no other
        side = {'pruned': 'after', 'dropped': 'before'}[breach]
        assert {k: p['may_be_missing_calls'] for k, p in d['periods'].items()} == {
            k: dict(dict(pruned=0, replaced=0, dropped=0), **({breach: 1} if k == side else {})) for k in ('before', 'after')}


def test_more_calls_than_one_comparison_reads_get_no_answer(tmp_path, monkeypatch):
    world(tmp_path, n=12, passed=(1, 1))
    monkeypatch.setattr(history, 'MAX_CALLS', 48)  # all of them: two for each of 12 sessions in each period
    assert ask(tmp_path)['cost'] is not None
    monkeypatch.setattr(history, 'MAX_CALLS', 47)
    d = ask(tmp_path)
    assert (d['answer'], d['cost'], d['periods']['after']['calls']) == ('cannot_tell', None, 24) and 'more than 47 calls' in d['reasons'][0]


@pytest.mark.parametrize('n', [1, 2, 3])
def test_late_calls_on_an_old_day_of_a_comparison_are_in_it_or_withhold_it(tmp_path, n):
    world(tmp_path, passed=(1, 1), n=56)
    roll(tmp_path)
    prune(tmp_path)
    roll(tmp_path)
    day = D - 45  # of two calls
    calls = daily(tmp_path, day)['calls']
    put(tmp_path, *[(f'late{i}', day * DAY + i, SMALL, 'b11') for i in range(n)])
    added = ask(tmp_path)
    assert added['answer'] == 'yes' and daily(tmp_path, day)['calls'] == calls + n
    close(tmp_path, day)
    d = ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and d['verdict'] is None and d['cost']['rel'] is None
    assert any(history.GAPS['late'] in r for r in d['reasons']) and daily(tmp_path, day)['calls'] == calls


# ---- calls whose model only a state.db names ---------------------------------------------------------------------------

def unnamed(home, model='m', prices=None):
    """The calls of world() name no model, its state.db does."""
    sql(ledger(home), 'UPDATE requests SET model = NULL')
    sql(home / 'state.db', 'UPDATE sessions SET model = ?', model)
    if prices:
        (home / 'tokenscope' / 'limits.json').write_text(json.dumps(dict(multipliers=prices)), encoding='utf-8')


def roll_as_before(home, monkeypatch, now=T):
    """As the versions that did not ask a state.db."""
    with monkeypatch.context() as m:
        m.setattr(history, '_session_model', lambda *a: False)
        roll(home, now)


def test_a_model_that_only_the_state_db_names_is_stored_and_outlives_both(tmp_path):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, prices={'m': 3})
    roll(tmp_path)
    assert {r['model'] for r in usage_rows(tmp_path)} == {'m'}
    first, live = dump(tmp_path), ask(tmp_path)
    roll(tmp_path)
    assert dump(tmp_path) == first
    prune(tmp_path)
    sql(tmp_path / 'state.db', 'DELETE FROM sessions')
    roll(tmp_path)
    d = ask(tmp_path)
    assert d['answer'] == 'yes' and d == dict(live, store=d['store'])
    (tmp_path / 'tokenscope' / 'limits.json').unlink()
    assert d['periods']['after']['weighted'] == pytest.approx(3 * ask(tmp_path)['periods']['after']['weighted'], abs=3)


def test_the_stored_model_is_that_of_the_profile_or_of_the_one_state_db_that_has_the_session(tmp_path):
    for profile, sessions in dict(default=[('same', 'one'), ('elsewhere', 'three')], second=[('same', 'two'), ('silent', None)]).items():
        folder = ledger(tmp_path, profile).parents[1]
        put(tmp_path, *[(f'{profile}-{sid}', T - DAY, SMALL, sid) for sid in ('same', 'elsewhere', 'silent', None)], profile=profile)
        sql(ledger(tmp_path, profile), 'UPDATE requests SET model = NULL')
        sql(folder / 'state.db', 'CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        for row in sessions:
            sql(folder / 'state.db', 'INSERT INTO sessions VALUES (?, ?, NULL, NULL, NULL)', *row)
    for profile, own in dict(default='one', second='two').items():
        roll(tmp_path, profile=profile)
        stored = dict(sql(store(tmp_path, profile), 'SELECT session, model FROM usage'))
        assert stored == {history.digest('same'): own, history.digest('elsewhere'): 'three', history.digest('silent'): '', None: None}
        rows = [r for r in sources.load_attempts(tmp_path) if r['profile'] == profile]
        meta = sources.load_sessions(tmp_path)
        assert {r['session_id']: measure.model_of(r, meta) for r in rows} == dict(same=own, elsewhere='three', silent=None) | {None: None}


def test_a_day_stored_without_its_models_is_written_again_while_the_ledger_holds_all_of_it(tmp_path, monkeypatch):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, prices={'m': 3})
    roll_as_before(tmp_path, monkeypatch)
    assert {r['model'] for r in usage_rows(tmp_path)} == {None}
    before = ask(tmp_path)  # the report rolls the rows in memory, so it is right before the file is
    roll(tmp_path)
    assert {r['model'] for r in usage_rows(tmp_path)} == {'m'} and gaps(tmp_path) == {}
    d = ask(tmp_path)
    assert d['answer'] == 'yes' and d == dict(before, store=d['store'])


@pytest.mark.parametrize('listed', [True, False], ids=['session still listed', 'session gone'])
@pytest.mark.parametrize('prices, matters', [({'m': 3}, True), (None, False), ({'m': 1}, False)])
def test_a_day_kept_without_its_models_is_compared_only_when_no_price_depends_on_it(tmp_path, monkeypatch, prices, matters, listed):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, prices=prices)
    roll_as_before(tmp_path, monkeypatch, T)
    prune(tmp_path, f'started_at < {(D - 28) * DAY}')
    if not listed:
        sql(tmp_path / 'state.db', f'DELETE FROM sessions WHERE started_at < {(D - 28) * DAY}')
    roll(tmp_path)
    old = [r for r in usage_rows(tmp_path) if r['day'] < D - 28]
    assert {r['model'] for r in old} == {None} and {r['model'] for r in usage_rows(tmp_path) if r['day'] >= D - 28} == {'m'}
    d = ask(tmp_path)
    said = [r for r in d['reasons'] if 'stored without their model' in r]
    before, after = d['periods']['before'], d['periods']['after']
    assert after['weighted_bounds'][1] - after['weighted_bounds'][0] <= 1
    if matters:
        assert d['answer'] == 'cannot_tell' and said and d['verdict'] is None and d['cost']['rel'] is None
        assert before['weighted_bounds'][1] == pytest.approx(3 * before['weighted_bounds'][0], abs=3)
    else:
        assert not said and before['weighted_bounds'][1] - before['weighted_bounds'][0] <= 1
        if listed:
            assert d['answer'] == 'yes', d['reasons']


def test_a_price_for_another_model_does_not_matter_while_the_session_is_listed(tmp_path, monkeypatch):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, prices={'other': 3})
    roll_as_before(tmp_path, monkeypatch)
    prune(tmp_path)
    roll(tmp_path)
    assert ask(tmp_path)['answer'] == 'yes'


def test_calls_that_nothing_names_a_model_for_stay_unknown_and_are_compared_as_everywhere(tmp_path):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, None, {'m': 3})
    roll(tmp_path)
    assert {r['model'] for r in usage_rows(tmp_path)} == {''}
    prune(tmp_path)
    roll(tmp_path)
    d = ask(tmp_path)
    assert d['answer'] == 'yes' and d['periods']['after']['comparison']['model_mix'] == {'unknown': 100.0}


def test_a_model_that_is_named_only_after_the_rows_are_gone_leaves_the_day_in_doubt(tmp_path):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, None, {'m': 3})
    roll(tmp_path)
    prune(tmp_path)
    roll(tmp_path)
    unnamed(tmp_path, 'm')
    d = ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and any('stored without their model' in r for r in d['reasons'])


def test_an_agent_that_names_no_model_is_not_in_doubt_because_hermes_is_there_too(tmp_path, monkeypatch):
    path = sdk.ledger_path(tmp_path, 'mine')
    put(path.parents[1], ('w', T - 3 * DAY, SMALL, 's'), ('x', T - DAY, usage(1000, 0, 0, 10), 's'))
    sql(path, 'UPDATE requests SET model = NULL')
    (tmp_path / 'tokenscope').mkdir(exist_ok=True)
    sql(tmp_path / 'state.db', 'CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
    (tmp_path / 'tokenscope' / 'limits.json').write_text('{"multipliers": {"m": 3}}', encoding='utf-8')
    with monkeypatch.context() as m:
        m.setattr(history, '_session_model', lambda *a: False)
        history.roll(path, now=T)
    sql(path, 'DELETE FROM requests')
    x = daily(tmp_path, D - 1)
    assert x['calls'] == 1 and x['weighted'] == x['weighted_bounds'][0] == x['weighted_bounds'][1] == 1050


def test_a_state_db_that_cannot_be_read_costs_no_stored_model(tmp_path):
    world(tmp_path)
    unnamed(tmp_path)
    roll(tmp_path)
    first, state = usage_rows(tmp_path), (tmp_path / 'state.db').read_bytes()
    (tmp_path / 'state.db').write_bytes(b'not a database' * 100)
    roll(tmp_path)
    assert usage_rows(tmp_path) == first
    (tmp_path / 'state.db').write_bytes(state)
    roll(tmp_path)
    assert usage_rows(tmp_path) == first


def test_a_home_without_a_state_db_is_rolled_and_compared_as_before(tmp_path, monkeypatch):
    world(tmp_path, passed=(1, 1))
    unnamed(tmp_path, prices={'m': 3})
    (tmp_path / 'state.db').unlink()
    roll_as_before(tmp_path, monkeypatch)
    first, answer = dump(tmp_path), ask(tmp_path)
    roll(tmp_path)
    assert dump(tmp_path) == first and {r['model'] for r in usage_rows(tmp_path)} == {None}
    assert ask(tmp_path) == answer and not any('without their model' in r for r in answer['reasons'])


def test_nothing_recorded_is_cannot_tell(tmp_path):
    d = ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and d['profiles'] == []
    assert all(x['calls'] is None for x in d['daily'])


@pytest.mark.parametrize('seed', range(6))
def test_the_store_and_the_rows_give_the_same_verdict(tmp_path, seed):
    """experiment.py over the ledger's own rows against experiment.py over the days: the aggregates must not change an answer."""
    rng = random.Random(seed)
    world(tmp_path, before=rng.choice((SMALL, LARGE)), after=rng.choice((SMALL, LARGE)), n=rng.choice((25, 60)), reported=rng.choice((1.0, 0.97)),
          passed=(1, rng.choice((1, 0.5))))
    d = ask(tmp_path)
    windows = (D - 56) * DAY, (D - 28) * DAY, D * DAY
    rows, meta = sources.load_attempts(tmp_path), sources.load_sessions(tmp_path)
    before, after, _ = ex._compare_profiles(rows, meta, {}, ['default'], windows, {}, {})
    cost = ex.compare(before, after)
    assert d['cost']['verdict'] == cost['verdict']
    assert d['cost']['diff'] == pytest.approx(cost['diff'], rel=1e-6) and d['cost']['interval_rel'] == pytest.approx(cost['interval_rel'], abs=0.02)
    tasks, _ = ex.load_outcomes(tmp_path)
    q = ex.quality(tasks, rows, meta, {}, ['default'], windows)
    assert d['quality']['status'] == q['status'] and (d['quality']['cost_per_accepted'] or {}).get('result') == (q['cost_per_accepted'] or {}).get('result')

@pytest.mark.parametrize('seed', [5, 8, 12, 21, 33, 40])
def test_the_store_claims_nothing_the_rows_do_not_in_a_messy_home(tmp_path, seed):
    """Two profiles, delegation, failed calls, sessions over several days, calls that name no session, lost or without usage."""
    rng, first = random.Random(seed), D - 56
    chance = {k: rng.choice((0, v)) for k, v in dict(fail=.2, noid=.02, silent=.02, long=.1, child=.3, lost=.03, untied=.1).items()}
    does = lambda k: rng.random() < chance[k]  # noqa: E731
    size, passing = (1, rng.choice((1, .7, .5, 1.5))), (1, rng.choice((1, .9, .5)))
    leds, sessions, tasks = {p: Ledger(tmp_path, p) for p in ('default', 'coder')}, defaultdict(list), []
    leds['coder'].n = 10**6
    for p, led in leds.items():
        led.ok(f'warm-{p}', (first - 3) * DAY, SMALL)

    def work(p, sid, at, parent, k):
        t, n = at, rng.randrange(1, 6)
        for _ in range(n):
            named = None if does('noid') else sid
            if does('fail'):
                leds[p].fail(named, t)
            if not does('lost'):
                use = usage(int(size[k] * (20_000 + rng.randrange(400))), int(size[k] * 15_000), int(size[k] * 1_000), 200)
                leds[p].ok(named, t, None if does('silent') else use)
            t += DAY if does('long') else 40
        sessions[p].append((sid, '/w/alpha', parent, at, t, n))
        return t
    for k in (0, 1):
        for i in range(40):
            sid, at = f'{"ba"[k]}{i}', (first + 28 * k + (i + .3) * 28 / 40) * DAY
            end = work(rng.choice(('default', 'coder')), sid, at, None, k)
            if does('child'):
                end = max(end, work(rng.choice(('default', 'coder')), sid + 'c', at + 5, sid, k))
            tie = dict(start=at, end=end) if does('untied') else dict(session_id=sid)
            tasks.append(dict(id=sid, passed=rng.random() < passing[k], recorded_at=end + 100, **tie))
    for p, led in leds.items():
        led.write()
        with closing(sqlite3.connect(ledger(tmp_path, p).parents[1] / 'state.db')) as db, db:
            db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at, ended_at, api_call_count)')
            db.executemany('INSERT INTO sessions VALUES (?,NULL,NULL,?,?,?,?,?)', sessions[p])
    outcomes.store_path(tmp_path).write_text(''.join(json.dumps(t) + '\n' for t in tasks), encoding='utf-8')
    d = ask(tmp_path)
    windows, both = ((D - 56) * DAY, (D - 28) * DAY, D * DAY), ['coder', 'default']
    rows, meta = sources.load_attempts(tmp_path), sources.load_sessions(tmp_path)
    lost, silent = (outcomes.may_have_run(f(rows, meta, now=T, named=both), rows, meta) for f in (outcomes.lost_calls, outcomes.without_rows))
    before, after, _ = ex._compare_profiles(rows, meta, {}, both, windows, {}, lost)
    q = ex.quality(ex.load_outcomes(tmp_path)[0], rows, meta, {}, both, windows, None, {**silent, **lost})
    says = lambda verdict, q: (verdict, q['status'], (q['cost_per_accepted'] or {}).get('result'))  # noqa: E731
    assert says(d['cost']['verdict'], d['quality']) == says(ex.compare(before, after)['verdict'], q)


def test_today_and_the_day_before_the_first_are_in_no_period(tmp_path):
    """Two periods of 7 days: D - 14 to D - 8, and D - 7 to D - 1. What was used or accepted outside them is no part of the answer."""
    calls = {'default': (-14, -8, -7, -1), 'left': (-15, -8), 'came': (-7, 0), 'today': (-15, 0)}
    for name, days in calls.items():
        put(tmp_path, *[(f'{name}{d}', (D + d) * DAY + (DAY - 1 if d in (-15, -8, -1) else 0), SMALL, f'{name}{d}') for d in days], profile=name)
        for d in days:
            sql(ledger(tmp_path, name), 'UPDATE requests SET model = ? WHERE session_id = ?', f'm{d}', f'{name}{d}')
    with open(outcomes.store_path(tmp_path), 'w', encoding='utf-8') as f:
        for i, t in enumerate(((D - 14) * DAY - 1, (D - 14) * DAY, (D - 7) * DAY - 1, (D - 7) * DAY, D * DAY - 1, D * DAY)):
            f.write(json.dumps(dict(id=f't{i}', passed=i % 2 == 0, session_id='x', recorded_at=t, kind='test')) + '\n')
    d = ask(tmp_path, days=7)
    before, after = d['periods']['before'], d['periods']['after']
    assert (before['calls'], after['calls']) == (3, 3) and [(i - 14, x['calls']) for i, x in enumerate(d['daily']) if x['calls']] == [(-14, 1), (-8, 2), (-7, 2), (-1, 1)]
    assert [d['daily'][i]['partly_recorded'] for i in (0, 7)] == [{'came': ['not recorded']}, {}]  # a record from midnight on has the whole day
    assert (before['profiles'], after['profiles'], d['profiles']) == (['default', 'left'], ['default', 'came'], ['came', 'default', 'left'])
    assert before['outcomes'] == after['outcomes'] == {'test': dict(accepted=1, rejected=1)}
    seen = {(c['profile'], c['what'], c['name'], c['day'], c['before'], c['after'], c['period']) for c in d['changes']}
    day = lambda n: history.day_text(D + n)  # noqa: E731
    assert seen == {('default', 'model', 'm-14', day(-14), 'in use', None, 'earlier'), ('default', 'model', 'm-8', day(-8), 'in use', None, 'between'),
                    ('default', 'model', 'm-7', day(-7), None, 'in use', 'between'), ('default', 'model', 'm-1', day(-1), None, 'in use', 'later'),
                    ('left', 'profile', 'left', day(-8), 'in use', None, 'between'), ('came', 'profile', 'came', day(-7), None, 'in use', 'between')}
    for name, where in (('left', 'the later period'), ('came', 'the earlier period'), ('today', 'either period')):
        one = ask(tmp_path, days=7, only=[name])
        assert one['answer'] == 'cannot_tell' and one['reasons'][0] == f'no calls are recorded in {where}' and one['cost'] is None


def test_settings_and_models_that_changed_are_listed(tmp_path):
    world(tmp_path, model=('old', 'new'))
    config = tmp_path / 'config.yaml'
    config.write_text('compression:\n  threshold: 0.5\n', encoding='utf-8')
    roll(tmp_path, T - 40 * DAY)
    config.write_bytes(b'\xff\xfe\x00bad')  # unreadable is not a change
    roll(tmp_path, T - 20 * DAY)
    config.write_text('compression:\n  threshold: 0.8\n', encoding='utf-8')
    roll(tmp_path, T - 10 * DAY)
    d = ask(tmp_path)
    settings = [c for c in d['changes'] if c['what'] == 'setting']
    assert [(c['name'], c['day'], c['before'], c['after']) for c in settings] == [('compression.threshold', history.day_text(D - 10), '0.5', '0.8')]
    assert {(c['name'], c['before'], c['after']) for c in d['changes'] if c['what'] == 'model'} == {('old', 'in use', None), ('new', None, 'in use')}


def test_what_followed_a_compression_is_kept(tmp_path):
    t = T - DAY
    put(tmp_path, ('a', t, usage(90_000, 80_000, 5_000), 's'), ('b', t + 10, usage(5_000), 's'), ('c', t + 20, usage(20_000, 0, 20_000), 's'))
    sql(ledger(tmp_path), "UPDATE requests SET kind = 'auxiliary', aux_task = 'compression' WHERE rowid = 2")
    roll(tmp_path)
    row = 'SELECT compressions, rebuilt, kept, silent FROM day'
    kept = sql(store(tmp_path), row)
    assert kept[0][0] == 1 and sum(kept[0][1:]) == 1
    prune(tmp_path, f'started_at > {t + 15}')
    roll(tmp_path)
    assert sql(store(tmp_path), row) == kept


# ---- who runs it -------------------------------------------------------------------------------------------------------

def run(capsys, *args, code=0):
    capsys.readouterr()
    assert main([str(a) for a in args]) == code
    return capsys.readouterr().out


def test_the_report_writes_nothing_and_update_says_what_it_did(tmp_path, capsys):
    put(tmp_path, ('a', time.time() - 2 * DAY, SMALL, 's'))
    text = run(capsys, 'history', '--home', tmp_path, '--store', tmp_path / 'x.json')
    assert 'CANNOT TELL' in text and 'history update' in text and not store(tmp_path).exists()
    assert run(capsys, 'history', 'update', '--home', tmp_path) == 'default: updated\n' and store(tmp_path).exists()
    before = store(tmp_path).read_bytes()
    d = json.loads(run(capsys, 'history', '--home', tmp_path, '--store', tmp_path / 'x.json', '--json', '--days', 7))
    assert not check(SCHEMAS / 'history.json', d) and d['days'] == 7
    assert store(tmp_path).read_bytes() == before


def test_an_ingest_rolls_up_before_it_prunes_and_a_dry_run_does_not(tmp_path, capsys, monkeypatch):
    seen = []
    monkeypatch.setattr('tokenscope.cli._ingest', lambda args: seen.append(store(tmp_path).exists()) or 0)
    put(tmp_path, ('a', time.time(), SMALL, 's'))
    run(capsys, 'ingest', 'claude-code', '--claude-dir', tmp_path, '--home', tmp_path, '--dry-run')
    run(capsys, 'ingest', 'claude-code', '--claude-dir', tmp_path, '--home', tmp_path)
    assert seen == [False, True]


def test_the_observer_rolls_up_before_its_first_expiry_and_a_failure_costs_only_the_history(tmp_path, monkeypatch, caplog):
    from tokenscope.observer import Observer
    now = time.time()

    def session(name):
        put(tmp_path, *[(f'{name}{i}', now - 2 * DAY, SMALL, 's') for i in range(10)])
        sql(ledger(tmp_path), 'UPDATE request_receipts SET retain_until = 1')
        observer = Observer(ledger(tmp_path))
        observer.callback('post_api_request')(api_request_id=name, session_id='s', started_at=now, ended_at=now, usage=SMALL)
        until = time.monotonic() + 20
        while time.monotonic() < until and sql(ledger(tmp_path), 'SELECT count(*) FROM requests WHERE started_at < ?', now - DAY)[0][0]:
            time.sleep(0.05)
        assert observer.close(timeout=20)
        assert sql(ledger(tmp_path), 'SELECT count(*) FROM requests WHERE started_at < ?', now - DAY) == [(0,)]
    session('one')
    assert sum(r['calls'] for r in usage_rows(tmp_path, history.day_of(now - 2 * DAY))) == 10 and gaps(tmp_path) == {}
    monkeypatch.setattr(history, 'roll', lambda *a, **k: 1 / 0)
    session('two')
    assert 'history not updated: ZeroDivisionError' in caplog.text


def test_the_off_switch_stops_every_automatic_writer_and_a_manual_update_still_writes(tmp_path, capsys, monkeypatch):
    from tokenscope.observer import Observer
    monkeypatch.setattr('tokenscope.cli._ingest', lambda args: 0)
    now, ingest = time.time(), ('ingest', 'claude-code', '--claude-dir', tmp_path, '--home', tmp_path)

    def automatic():
        run(capsys, *ingest)
        observer = Observer(ledger(tmp_path))
        observer.callback('post_api_request')(api_request_id='o', session_id='s', started_at=now, ended_at=now, usage=SMALL)
        assert observer.close(timeout=20)
        with history.kept(tmp_path):  # what the OTLP receiver runs
            time.sleep(0.3)
    put(tmp_path, ('a', now, SMALL, 's'))
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    automatic()
    assert not store(tmp_path).exists()
    run(capsys, 'history', '--home', tmp_path)  # still answers, from the ledger alone
    assert not store(tmp_path).exists()
    run(capsys, 'history', 'update', '--home', tmp_path)
    assert store(tmp_path).exists()
    store(tmp_path).unlink()
    monkeypatch.delenv('TOKENSCOPE_HISTORY')
    automatic()
    assert store(tmp_path).exists()


def test_stopping_an_experiment_keeps_its_result_beside_it_once(tmp_path, capsys):
    home, now = tmp_path / 'h', time.time()
    put(home, *[(f'b{i}', now - 3 * DAY + i * 60, LARGE, f'b{i}') for i in range(30)], *[(f'a{i}', now - DAY + i * 60, SMALL, f'a{i}') for i in range(30)])
    exps, base = tmp_path / 'x.json', ['experiment', '--store', tmp_path / 'x.json', '--home', home]
    start = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now - 1.5 * DAY))
    run(capsys, *base, 'start', 'e1', '--lever', 'threshold_tokens=1', '--from', start)
    run(capsys, *base, 'stop', 'e1')
    first = exps.read_bytes()
    kept = json.loads(first)['experiments'][0]['result']
    assert kept['verdict'] == json.loads(run(capsys, *base, 'report', 'e1', '--json'))['verdict'] and kept['rel'] < -0.3
    prune(home)
    run(capsys, *base, 'stop', 'e1')
    assert exps.read_bytes() == first
    shown = history.build(home, store=exps)['experiments']
    assert [e['name'] for e in shown] == ['e1'] and shown[0]['verdict'] == kept['verdict']
    assert history.build(tmp_path / 'other', store=exps)['experiments'] == []  # another home's
    exps.write_text('{', encoding='utf-8')
    d = history.build(home, store=exps)
    assert d['experiments'] == [] and any('experiments cannot be read' in n for n in d['notes'])


def test_a_period_brings_the_other_calls_of_its_sessions_and_delegation_trees():
    """Without them a session of the period would seem to have lost calls. A session that is left out is not known either."""
    def group(profile, session, day, kind='main', **k):
        return dict(dict.fromkeys(core.TOKEN_FIELDS, 1), profile=profile, session=session, day=day, kind=kind, calls=1, known=0, model='m',
                    outcome='success', transcript=0, **k)
    ours = [group('p', 'child', 12), group('p', 'late', 20), group('p', 'far', 3), group('p', None, 3), group('p', None, 4, 'auxiliary'),
            group('p', 'child', history.UNDATED), group('p', 'child', 9, maybe='dear')]
    theirs = [group('q', 'top', 5, maybe='dear'), group('q', 'own', 15, maybe='dear')]
    records = [SimpleNamespace(name=n, usage=u, start=None, sessions={'child': dict(seen=12 * DAY + 7)}) for n, u in (('p', ours), ('q', theirs))]
    meta = {'child': dict(parent='top'), ('p', 'far'): {}, 'late': {}, 'top': {}, 'own': {}}
    rows, known, doubtful = history._rows(records, meta, None, 10, 20, {'p'}, {'dear': 2})
    assert [(r['session_id'], r['started_at'] / DAY) for r in rows] == [
        (None, 3.5), ('top', 5.5), ('child', 9.5), ('child', pytest.approx(12 + 7 / DAY)), ('own', 15.5)]
    assert known.keys() == {'child', 'top', 'own'}
    assert [g['session'] for g in doubtful] == ['child', 'top']  # not the work of q that no session of p has a part in


def test_a_model_that_came_later_is_told_from_one_that_came_with_the_period(tmp_path):
    days = dict(stayed=(-14, -8, -7, -1), before=(-14, -10), until=(-13, -8), with_it=(-7, -2), later=(-4, -1))
    for model, when in days.items():
        put(tmp_path, *[(f'{model}{d}', (D + d) * DAY + 5, SMALL, f'{model}{d}') for d in when])
        sql(ledger(tmp_path), "UPDATE requests SET model = ? WHERE session_id LIKE ? || '-%'", model, model)
    found = {c['name']: (c['day'], c['period']) for c in ask(tmp_path, days=7)['changes'] if c['what'] == 'model'}
    assert found == dict(before=(history.day_text(D - 10), 'earlier'), until=(history.day_text(D - 8), 'between'),
                         with_it=(history.day_text(D - 7), 'between'), later=(history.day_text(D - 4), 'later'))
