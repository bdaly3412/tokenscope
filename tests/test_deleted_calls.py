"""#233: calls that TokenScope deleted, because they expired or the ledger was full, create no verdict.

One SDK agent, one call per session, an uncached prompt token costs one unit. The clock is moved, rows go through the writer
and are deleted by it.
"""
import json
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_reingest import DAY, START, clock, files, ingest  # noqa: F401 - clock is a fixture

from tokenscope import capture, evalharness, history, sdk
from tokenscope.cli import main

NAME, CHANGE = 'agent:bot', START - 20 * DAY


def record(clock, home, calls, name='bot'):  # noqa: F811
    """calls: [(time, prompt tokens)], each recorded when it was made, so it is deleted as long after that as rows are kept."""
    for at, size in sorted(calls):
        clock[0] = at
        sdk.record(dict(agent=name, event_id=f'{name}{at}', session_id=f's{at}', model='m', outcome='success', started_at=at, ended_at=at + 1,
                        input_tokens=size, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0), home)
    clock[0] = START


def days(first, last, size, n=3):
    """n calls on each of the days first..last after the change; the day of the change itself is after it."""
    return [(CHANGE + d * DAY + 3600 * (i + 1), size) for d in range(first, last) for i in range(n)]


def report(capsys, tmp_path, home, *extra, name=NAME):
    store = tmp_path / 'x.json'
    store.write_text(json.dumps({'experiments': [dict(name='e', lever='x', expected=None, profiles=[name], note='', started_at=CHANGE,
                                                      created_at=CHANGE, stopped_at=None, decision=dict(at=START, set_at=CHANGE, moved=[]),
                                                      config_at_start={name: {}})]}), encoding='utf-8')
    args = ['experiment', '--store', str(store), '--home', str(home), 'report', 'e', *extra]
    assert main([*args, '--json']) == 0
    r = json.loads(capsys.readouterr().out)
    assert main(args) == 0
    return r, capsys.readouterr().out


def keep(monkeypatch, n):
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(int(n * DAY)))


CHEAP_THEN_DEAR = [*days(-20, -5, 1000), *days(-5, 0, 1600), *days(0, 20, 1100)]  # all in all the later period costs slightly less


def test_the_calls_that_are_left_do_not_make_an_improvement(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'all', CHEAP_THEN_DEAR)
    r, _ = report(capsys, tmp_path, tmp_path / 'all')
    assert r['vs_same_length']['verdict'] == 'no detectable change' and r['before']['no_longer_stored_before'] is None
    keep(monkeypatch, 24)
    record(clock, tmp_path / 'h', CHEAP_THEN_DEAR)
    r, text = report(capsys, tmp_path, tmp_path / 'h')
    v = r['vs_same_length']
    assert v['rel'] < -0.2 and v['interval_rel'][1] < -0.1  # what is left would show a saving
    assert v['verdict'] == 'inconclusive (calls no longer stored)' == r['verdict'] and 'calls from before 20' in v['note']
    assert 'no longer all stored' in text and 'tokenscope history' in r['next'][-1]
    assert START - 25 * DAY < r['before']['no_longer_stored_before'] <= START - 23 * DAY and r['after']['no_longer_stored_before'] is None


def test_a_period_that_the_daily_history_saw_whole_keeps_its_verdict(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    """Rows of the days before the period expired. That no call was made in its first days, only the history knows."""
    keep(monkeypatch, 30)
    for sub, stored in (('history', True), ('none', False)):
        monkeypatch.setenv('TOKENSCOPE_HISTORY', '1' if stored else '0')
        for at, size in sorted([*days(-40, -30, 9000), *days(-9, 0, 1000), *days(0, 20, 500)]):
            clock[0] = at
            if stored:
                history.update(tmp_path / sub)
            record(clock, tmp_path / sub, [(at, size)])
        r, _ = report(capsys, tmp_path, tmp_path / sub)
        assert r['vs_same_length']['verdict'].startswith('improved' if stored else 'inconclusive (calls no longer stored)')


def test_a_record_that_began_late_or_lost_only_older_calls_keeps_its_verdict(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'late', [*days(-10, 0, 1000), *days(0, 20, 500)])  # recorded from day -10 on: nothing was deleted
    assert report(capsys, tmp_path, tmp_path / 'late')[0]['vs_same_length']['verdict'].startswith('improved')
    keep(monkeypatch, 41)
    record(clock, tmp_path / 'old', [*days(-60, 0, 1000), *days(0, 20, 500)])  # what expired is from before the period
    assert report(capsys, tmp_path, tmp_path / 'old')[0]['vs_same_length']['verdict'].startswith('improved')
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path / 'old', 'bot'))) as db:
        assert db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone()[0] > 0


