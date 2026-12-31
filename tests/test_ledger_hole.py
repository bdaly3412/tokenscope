"""Calls do not always expire in the order they began (#259): a lowered retention, or two processes with their own, deletes newer
calls and leaves older ones. The record is then whole only from the last deleted call on, and every report has to say so."""
import json
import os
import sqlite3
import time
from contextlib import closing
from unittest import mock

import pytest
from synthetic_homes import DAY, NOW, Call, Home

from tokenscope import core, health, history, sdk, sources

FIRST, NOON = 30, 12 * 3600
WEEK = ('check', '--max-week', '1e9', '--strict')


def work(root, keep, days=range(FIRST, 0, -1), study=False):
    """A Hermes home with 4 calls on each of `days` (days ago), recorded that day under a retention of `keep(day)` days."""
    h = Home(root)
    for d in days:
        h.now = NOW // DAY * DAY - d * DAY + NOON + 60
        calls = [Call(10 * d + i, f's{d}', h.now - 50 + i) for i in range(4)]
        with mock.patch.dict(os.environ, {'TOKENSCOPE_RETENTION_SECONDS': str(keep(d) * DAY), **({'TOKENSCOPE_STUDY': '1'} if study else {})}):
            h.add('hermes', calls)
            expire(h)
    h.now = NOW
    if not study:
        expire(h)
    return h


def expire(h):
    with h.world(), closing(core.connect_writer(h.ledger())) as db:
        while core.maintain(db, h.ledger(), 64 * 1024**2):
            pass


def ask(h, *command, ok=(0,)):
    return h.json(*command, '--home', h.home, '--json', ok=ok)


def noted(h):
    with h.world(), closing(sqlite3.connect(h.ledger())) as db:
        return core.deleted_until(db)


def trend(h, days):
    """{days ago: calls of the bucket, None for unknown, and whether it is said to be all}"""
    buckets = ask(h, 'trend', '--days', str(days))['buckets']
    return {days - 1 - i: (b['calls'], not b.get('unrecorded_profiles')) for i, b in enumerate(buckets)}


LOWERED = dict(keep=lambda d: 90 if d > 20 else 7)  # 90 days until 20 days ago, then back to 7
TWO = dict(keep=lambda d: 1 if d in (3, 4, 5) else 90)  # a second process, with a day of its own


@pytest.mark.parametrize('case, last', [(LOWERED, 8), (TWO, 3)], ids=['retention lowered once', 'two processes'])
def test_a_window_with_deleted_calls_is_not_whole(tmp_path, case, last):
    h = work(tmp_path, **case)
    at = NOW // DAY * DAY - last * DAY + NOON
    assert noted(h) == (pytest.approx(at, abs=60), True)
    days = trend(h, 28)
    for d, (calls, whole) in days.items():
        stored = d and (case['keep'](d) == 90 or d < last)
        assert calls == (4 if stored else 0 if d == 0 else None), d
        assert whole == (d < last), d
    assert ask(h, 'trend', '--days', '28')['change_pct'] is None
    for command in ('trend', 'models', 'sessions'):
        trust = ask(h, command, '--days', '28')['data_trust']
        day = time.strftime('%Y-%m-%d', time.gmtime(at))
        assert trust['state'] == 'partial' and trust['stored_from'] == {'default': noted(h)[0]}
        assert trust['reasons'] == [f'calls that began in this window were deleted: the record is whole only from {day} (default)']
    assert h.cli('trend', '--days', '28', '--home', h.home).startswith('DATA PARTIAL: calls that began in this window were deleted')
    assert ask(h, 'models', '--days', '28')['calls'] == 4 * sum(case['keep'](d) == 90 or d < last for d in range(1, 29))  # stays in the report


def test_check_is_unknown_unless_what_is_stored_breaks_the_limit(tmp_path):
    h = work(tmp_path, **TWO)
    [rule] = ask(h, *WEEK, ok=(4,))['rules']
    assert (rule['status'], rule['state'], rule['observed_max']) == ('unknown', 'insufficient_coverage', None)
    assert 'covers only the last 6' in rule['reason'] and rule['observed'] > 0
    [rule] = ask(h, 'check', '--max-week', '1', ok=(1,))['rules']
    assert rule['status'] == 'breach'
    assert ask(h, 'check', '--max-day', '1e9', '--strict')['rules'][0]['status'] == 'ok'  # the day has all its calls
    week = ask(h, 'week')
    assert week['covered'] is False and week['data_trust']['state'] == 'partial'


def test_a_day_that_kept_no_call_is_unknown_even_when_the_last_deleted_one_began_on_it(tmp_path):
    h = work(tmp_path, lambda d: 1 if d == 4 else 90, days=(12, 6, 4, 2))
    assert [trend(h, 14)[d] for d in (6, 5, 4, 3, 2)] == [(4, False), (None, False), (None, False), (0, True), (4, True)]


@pytest.mark.parametrize('case', ['always 7 days', 'always 90 days', 'a study', 'a study after ordinary use', 'raised'])
def test_ordinary_expiry_is_no_hole(tmp_path, case):
    h = work(tmp_path, lambda d: 90 if case == 'always 90 days' or case == 'raised' and d < 20 else 7, study=case == 'a study')
    if case == 'a study after ordinary use':
        with mock.patch.dict(os.environ, TOKENSCOPE_STUDY='1'):
            for day in range(1, 9):
                h.now = NOW + day * DAY
                h.add('hermes', [Call(900 + day, 'study', h.now - 60)])
                expire(h)
    assert ask(h, *WEEK)['rules'][0]['status'] == 'ok'
    for days in (7, 14, 28):
        reasons = ask(h, 'trend', '--days', str(days))['data_trust']['reasons']
        assert not any('deleted' in r for r in reasons) and (days > 7 or not reasons), (days, reasons)
    assert all(whole for n, whole in trend(h, 28).values() if n)


def test_a_full_ledger_that_drops_its_oldest_calls_has_no_hole(tmp_path):
    h = Home(tmp_path)
    h.add('claude-code', [Call(i, f's{i // 50}', NOW - 6 * DAY + i * 100) for i in range(5000)])
    with mock.patch.dict(os.environ, TOKENSCOPE_MAX_BYTES=str(core.MIN_LEDGER_BYTES)):
        h.cli('ingest', 'claude-code', '--home', h.home)
        h.now = NOW + 60
        h.add('claude-code', [Call(i, f's{i // 50}', NOW - 6 * DAY + i * 100) for i in range(5180)])
        h.cli('ingest', 'claude-code', '--home', h.home)
    [reason] = ask(h, 'trend', '--days', '7')['data_trust']['reasons']
    assert 'whose ledger is full' in reason and 'deleted' not in reason
    assert ask(h, *WEEK, ok=(4,))['rules'][0]['status'] == 'unknown'


def other_release(h, delete=0):
    """What a release without the note leaves: it deletes what expires next, and only counts."""
    with closing(sqlite3.connect(h.ledger())) as db, db:
        ids = db.execute('SELECT event_id FROM request_receipts ORDER BY retain_until LIMIT ?', (delete,)).fetchall()
        for table in ('requests', 'request_receipts'):
            db.executemany(f'DELETE FROM {table} WHERE event_id = ?', ids)
        db.execute("UPDATE observer_health SET count = count + ? WHERE name = 'pruned'", (delete,))
        if not delete:
            db.execute('DELETE FROM ledger_meta WHERE name = ?', (core.DELETED,))


@pytest.mark.parametrize('delete', [0, 6], ids=['no note', 'a note that is behind'])
def test_calls_that_another_release_deleted_are_judged_by_what_it_left(tmp_path, delete):
    lowered, usual = work(tmp_path / 'lowered', **LOWERED), work(tmp_path / 'usual', lambda d: 7)
    before = [ask(usual, 'trend', '--days', str(n))['data_trust'] for n in (7, 14)]
    for h in (lowered, usual):
        other_release(h, delete)
        assert noted(h)[1] is False
    [reason] = ask(lowered, 'trend', '--days', '14')['data_trust']['reasons']
    assert reason.startswith('calls that began in this window were deleted: the record is whole only from ')
    assert all(calls is None for d, (calls, _) in trend(lowered, 20).items() if d > 8)  # not 0
    after = [ask(usual, 'trend', '--days', str(n))['data_trust'] for n in (7, 14)]
    assert [x['state'] for x in after] == [x['state'] for x in before] == ['no_known_gaps', 'partial']
    assert not any('deleted' in r for x in after for r in x['reasons'])
    until = noted(lowered)[0]
    lowered.now += 3 * DAY  # this release takes over: from now on everything is noted, with what was not known before it
    expire(lowered)
    assert noted(lowered)[1] is True and noted(lowered)[0] >= until


def test_the_note_is_never_later_than_now_and_a_damaged_one_is_ignored(tmp_path):
    h = work(tmp_path, lambda d: 7, days=(3, 2))
    with h.world(), closing(core.connect_writer(h.ledger())) as db:
        db.execute('UPDATE requests SET started_at = ? WHERE session_id = ?', (NOW + 5 * DAY, 's3'))
        db.commit()
        with core.writer_transaction(db):
            core.prune(db, db.execute("SELECT event_id FROM requests WHERE session_id = 's3'").fetchall())
        assert core.deleted_until(db) == (0.0, True)  # a clock was ahead: when they began is not known, and they were in no period
        for bad in ('', '{}', '[1]', '["x", 4]', 'null'):
            core.set_meta(db, {core.DELETED: bad})
            db.commit()
            until, sure = core.deleted_until(db)
            assert not sure and 0 <= until < NOW


def test_what_reads_the_record_elsewhere_knows_the_hole(tmp_path):
    h = work(tmp_path, **TWO)
    with h.world(), closing(sqlite3.connect(h.ledger())) as db:
        assert history.kept_from(db, NOW) == sources.profile_starts(h.home)['default'] == noted(h)[0]
        assert sdk.file_meta(db) == {}
        assert health.trust(h.home, since=noted(h)[0] - 60)['stored_from'] and not health.trust(h.home, since=noted(h)[0])['stored_from']
    used = json.loads(h.cli('optimise', '--days', '7', '--home', h.home, '--json'))
    assert used['coverage']['covered_days'] < 3 and used['usage_context']['baseline']['change_ratio'] is None


def test_an_experiment_counts_on_earlier_calls_only_where_the_ledger_has_no_hole(tmp_path):
    hole, plain = work(tmp_path / 'hole', lambda d: 7 if 10 < d <= 20 else 90), work(tmp_path / 'plain', lambda d: 7)

    def keeps(h, days):
        with mock.patch('time.time', lambda: NOW), mock.patch.dict(os.environ, {'TOKENSCOPE_RETENTION_SECONDS': str(days * DAY)}):
            return history.keeps(h.home, ['default'])['default']
    keep, gone = keeps(hole, 90)
    assert keep == 90 * DAY and gone == noted(hole)[0] and NOW - 12 * DAY < gone < NOW - 10 * DAY
    assert keeps(plain, 7) == (7 * DAY, 0)  # what expired by its age is said by the seven days alone