def test_a_longer_retention_set_later_does_not_bring_calls_back(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 24)
    home = tmp_path / 'h'
    for at, size in sorted(CHEAP_THEN_DEAR):
        clock[0] = at
        history.update(home)
        if at >= CHANGE:
            keep(monkeypatch, 365)
        record(clock, home, [(at, size)])
    assert report(capsys, tmp_path, home)[0]['vs_same_length']['verdict'] == 'inconclusive (calls no longer stored)'


def test_a_control_with_deleted_calls_clears_nothing(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    home = tmp_path / 'h'
    record(clock, home, [*days(-20, 0, 1000), *days(0, 20, 500)])
    record(clock, home, [*days(-20, 0, 1000), *days(0, 20, 1000)], 'other')
    full, _ = report(capsys, tmp_path, home, '--control', 'agent:other')
    assert 'control' not in full['vs_same_length']['verdict'] and full['vs_same_length']['verdict'].startswith('improved')
    keep(monkeypatch, 24)
    with closing(sqlite3.connect(sdk.ledger_path(home, 'other'))) as db, db:
        db.execute('UPDATE request_receipts SET retain_until = (SELECT started_at FROM requests r WHERE r.event_id = request_receipts.event_id) + ?',
                   (24 * DAY,))
    for i in range(3):  # each write deletes a batch
        record(clock, home, [(START - i - 1, 1000)], 'other')
    cut, _ = report(capsys, tmp_path, home, '--control', 'agent:other')
    assert 'control not checked' in cut['vs_same_length']['verdict'] and 'no longer stored' in cut['vs_same_length']['note']


def test_a_full_ledger_counts_as_deleted(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    root = files('codex', tmp_path / 'files', {f's{d}-{i}': [START - d * DAY - 60 * i] for d in range(1, 40) for i in range(40)})
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(700_000))
    out = ingest(capsys, 'codex', root, tmp_path / 'h')
    assert out['ledger_full'] and out['skipped']['ledger_full']
    r, _ = report(capsys, tmp_path, tmp_path / 'h', name='agent:codex')
    assert r['verdict'].startswith('inconclusive (calls no longer stored)') or 'no longer all stored' in r['vs_same_length']['note']


def test_an_eval_attempt_whose_calls_expired_has_no_known_cost(tmp_path, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 5)
    record(clock, tmp_path, [(START - 8 * DAY, 100), (START - 8 * DAY + 5, 100), (START - DAY, 100)])
    attempts = [dict(task='t', attempt=i, passed=True, started_at=at - 1, ended_at=at + 9) for i, at in enumerate((START - 8 * DAY, START - DAY))]
    evalharness.attach_costs(tmp_path, attempts, {'t': True}, START - 9 * DAY, [NAME])
    old, new = (a['cost'] for a in attempts)
    assert (old['status'], old['weighted_bounds'][1]) == ('unknown', None) and 'no longer' in old['reason']
    assert (new['status'], new['weighted']) == ('known', 100)


def test_nothing_is_said_of_a_home_that_deleted_nothing(tmp_path, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path, days(-3, 3, 10))
    assert capture.deleted(tmp_path, [NAME, 'default', 'agent:none'], 0, now=time.time()) == {}


D, KEPT = 20_000, 20_010.5 * DAY  # a day, and the time in a later one from which calls are still kept


@pytest.mark.parametrize('seen, files, stored, want', [
    (dict(days={D: (3, 2), D + 1: (3, 3)}), {}, True, [(D, D + 1)]), (dict(days={D + 10: (3, 2)}), {}, True, [(D + 10, D + 10.5)]),
    (dict(days={history.UNDATED: (3, 2)}), {}, True, None), (dict(gaps=[('pruned', D, D + 2), ('model', D + 4, D + 5)]), {}, True, [(D, D + 3)]),
    (dict(gaps=[('replaced', D + 3, D + 10), ('pruned', D, D)]), {}, True, [(D, D + 1), (D + 3, D + 10.5)]),
    (dict(days={D - 6: (3, 2)}), {}, True, None),  # that day ends where the question begins
    (dict(lost='why'), {}, True, [(0, D + 10.5)]),  # a history that cannot be read shows nothing whole
    ({}, {'from': (D + 4) * DAY}, True, [(0, D + 4)]), ({}, {'from': (D + 4) * DAY, 'filled': 1}, True, None),
    ({}, {'from': (D + 4) * DAY, 'filled': 1}, False, [(0, D + 4)])])
def test_which_times_have_lost_calls(tmp_path, clock, monkeypatch, seen, files, stored, want):  # noqa: F811
    """days: {day: (calls the history saw, those still stored)}; gaps: (why, first, last day); stored: whether there is a history."""
    record(clock, tmp_path, [(KEPT + DAY, 1)])
    monkeypatch.setattr(capture, 'Record', lambda *a: SimpleNamespace(
        days={d: dict(calls=n, live=m) for d, (n, m) in seen.get('days', {}).items()}, lost=seen.get('lost'),
        gaps=[dict(why=w, first=a, last=b) for w, a, b in seen.get('gaps', ())]))
    monkeypatch.setattr(capture, 'kept_from', lambda db, now: KEPT)
    monkeypatch.setattr(capture.sdk, 'file_meta', lambda db: files)
    monkeypatch.setattr(capture, 'path_of', lambda ledger: ledger if stored else tmp_path / 'none')  # any file that is there
    got = capture.deleted(tmp_path, [NAME], (D - 5) * DAY, now=KEPT + 2 * DAY)
    assert got == ({NAME: [(a * DAY, b * DAY) for a, b in want]} if want else {})


def test_deleted_calls_concern_a_period_that_they_touch():
    before = lambda a, b: capture.gone_before({'p': [(0, 10), (20, 30)], 'q': [(0, 99)]}, ['p', 'r'], a, b)
    assert [before(*x) for x in ((5, 8), (5, 15), (5, 25), (10, 20), (30, 40), (9, 21))] == [8, 10, 25, None, None, 21]


def test_week_and_paired_outcomes_give_no_direction_for_deleted_calls(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    """They have rules of their own for a record that starts late (#130) and for a task without calls."""
    home = tmp_path / 'h'
    calls = [(START - d * DAY - 60 * i, 1000 if d > 6 else 500) for d in range(15) for i in range(1, 4)]
    store = {side: tmp_path / f'{side}.jsonl' for side in ('old', 'new')}
    for side, own in (('new', calls[:18]), ('old', calls[21:39])):
        store[side].write_text(''.join(json.dumps(dict(id=f't{i}', passed=True, session_id=f's{at}', recorded_at=at + 5)) + '\n'
                                       for i, (at, _) in enumerate(own)), encoding='utf-8')
    for n, known in ((60, True), (9, False)):
        keep(monkeypatch, n)
        record(clock, home / str(n), calls)
        assert main(['week', '--home', str(home / str(n)), '--json']) == 0
        week = json.loads(capsys.readouterr().out)
        assert main(['outcomes', '--home', str(home / str(n)), '--results', str(store['new']), '--baseline', str(store['old']), '--json']) == 0
        paired = json.loads(capsys.readouterr().out)['baseline']
        assert (week['change_pct'], paired['direction']) == ((-50, 'lower') if known else (None, None))
