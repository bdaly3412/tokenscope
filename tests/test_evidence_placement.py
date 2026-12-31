"""Where a task, call or session belongs must not be read off the evidence that happens to survive (#122, final audit).

Losing early calls, session ids or a task's link moves things between sides, days and groups. That may withdraw a claim,
never make or flip one. Rows go through the real writer into SQLite, reports come from the CLI.
"""
import itertools
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_claim_integrity import World, profiles
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import results, state, text
from test_route_recommend import HOLD, rows_synth, late_aux, small_row

from tokenscope import core, experiment as ex, outcomes, sources
from tokenscope import route_recommend as rr

DAY, HOUR = 86400, 3600
NOW = time.time()


def sql(home, statement, *args, profile='default', file='tokenscope/ledger.sqlite3'):
    d = home if profile == 'default' else home / 'profiles' / profile
    with closing(sqlite3.connect(d / file)) as db, db:
        return db.execute(statement, args).rowcount


def sql_rows(home, query, profile='default'):
    d = home if profile == 'default' else home / 'profiles' / profile
    with closing(sqlite3.connect(d / 'tokenscope' / 'ledger.sqlite3')) as db:
        return db.execute(query).fetchall()


def unlink(tasks, ids):
    return [{k: v for k, v in t.items() if k != 'session_id'} if t['id'] in ids else t for t in tasks]


# --- 1. experiment: which side of the change a task is on -------------------------------------------------------------

CHANGE = NOW - 2 * DAY


def experiment(home, rejected_after, spanning, spanning_passed, started=True, shared=0):
    """40 accepted tasks before the change at 1,000 units and 40 after it at 100. `spanning` tasks ran across it;
    `shared` rejected ones name a session after it that an accepted one names too."""
    w = World(home)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t, units, passed in ((f'b{i}', CHANGE - DAY + i * 60, 1000, True), (f'a{i}', CHANGE + DAY + i * 60, 100, i >= rejected_after)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, units + i % 7)
            w.task(sid, passed, sid)
    for i in range(spanning):
        w.session('default', f'x{i}', CHANGE - HOUR + i if started else None)
        w.call('default', f'x{i}', CHANGE - HOUR + i + 1, 1000 + i % 7)
        w.call('default', f'x{i}', CHANGE + HOUR + i, 100 + i % 7)
        w.task(f'x{i}', spanning_passed, f'x{i}')
    for i in range(shared):
        w.task(f'a-dup{i}', False, f'a{39 - i}')
    w.build()
    (home / 'x.json').write_text(json.dumps({'experiments': [dict(
        name='e', lever='target_ratio', expected=None, profiles=['default'], note='', started_at=CHANGE, created_at=CHANGE,
        stopped_at=None, decision=dict(at=NOW, set_at=CHANGE, moved=[]), config_at_start={'default': {}})]}), encoding='utf-8')
    return home


def verdict(home, capsys):
    return cli(capsys, 'experiment', '--store', home / 'x.json', '--home', home, 'report', 'e', '--json')


EARLY = "session_id LIKE 'x%' AND started_at < ?"
LOSE = {'calls': f'DELETE FROM requests WHERE {EARLY}', 'ids': f'UPDATE requests SET session_id = NULL WHERE {EARLY}'}


@pytest.mark.parametrize('how', LOSE)
def test_accepted_tasks_that_lose_their_early_calls_do_not_hide_a_regression(tmp_path, capsys, how):
    home = experiment(tmp_path, 5, 80, True)
    r = verdict(home, capsys)
    assert r['verdict'] == 'rejected (quality regressed)' and r['quality']['skipped'] == {'spans a window edge': 80}
    assert r['quality']['cost_per_accepted']['result'] == 'fell'
    assert sql(home, LOSE[how], CHANGE) == 80
    r = verdict(home, capsys)
    assert not r['verdict'].startswith(('improved per recorded call (cost', 'rejected')) and r['verdict'] != 'improved'
    # the cost fell with and without the 80; a call without an id can be any task's, so then nothing is said
    assert r['quality']['status'] == 'unclear' and r['quality']['cost_per_accepted']['result'] == ('fell' if how == 'calls' else 'unclear')
    assert '80' in r['quality']['reason'] or '160' in r['quality']['reason']


# no (False, 'calls') case: a deleted call of a session without a recorded start leaves no trace
# (docs/measurement.md, limits), and CI rejects a test that is skipped everywhere
@pytest.mark.parametrize('started,how', [(s, h) for s in (True, False) for h in LOSE if s or h != 'calls'])
def test_rejected_tasks_that_lose_their_early_calls_do_not_make_a_regression(tmp_path, capsys, how, started):
    home = experiment(tmp_path, 0, 20, False, started)
    assert verdict(home, capsys)['verdict'] == 'improved'
    assert sql(home, LOSE[how], CHANGE) == 20
    r = verdict(home, capsys)
    assert r['verdict'] == (NO_IDS if how == 'ids' else 'improved per recorded call (quality unclear)') and r['quality']['status'] == 'unclear'


def test_an_experiment_without_doubtful_tasks_still_improves(tmp_path, capsys):
    r = verdict(experiment(tmp_path, 0, 0, True), capsys)
    assert r['verdict'] == 'improved' and r['quality']['unplaced'] == {'before': 0, 'after': 0}


# --- 2. route recommend: which tasks are training evidence --------------------------------------------------------------

def recommend(lost, recorded=1e6 + 900):
    """20 accepted and 6 rejected tasks on 'small', all before the cut; the rejections were recorded after it."""
    rows = rows_synth(n_main=0) + late_aux() + [small_row(999, 1e6 - DAY, 'old')] + [small_row(i, 1e6 + i) for i in range(26)]
    ts = [outcomes._task(f't{i}', True, f't{i}') for i in range(20)]
    ts += [dict(outcomes._task(f't{i}', False, None if lost else f't{i}'), recorded_at=recorded) for i in range(20, 26)]
    args = type(HOLD)(**{**vars(HOLD), 'quality_target': 0.8})
    return rr.recommend(rows, {}, {'big': 2.0, 'small': 0.5}, ts, args, 1e6 + 1000)


@pytest.mark.parametrize('lost', [False, True])
@pytest.mark.parametrize('recorded', [1e6 + 900, 1e6 + 100, None])
def test_rejected_training_tasks_that_lose_their_link_still_count(lost, recorded):
    d = recommend(lost, recorded)
    assert not d['recommended'] and d['admissible_targets'] == [] and d['reasons']


def test_an_unlinked_task_that_began_after_the_cut_is_no_training_evidence():
    rows = rows_synth(n_main=0)
    late = outcomes._task('late', False, start=1e6 + 700, end=1e6 + 800)
    early = outcomes._task('early', False, start=1e6 - 50, end=1e6 - 40)
    train, hold = rr._split_tasks([late, early], rows, {}, {}, None, 1e6 + 600)
    assert [t['id'] for t in train] == ['early'] and [t['id'] for t in hold] == ['late']


# --- 3. anomalies --outcomes: which day a task is on --------------------------------------------------------------------

NOON = NOW // DAY * DAY + DAY / 2


def days(home, today, unlinked=(), dated=False):
    """40 baseline tasks (36 accepted) over 20 days, and 20 on yesterday's spike of which `today` were accepted."""
    w = World(home)
    tasks = []
    w.session('default', 'warm', NOON - 25 * DAY)  # the day the ledger starts is no baseline day
    w.call('default', 'warm', NOON - 25 * DAY + 1, 1000)
    for k in range(21, 0, -1):
        for i in range(20 if k == 1 else 2):
            sid, t = f'd{k}-{i}', NOON - k * DAY + i * 60
            w.session('default', sid, t - 5)
            w.call('default', sid, t, (200_000 if k == 1 else 1000) + 10 * k)
            tasks.append(dict(id=sid, passed=i < today if k == 1 else not (i and k > 17), session_id=sid,
                              **(dict(recorded_at=t + 60) if dated else {})))
    w.build()
    results(home / 'r.jsonl', unlink(tasks, unlinked))
    return home


def quality(home, capsys, *args):
    d = cli(capsys, 'anomalies', '--home', home, '--outcomes', home / 'r.jsonl', '--json', *args)
    q, = [x['quality'] for x in d['days'] if 'quality' in x]
    return q


def test_accepted_tasks_that_lose_their_link_do_not_lower_a_days_pass_rate(tmp_path, capsys):
    q = quality(days(tmp_path / 'a', 16), capsys)
    assert (q['passed'], q['tasks'], q['baseline']['passed'], q['baseline']['tasks'], q['verdict']) == (16, 20, 36, 40, 'no detectable change')
    home = days(tmp_path / 'b', 16, [f'd1-{i}' for i in range(11)])
    q = quality(home, capsys)
    assert (q['passed'], q['tasks'], q['unplaced_tasks']) == (5, 9, 11)
    assert q['verdict'] == 'record incomplete' and 'difference' not in q and 'difference_ci95' not in q
    assert '11 tasks cannot be placed' in text(capsys, 'anomalies', '--home', home, '--outcomes', home / 'r.jsonl')


def test_calls_that_lose_their_session_id_do_not_lower_a_days_pass_rate(tmp_path, capsys):
    home = days(tmp_path, 16)
    assert sql(home, "UPDATE requests SET session_id = NULL WHERE session_id IN (%s)" % ','.join(f"'d1-{i}'" for i in range(11))) == 11
    assert quality(home, capsys)['verdict'] == 'record incomplete'


def test_a_lower_pass_rate_survives_tasks_that_cannot_change_it(tmp_path, capsys):
    assert quality(days(tmp_path / 'a', 4), capsys)['verdict'] == 'pass rate lower than baseline'
    # one accepted task lost: even on that day it would not help enough
    assert quality(days(tmp_path / 'b', 4, ['d1-0']), capsys)['verdict'] == 'pass rate lower than baseline'
    # recorded before the baseline days began: they can be on none of the compared days
    home = days(tmp_path / 'c', 4)
    with open(home / 'r.jsonl', 'a') as f:
        f.write(''.join('\n' + json.dumps(dict(id=f'old{i}', passed=True, recorded_at=NOW - 60 * DAY)) for i in range(40)))
    assert quality(home, capsys)['verdict'] == 'pass rate lower than baseline'


def test_a_task_is_on_the_day_of_its_first_call_in_any_profile_or_period(tmp_path, capsys):
    """Tasks older than the loaded days, and tasks of a profile that --profile leaves out, are placed, not doubtful."""
    home = days(tmp_path, 4)
    led = Ledger(home, 'coder')
    led.ok('other', NOON - 3 * DAY, usage(10))
    led.write()
    old = Ledger(home)
    old.n = 10_000
    old.ok('ancient', NOW - 90 * DAY, usage(10))
    old.write()
    with open(home / 'r.jsonl', 'a') as f:
        f.write(''.join('\n' + json.dumps(dict(id=f'{s}{i}', passed=True, session_id=s)) for s in ('other', 'ancient') for i in range(30)))
    q = quality(home, capsys, '--profile', 'default')
    assert q['unplaced_tasks'] == 0 and q['verdict'] == 'pass rate lower than baseline' and q['baseline']['tasks'] == 40


# --- 4. route simulate: which call of its session a call is ------------------------------------------------------------

def simulate(home, capsys, when, lose=None):
    """One session: a small first call, then a large one that reads its prompt from cache."""
    w, t = World(home), NOW - DAY
    led = Ledger(home)
    led.ok('s', t, usage(1000))
    led.ok('s', t + 60, usage(200_000, read=199_000))
    led.write()
    if lose is not None:
        assert sql(home, 'UPDATE requests SET session_id = NULL WHERE started_at = ?', t + 60 * lose) == 1
    (home / 'p.json').write_text(json.dumps(dict(rules=[dict(when=when, route_to='tiny')])))
    args = ('route', 'simulate', home / 'p.json', '--home', w.home, '--multipliers', '{"m": 1, "tiny": 0.1}')
    return cli(capsys, *args, '--json'), text(capsys, *args)


FIRST = dict(kind='main', call_index_lt=1)


@pytest.mark.parametrize('lose', [0, 1])
def test_a_call_without_a_session_id_is_not_taken_for_a_first_call(tmp_path, capsys, lose):
    d, _ = simulate(tmp_path / 'a', capsys, FIRST)
    assert not d['saving_established'] and d['change_pct'][1] > 100
    d, out = simulate(tmp_path / 'b', capsys, FIRST, lose)
    assert not d['saving_established'] and d['change_pct'] == [None] * 3 and d['calls_of_unknown_position'] >= 1
    assert 'no saving is established' in out


@pytest.mark.parametrize('lose', [None, 0, 1])
def test_a_rule_that_ignores_the_session_does_not_need_it(tmp_path, capsys, lose):
    d, _ = simulate(tmp_path, capsys, dict(kind='main'), lose)
    assert d['calls_of_unknown_position'] == 0 and d['change_pct'][1] is not None


# --- 5. profile: a task's cost is not cut at the window -----------------------------------------------------------------

def two_periods(home, profile='default', build=True):
    w = World(home)
    w.session(profile, 'warm', NOW - 20 * DAY)
    w.call(profile, 'warm', NOW - 20 * DAY + 1, 10)
    for i in range(12):
        w.session(profile, f's{i}', NOW - 8 * DAY + i)
        w.call(profile, f's{i}', NOW - 8 * DAY + i + 1, 1_000_000)
        w.call(profile, f's{i}', NOW - 2 * DAY + i, 100)
        w.task(f's{i}', True, f's{i}')
    return w.build() if build else w


def test_profile_costs_a_task_by_all_its_calls(tmp_path, capsys):
    w = two_periods(tmp_path)
    o = cli(capsys, 'profile', '--home', tmp_path, '--days', 7, '--json')['outcomes']
    assert o['weighted_per_success'] == w.outcomes(capsys)['weighted_per_success'] == 1_000_100


def test_profile_costs_only_the_tasks_of_the_chosen_profile(tmp_path, capsys):
    w = two_periods(tmp_path, 'coder', build=False)
    w.call('default', 'z', NOW - DAY, 7)
    w.task('z', True, 'z')
    w.build()
    o = cli(capsys, 'profile', '--home', tmp_path, '--profile', 'default', '--json')['outcomes']
    assert o['tasks'] == 1 and o['weighted_per_success'] == 7


def test_profile_gives_no_task_cost_with_an_unreadable_ledger_or_a_damaged_store(tmp_path, capsys):
    two_periods(tmp_path)
    corrupt(tmp_path, 'c')
    o = cli(capsys, 'profile', '--home', tmp_path, '--profile', 'default', '--json')['outcomes']
    assert o['available'] is False and "'c'" not in o['hint'] and ' c ' in o['hint']
    (tmp_path / 'profiles' / 'c' / 'tokenscope' / 'ledger.sqlite3').unlink()
    with open(tmp_path / 'tokenscope' / 'outcomes.jsonl', 'a') as f:
        f.write('{"id":"torn","passed":fal\n')
    o = cli(capsys, 'profile', '--home', tmp_path, '--json')['outcomes']
    assert o['available'] is False and 'damaged' in o['hint']


# --- 6. optimise: comparisons of tasks need every ledger ----------------------------------------------------------------

def corrupt(home, profile):
    p = home / 'profiles' / profile / 'tokenscope' / 'ledger.sqlite3'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b'not a database' * 100)


@pytest.mark.parametrize('args', [(), ('--profile', 'px', '--profile', 'pz')])
def test_r10_is_withheld_when_a_ledger_cannot_be_read(tmp_path, capsys, args):
    w = profiles(tmp_path, False)
    common = ('optimise', '--source', 'hermes', '--all', '--home', w.home, *args)
    f, = [f for f in cli(capsys, *common, '--json')['findings'] if f['rule'] == 'R10']
    assert f['title'] == 'pz uses more per verified success than px'
    corrupt(tmp_path, 'c')
    d = cli(capsys, *common, '--json')
    f, = [f for f in d['findings'] if f['rule'] == 'R10']
    assert f['status'] == 'collect_evidence' and 'ledger of c' in f['recommendation']['reason']
    assert 'ledger of c' in text(capsys, *common)


# --- 7. session flags -----------------------------------------------------------------------------------------------------

def test_a_missing_cache_read_is_not_a_rebuild(tmp_path, capsys):
    """Seven calls after idle gaps append 40,000 tokens to a prefix read from cache: no rebuild. Hide the reads."""
    led = Ledger(tmp_path)
    for i in range(8):
        led.ok('s', NOW - DAY + i * HOUR, usage(150_000, read=100_000, write=40_000, out=10))
    led.write()
    for session in ((), ('--session', 's')):
        d = cli(capsys, 'profile', '--home', tmp_path, '--json', *session)
        s = d['totals'] if session else d['inefficient_sessions'][0]
        assert (s['cache_rebuilds'], s['idle_rebuilds']) == (0, 0)
    r04 = lambda: [f for f in cli(capsys, 'optimise', '--home', tmp_path, '--json')['findings'] if f['rule'] == 'R04']
    assert r04() == []
    sql(tmp_path, 'UPDATE requests SET cached_input_tokens = NULL')
    for session in ((), ('--session', 's')):
        d = cli(capsys, 'profile', '--home', tmp_path, '--json', *session)
        s = d['totals'] if session else d['inefficient_sessions'][0]
        assert (s['cache_rebuilds'], s['idle_rebuilds']) == (None, None)
        assert not any('rebuild' in f for f in s.get('flags', ()))
    assert r04() == []


def bimodal(home, large=9, project=False):
    """`large` sessions of 400,000 units and 8 of about 1,000: a large one is nothing unusual."""
    led = Ledger(home)
    for i in range(large):
        led.ok(f'L{i}', NOW - (30 - i) * HOUR, usage(400_000 + 1000 * i))
    for i in range(8):
        led.ok(f'S{i}', NOW - (20 - i) * HOUR, usage(1000 + 100 * i))
    led.write()
    return home


def session_flags(home, capsys):
    a = cli(capsys, 'anomalies', '--home', home, '--json')
    p = cli(capsys, 'profile', '--home', home, '--json', '--top', 50)
    return ([s['session'] for s in a['sessions']],
            [s['session'] for s in p['inefficient_sessions'] if 'anomalous vs other sessions' in s['flags']])


def test_large_sessions_that_lose_their_ids_do_not_make_the_last_one_unusual(tmp_path, capsys):
    home = bimodal(tmp_path)
    assert session_flags(home, capsys) == ([], [])
    assert sql(home, "UPDATE requests SET session_id = NULL WHERE session_id LIKE 'L%' AND session_id <> 'L8'") == 8
    assert session_flags(home, capsys) == ([], [])


def test_a_few_small_calls_without_a_session_do_not_hide_an_unusual_one(tmp_path, capsys):
    led = Ledger(tmp_path)
    for i in range(30):
        led.ok(f'S{i}', NOW - (40 - i) * HOUR, usage(20_000 + 700 * i))
    led.ok('big', NOW - HOUR, usage(900_000))
    led.ok(None, NOW - 2 * HOUR, usage(500))
    led.ok(None, NOW - 3 * HOUR, usage(500))
    led.write()
    big = sources.sid8('big')
    assert session_flags(tmp_path, capsys) == ([big], [big])


def test_an_agent_without_session_ids_says_nothing_about_another_profiles_sessions(tmp_path, capsys):
    a, b = Ledger(tmp_path), Ledger(tmp_path, 'sdk')
    for i in range(30):
        a.ok(f'S{i}', NOW - (40 - i) * HOUR, usage(20_000 + 700 * i))
    for i in range(20):  # large in total, no larger than the others in any one prompt
        a.ok('big', NOW - HOUR + i, usage(45_000))
    for i in range(100):
        b.ok(None, NOW - 30 * HOUR + i, usage(50_000))
    a.write(), b.write()
    big = sources.sid8('big')
    # those calls may be up to 100 sessions of that profile, which would all be in the baseline
    d = cli(capsys, 'anomalies', '--home', tmp_path, '--json')
    assert d['sessions'] == [] and d['calls_without_a_session'] == 100
    assert '100 calls without a session id' in text(capsys, 'anomalies', '--home', tmp_path)
    assert [s['session'] for s in cli(capsys, 'anomalies', '--home', tmp_path, '--profile', 'default', '--json')['sessions']] == [big]


def test_calls_that_lose_their_project_do_not_make_a_project_day_unusual(tmp_path, capsys):
    """A project uses 100,000 a day; every baseline day but its small calls loses the session id."""
    w = World(tmp_path)
    for k in range(20, 0, -1):
        for part, units in (('L', 100_000 + 500 * (k % 5)), ('S', 6000 + 100 * (k % 5))):
            t = NOON - k * DAY + (part == 'S') * 60
            w.session('default', f'{part}{k}', t - 5)
            w.call('default', f'{part}{k}', t, units)
    w.build()

    def flagged():
        d = cli(capsys, 'anomalies', '--home', tmp_path, '--by-project', '--json')
        return [x['day'] for p in d['projects'] for x in p['days']]
    assert flagged() == []
    assert sql(tmp_path, "UPDATE requests SET session_id = NULL WHERE session_id LIKE 'L%' AND session_id <> 'L1'") == 19
    assert flagged() == []


# --- 8. names from the file system ----------------------------------------------------------------------------------------

@pytest.mark.skipif('sys.platform == "win32"', reason='such a directory name cannot exist')
def test_a_profile_name_cannot_send_terminal_escapes(tmp_path, capsys):
    evil = 'evil\x1b[31mX\u202e'
    a, b = Ledger(tmp_path), Ledger(tmp_path, evil)
    for k in range(25, 0, -1):
        a.ok(f'a{k}', NOON - k * DAY, usage(300_000 if k == 1 else 10_000 + 100 * (k % 3)))
        if k > 2:
            b.ok(f'b{k}', NOON - k * DAY, usage(1000))
    a.write(), b.write()
    for command in (('trend',), ('trend', '--days', '30'), ('anomalies',), ('week',), ('today',), ('sessions',), ('profile',), ('outcomes',)):
        from tokenscope.cli import main
        main([*command, '--home', str(tmp_path)])
        got = capsys.readouterr()
        assert '\x1b' not in got.out + got.err and '\u202e' not in got.out + got.err, command
    assert 'evil\\x1b[31mX\\u202e' in {n for n, _ in sources.profile_dirs(tmp_path)}
    assert cli(capsys, 'week', '--home', tmp_path, '--profile', evil, '--json')['calls'] > 0  # the real name still selects it
    corrupt(tmp_path, 'bad\x1b[31m')
    main(['week', '--home', str(tmp_path)])
    got = capsys.readouterr()
    assert '\x1b' not in got.out + got.err and 'bad\\x1b' in got.err


def test_ordinary_profile_names_are_unchanged(tmp_path):
    for name in ('coder', 'Ben test', 'naïve-é'):
        (tmp_path / 'profiles' / name).mkdir(parents=True)
    assert {n for n, _ in sources.profile_dirs(tmp_path)} == {'default', 'coder', 'Ben test', 'naïve-é'}


# --- 9. second audit: a session's own call count, children in other profiles, ordinary rows without an id ----------------

def count_calls(home, profile='default'):
    """state.db as Hermes writes it: each session with the number of main calls that were answered."""
    n = dict(sql_rows(home, "SELECT session_id, COUNT(*) FROM requests WHERE kind = 'main' AND outcome = 'success' GROUP BY 1", profile))
    with closing(sqlite3.connect((home if profile == 'default' else home / 'profiles' / profile) / 'state.db')) as db, db:
        db.execute('ALTER TABLE sessions ADD COLUMN api_call_count INTEGER DEFAULT 0')
        db.executemany('UPDATE sessions SET api_call_count = ? WHERE id = ?', [(v, k) for k, v in n.items() if k])


def fail(home, calls):
    """Failed calls, (session id, time): in the ledger, not in Hermes' count."""
    led = Ledger(home)
    led.n = 90_000
    for sid, t in calls:
        led.fail(sid, t)
    led.write()


def store(home):
    (home / 'x.json').write_text(json.dumps({'experiments': [dict(
        name='e', lever='target_ratio', expected=None, profiles=['default'], note='', started_at=CHANGE, created_at=CHANGE,
        stopped_at=None, decision=dict(at=NOW, set_at=CHANGE, moved=[]), config_at_start={'default': {}})]}), encoding='utf-8')
    return home


def sides(home, n=40):
    w = World(home)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(n):
        for sid, t, units in ((f'b{i}', CHANGE - DAY + i * 60, 1000), (f'a{i}', CHANGE + DAY + i * 60, 100)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, units + i % 7)
            w.task(sid, True, sid)
    return w


LOSE_PARENT = {'calls': "DELETE FROM requests WHERE session_id LIKE 'r%'", 'ids': "UPDATE requests SET session_id = NULL WHERE session_id LIKE 'r%'"}


@pytest.mark.parametrize('how', LOSE_PARENT)
def test_rejected_tasks_whose_surviving_calls_are_a_childs_in_another_profile_still_count(tmp_path, capsys, how):
    w = sides(tmp_path)
    w.call('helper', 'hw', CHANGE - 30 * DAY + 1, 10)
    for i in range(15):
        t = CHANGE + DAY + 5000 + i * 60
        w.session('default', f'r{i}', t - 1)
        w.call('default', f'r{i}', t, 100 + i % 7)
        w.session('helper', f'kid{i}', t + 2, parent=f'r{i}')
        w.call('helper', f'kid{i}', t + 3, 60_000)
        w.task(f'r{i}', False, f'r{i}')
    home = store(w.build().home)
    assert verdict(home, capsys)['verdict'] == 'rejected (quality regressed)'
    assert sql(home, LOSE_PARENT[how]) == 15
    r = verdict(home, capsys)
    assert r['verdict'] == (NO_IDS if 'ids' in how else UNKNOWN)
    assert r['quality']['status'] == 'unclear' and r['quality']['cost_per_accepted']['result'] == 'unclear'
    assert '15' in r['quality']['reason']


def test_tasks_of_another_profile_do_not_disturb_an_experiment(tmp_path, capsys):
    w = sides(tmp_path)
    for i in range(15):
        w.session('helper', f'h{i}', CHANGE + DAY + i * 60 - 1)
        w.call('helper', f'h{i}', CHANGE + DAY + i * 60, 60_000)
        w.task(f'h{i}', False, f'h{i}')
    r = verdict(store(w.build().home), capsys)
    assert r['verdict'] == 'improved (control not checked)' and r['quality']['skipped'] == {'other profiles only': 15}


@pytest.mark.parametrize('how', ['calls', 'ids'])
def test_accepted_tasks_known_only_by_a_child_elsewhere_do_not_lower_a_days_pass_rate(tmp_path, capsys, how):
    home = days(tmp_path, 16)
    led = Ledger(home, 'helper')
    led.ok('hw', NOON - 25 * DAY, usage(10))
    for i in range(12):
        led.ok(f'kid{i}', NOON - DAY + i * 60 + 5, usage(10))
    led.write()
    state(home, [(f'kid{i}', f'd1-{i}', NOON - DAY + i * 60 + 4) for i in range(12)], 'helper')
    args = '--profile', 'default'
    assert quality(home, capsys, *args)['verdict'] == 'no detectable change'
    ids = ','.join(f"'d1-{i}'" for i in range(12))
    assert sql(home, f"{'DELETE FROM requests' if how == 'calls' else 'UPDATE requests SET session_id = NULL'} WHERE session_id IN ({ids})") == 12
    q = quality(home, capsys, *args)
    assert q['verdict'] == 'record incomplete' and q['unplaced_tasks'] >= 12


def test_the_few_calls_that_lost_their_id_are_set_against_a_verdict_where_they_weigh_most(tmp_path, capsys):
    """Sessions without a recorded start. Five accepted tasks began on the flagged day and went on today."""
    led, tasks = Ledger(tmp_path), []
    led.ok(None, NOON - 27 * DAY, usage(10))
    for k in range(21, 0, -1):
        for i in range(20 if k == 1 else 2):
            led.ok(f'd{k}-{i}', NOON - k * DAY + i * 60, usage((200_000 if k == 1 else 1000) + 10 * k))
            tasks.append(dict(id=f'd{k}-{i}', passed=1 < k < 14 and not i, session_id=f'd{k}-{i}'))
    for i in range(5):
        led.ok(f'go{i}', NOON - DAY + 5000 + i, usage(1000))
        led.ok(f'go{i}', NOW - 60 + i, usage(1000))
        tasks.append(dict(id=f'go{i}', passed=True, session_id=f'go{i}'))
    led.write()
    results(tmp_path / 'r.jsonl', tasks)
    q = quality(tmp_path, capsys)
    assert (q['passed'], q['tasks']) == (5, 25) and not q['verdict'].startswith('pass rate')
    assert sql(tmp_path, "UPDATE requests SET session_id = NULL WHERE session_id LIKE 'go%' AND started_at < ?", NOW - HOUR) == 5
    assert not quality(tmp_path, capsys)['verdict'].startswith('pass rate')


@pytest.mark.parametrize('counted,gap', [(True, 5), (True, 5 * HOUR), (False, 60), (False, 5 * HOUR)])
def test_a_deleted_first_call_does_not_make_the_next_one_first(tmp_path, capsys, counted, gap):
    t = NOW - DAY
    led = Ledger(tmp_path)
    led.ok('warm', t - 20 * DAY, usage(10))
    led.ok('s', t, usage(1000))
    led.ok('s', t + gap, usage(200_000, read=199_000))
    led.write()
    state(tmp_path, [('s', None, t - 1), ('warm', None, t - 20 * DAY - 1)])
    if counted:
        count_calls(tmp_path)
    (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=FIRST, route_to='tiny')])))
    args = ('route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.01}')
    d = cli(capsys, *args, '--json')
    assert not d['saving_established'] and d['calls_of_unknown_position'] == 0 and d['change_pct'][1] > 100
    assert sql(tmp_path, "DELETE FROM requests WHERE session_id = 's' AND started_at < ?", t + 1) == 1
    d = cli(capsys, *args, '--json')
    assert not d['saving_established'] and d['calls_of_unknown_position'] >= 1
    assert 'no saving is established' in text(capsys, *args)


def test_a_complete_call_count_keeps_a_simulated_saving(tmp_path, capsys):
    led, t = Ledger(tmp_path), NOW - DAY
    led.ok('warm', t - 20 * DAY, usage(10))
    for i in range(5):  # opened long before the first call: the count says that none is missing
        led.ok(f's{i}', t + i * HOUR, usage(100_000))
    led.write()
    state(tmp_path, [('warm', None, t - 20 * DAY - 1)] + [(f's{i}', None, t + i * HOUR - 1800) for i in range(5)])
    count_calls(tmp_path)
    (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=FIRST, route_to='tiny')])))
    d = cli(capsys, 'route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.01}', '--json')
    assert d['saving_established'] and d['calls_of_unknown_position'] == 0


def test_a_call_index_counts_the_calls_of_one_profile(tmp_path, capsys):
    a, b = Ledger(tmp_path), Ledger(tmp_path, 'b')
    a.ok('same', NOW - DAY, usage(10))
    b.ok('same', NOW - DAY + 100, usage(100_000))
    a.write(), b.write()
    (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=dict(kind='main', call_index_gte=1), route_to='tiny')])))
    args = ('route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.01}', '--json')
    assert not cli(capsys, *args)['saving_established']
    assert cli(capsys, *args, '--profile', 'b')['calls_moved'] == 0


@pytest.mark.parametrize('size', [0, 300, 1500, 20_000])
def test_ordinary_auxiliary_calls_do_not_hide_an_unusual_session(tmp_path, capsys, size):
    led = Ledger(tmp_path)
    for i in range(30):
        led.ok(f'S{i}', NOW - (40 - i) * HOUR, usage(20_000 + 700 * i))
        if size:
            led.ok(None, NOW - (40 - i) * HOUR + 5, usage(size))
            led.rows[-1] = ('post_auxiliary_call', led.rows[-1][1])
    led.ok('big', NOW - HOUR, usage(900_000))
    led.write()
    big = sources.sid8('big')
    assert session_flags(tmp_path, capsys) == ([big], [big])


def test_ordinary_auxiliary_calls_do_not_hide_an_unusual_project_day(tmp_path, capsys):
    w = World(tmp_path)
    for k in range(25, 0, -1):
        t = NOON - k * DAY
        w.session('default', f's{k}', t - 5)
        w.call('default', f's{k}', t, 400_000 if k == 1 else 10_000 + 100 * (k % 5))
        for i in range(20):
            w.call('default', None, t + 60 + i, 6000, kind='auxiliary')
    w.build()
    d = cli(capsys, 'anomalies', '--home', tmp_path, '--by-project', '--json')
    assert [x['day'] for p in d['projects'] for x in p['days']] == [time.strftime('%Y-%m-%d', time.gmtime(NOON - DAY))]


@pytest.mark.parametrize('edge', ['change', 'window'])
@pytest.mark.parametrize('counted', [True, False])
def test_one_session_opened_just_before_an_edge_does_not_withhold_improved(tmp_path, capsys, edge, counted):
    w = sides(tmp_path)
    t = CHANGE if edge == 'change' else CHANGE - 2 * DAY
    w.session('default', 'edge', t - (30 if edge == 'change' else HOUR))  # the window's own start moves with the clock
    w.call('default', 'edge', t + 3, 100 if edge == 'change' else 1000)
    w.task('edge', True, 'edge')
    home = store(w.build().home)
    if counted:
        count_calls(home)
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved' and sum(r['quality']['unplaced'].values()) == 1  # a full count does not show a lost failed call


def test_a_cost_claim_must_hold_with_and_without_the_tasks_that_may_belong_elsewhere(tmp_path, capsys):
    """The fall comes from one group of dear tasks before the change, which may have begun before the window."""
    w = World(tmp_path)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t in ((f'b{i}', CHANGE - DAY + i * 60), (f'a{i}', CHANGE + DAY + i * 60)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, 100 + i % 7)
            w.task(sid, True, sid)
    for i in range(20):
        w.session('default', f'x{i}', CHANGE - 3 * DAY)
        w.call('default', f'x{i}', CHANGE - DAY + 9000 + i, 5000)
        w.task(f'x{i}', True, f'x{i}')
    r = verdict(store(w.build().home), capsys)
    assert r['quality']['unplaced']['before'] == 20 and r['quality']['cost_per_accepted']['result'] == 'unclear'


@pytest.mark.parametrize('counted', [True, False])
@pytest.mark.parametrize('early', [1, 2])
def test_sessions_opened_before_midnight_keep_a_verdict_only_with_enough_other_tasks(tmp_path, capsys, early, counted):
    w, tasks, midnight = World(tmp_path), [], NOW // DAY * DAY - DAY
    w.session('default', 'warm', NOON - 25 * DAY)
    w.call('default', 'warm', NOON - 25 * DAY + 1, 1000)
    for k in range(21, 0, -1):
        for i in range(6 if k == 1 else 2):
            sid, before = f'd{k}-{i}', k == 1 and i < early
            t = midnight + 60 + i if before else NOON - k * DAY + i * 60
            w.session('default', sid, midnight - 60 if before else t - 5)
            w.call('default', sid, t, (200_000 if k == 1 else 1000) + 10 * k)
            tasks.append(dict(id=sid, passed=k > 1 and not (i and k > 17), session_id=sid))
    w.build()
    results(tmp_path / 'r.jsonl', tasks)
    if counted:
        count_calls(tmp_path)
    q = quality(tmp_path, capsys)
    assert (q['passed'], q['tasks'], q['baseline']['tasks'], q['unplaced_tasks']) == (0, 6, 40, early)
    # a failed call may have been made before midnight and lost, which no count shows; four other tasks are too few
    assert q['verdict'] == ('pass rate lower than baseline' if early == 1 else 'record incomplete')


def test_a_task_with_fewer_calls_than_its_session_made_has_no_upper_end(tmp_path, capsys):
    w = sides(tmp_path)
    home = w.build().home
    count_calls(home)
    assert w.outcomes(capsys)['lower_bound'] is False
    sql(home, "UPDATE sessions SET api_call_count = 2 WHERE id = 'a3'", file='state.db')
    assert w.outcomes(capsys)['lower_bound'] is True
    assert verdict(store(home), capsys)['quality']['cost_per_accepted']['result'] == 'unclear'


def test_r04_counts_the_writes_whose_cache_read_is_missing(tmp_path, capsys):
    led = Ledger(tmp_path)
    for i in range(13):
        led.ok('idle', NOW - DAY + i * HOUR, usage(150_000, read=1000, write=140_000, out=10))
        led.ok('dark', NOW - DAY + i * 10, usage(150_000, read=1000, write=140_000, out=10))
    led.write()
    assert sql(tmp_path, "UPDATE requests SET cached_input_tokens = NULL WHERE session_id = 'dark'") == 13
    f, = [f for f in cli(capsys, 'optimise', '--source', 'hermes', '--all', '--home', tmp_path, '--json')['findings'] if f['rule'] == 'R04']
    by = f['observation']['all_rebuilds_by_association']
    assert (by['idle']['rebuilds'], by['read_unknown']['rebuilds'], f['observation']['rebuilds']) == (12, 12, 12)


def two_ledgers(home):
    """Profile b's use hides that a's last session and a's day are unusual for a alone."""
    a, b = Ledger(home), Ledger(home, 'b')
    for k in range(30, 0, -1):
        a.ok(f'a{k}', NOON - k * DAY, usage(100_000 if k == 2 else 10_000 + 100 * (k % 5)))
        b.ok(f'b{k}', NOON - k * DAY, usage(1_000_000 + (k % 7) * 150_000))
    a.write(), b.write()
    return home


def test_an_unreadable_ledger_does_not_make_the_rest_unusual(tmp_path, capsys):
    from tokenscope import dashboard_data
    home = two_ledgers(tmp_path)

    def flags(*args):
        d = cli(capsys, 'anomalies', '--home', home, '--json', *args)
        return [x['day'] for x in d['days'] if any(m['flagged'] for m in x['metrics'].values())], d['sessions'], d['alerts']
    r08 = lambda: [f for f in cli(capsys, 'optimise', '--source', 'hermes', '--all', '--home', home, '--json')['findings'] if f['rule'] == 'R08']
    assert flags() == ([], [], []) and session_flags(home, capsys) == ([], []) and r08() == []
    corrupt(home, 'b')
    assert flags() == ([], [], []) and session_flags(home, capsys) == ([], []) and r08() == []
    d = cli(capsys, 'anomalies', '--home', home, '--json')
    assert d['summary']['days_flagged'] is None and d['summary']['sessions_flagged'] is None
    assert dashboard_data.anomalies_report(home)['alerts'] == []
    assert 'no day or session is unusual' not in text(capsys, 'anomalies', '--home', home)
    assert flags('--profile', 'default')[0]  # what can be read is still judged when it is asked for alone


@pytest.mark.skipif('sys.platform == "win32"', reason='such a directory name cannot exist')
def test_two_directory_names_never_become_one_profile(tmp_path, capsys):
    a, b = Ledger(tmp_path, 'x\x1b'), Ledger(tmp_path, 'x\\x1b')
    a.ok('s1', NOW - 60, usage(100)), b.ok('s2', NOW - 60, usage(7))
    a.write(), b.write()
    names = [n for n, _ in sources.profile_dirs(tmp_path) if n != 'default']
    assert len(set(names)) == 2
    for n in (*names, 'x\x1b'):
        assert cli(capsys, 'week', '--home', tmp_path, '--profile', n, '--json')['calls'] == 1


def test_no_recorded_text_can_send_terminal_escapes(tmp_path, capsys):
    from tokenscope.cli import main
    evil = '\x1b[31mEV\u202eIL\x07\x9b'
    home = sides(tmp_path, 12).build().home
    store(home)
    sql(home, 'UPDATE requests SET model = ?, provider = ?', 'm' + evil, 'p' + evil)
    results(home / 'r.jsonl', [dict(id=f'T{evil}{i}', passed=True, session_id=f'gone{i}') for i in range(3)])
    x = json.loads((home / 'x.json').read_text())
    x['experiments'][0]['profiles'] = ['default', 'p' + evil]
    (home / 'x.json').write_text(json.dumps(x))
    exp = ('experiment', '--store', home / 'x.json', '--home', home)
    for command in (('today',), ('week',), ('models',), ('latency',), ('windows',), ('sessions',), ('outcomes', '--results', home / 'r.jsonl'),
                    (*exp, 'report', 'e'), (*exp, 'list')):
        main([str(a) for a in command] + ([] if command[0] == 'experiment' else ['--home', str(home)]))
        got = capsys.readouterr()
        assert got.out and not {'\x1b', '\x07', '\x9b', '\u202e'} & set(got.out + got.err), command


def test_the_worst_ratio_is_the_worst_over_every_choice():
    from itertools import product

    from tokenscope import claims
    rng = random.Random(5)
    for _ in range(400):
        units = [(rng.randint(0, 50), rng.randint(0, 2), rng.random() < 0.5) for _ in range(rng.randint(1, 8))]
        sure, maybe = [u for u in units if u[2]], [u for u in units if not u[2]]
        if not sum(u[1] for u in sure):
            continue
        ratios = [sum(u[0] for u in c) / sum(u[1] for u in c) for take in product((0, 1), repeat=len(maybe))
                  for c in [sure + [u for u, x in zip(maybe, take) if x]]]
        assert claims._extreme(units, 1, None) == pytest.approx(max(ratios))
        assert claims._extreme(units, -1, None) == pytest.approx(min(ratios))


def test_no_placement_of_uncertain_tasks_goes_beyond_the_ends_of_a_pass_rate():
    from tokenscope import anomalies
    rng = random.Random(6)
    for _ in range(400):
        sure = (rng.randint(3, 8), rng.randint(3, 8))  # accepted, rejected
        doubt, there, elsewhere = ((rng.randint(0, 3), rng.randint(0, 3)) for _ in range(3))
        free = rng.randint(0, 4)
        k, n = sure[0] + there[0], sum(sure) + sum(there)
        seen = [(a, b) for da in range(doubt[0] + 1) for dr in range(doubt[1] + 1) for ga in range(elsewhere[0] + 1)
                for gr in range(elsewhere[1] + 1) for la in range(there[0] + 1) for lr in range(there[1] + 1) if ga + gr + la + lr <= free
                for a in [k + da + ga - la] for b in [n + da + dr + ga + gr - la - lr]]
        for up in (True, False):
            soft = (elsewhere[0], there[1]) if up else (elsewhere[1], there[0])
            rate, limit = anomalies._corner(k, n, doubt, soft, min(free, sum(soft)), up)
            pick = max if up else min
            assert rate == pytest.approx(pick(a / b for a, b in seen))
            assert limit == pytest.approx(pick(outcomes.wilson(a, b)[up] for a, b in seen))


# --- any loss, at random: a claim is the one complete evidence makes, or none ---------------------------------------------

def lose(rng, home, tasks, path, only=''):
    """Drop some links, session ids, calls of sessions whose start is recorded, or usage; often of one kind of task only."""
    rate, kinds = rng.choice((0.1, 0.4, 0.6, 1)), rng.choice(((True,), (False,), (True, False)))  # one draw, so that losses lean one way
    pick = [t for t in tasks if rng.random() < rate and t['passed'] in kinds]
    pick = [t for t in pick if t['id'].startswith(only)]
    ids = [t['session_id'] for t in pick][:900]
    early = rng.choice(('', ' AND started_at < (SELECT MAX(started_at) FROM requests r WHERE r.session_id = requests.session_id)'))
    where = f"WHERE session_id IN ({','.join('?' * len(ids))}){early}"
    how = rng.choice(('link', 'id', 'calls', 'usage'))
    if how == 'link':
        path.write_text(''.join(json.dumps(t) + '\n' for t in unlink(tasks, {t['id'] for t in pick})))
    else:
        sql(home, {'id': 'UPDATE requests SET session_id = NULL ', 'calls': 'DELETE FROM requests ',
                   'usage': 'UPDATE requests SET input_tokens = NULL, output_tokens = NULL '}[how] + where, *ids)
    return how, len(ids), bool(early)


def experiment_claims(home, capsys):
    q = verdict(home, capsys)
    c = q['quality'].get('cost_per_accepted') or {}
    withheld = any(x in q['verdict'] for x in ('unclear', 'not checked')) or not q['verdict'].startswith(('improved', 'rejected', 'worse'))
    per_call = q['vs_same_length']['verdict'].partition(' ')[0]
    return {'verdict': None if withheld else q['verdict'], 'per call': per_call if per_call in ('improved', 'worse') else None,
            'quality': q['quality']['status'] if q['quality']['status'] in ('held', 'regressed') else None,
            'cost': c.get('result') if c.get('result') not in ('unclear', None) else None}


def quality_claims(home, capsys):
    d = cli(capsys, 'anomalies', '--home', home, '--outcomes', home / 'r.jsonl', '--json')
    said = [x['quality']['verdict'] for x in d['days'] if 'quality' in x]
    return {'quality': next((v for v in said if v.endswith('than baseline')), None)}


def only_withdrawn(full, lossy, what):
    for k, v in lossy.items():
        assert v is None or v == full[k], (what, k, full, lossy)


@pytest.mark.parametrize('seed', range(40))
def test_random_loss_never_creates_or_turns_an_experiment_claim(tmp_path, capsys, seed):
    rng = random.Random(seed)
    home = experiment(tmp_path, rng.choice((0, 5, 12)), rng.choice((0, 20, 80)), rng.random() < 0.5, shared=rng.choice((0, 0, 1, 12)))
    path = home / 'tokenscope' / 'outcomes.jsonl'
    tasks = [json.loads(x) for x in path.read_text().splitlines()]
    full = experiment_claims(home, capsys)
    what = lose(rng, home, tasks, path)
    only_withdrawn(full, experiment_claims(home, capsys), what)


@pytest.mark.parametrize('seed', range(40))
def test_random_loss_never_creates_or_turns_a_days_quality_verdict(tmp_path, capsys, seed):
    rng = random.Random(seed)
    home = days(tmp_path, rng.choice((4, 15, 16, 17)))
    path = home / 'r.jsonl'
    tasks = [json.loads(x) for x in path.read_text().splitlines()]
    full = quality_claims(home, capsys)
    what = lose(rng, home, tasks, path, rng.choice(('', 'd1-', 'd1-')))  # the flagged day is d1
    only_withdrawn(full, quality_claims(home, capsys), what)


@pytest.mark.parametrize('seed', range(40))
def test_random_loss_never_creates_a_simulated_saving(tmp_path, capsys, seed):
    rng = random.Random(seed)
    led = Ledger(tmp_path)
    for s in range(rng.randint(1, 5)):
        for i in range(rng.randint(1, 6)):
            size = rng.choice((1000, 50_000, 200_000))
            led.ok(f's{s}', NOW - DAY + s * 1000 + i * 60, usage(size, read=rng.choice((0, size - 500)) if i else 0))
    led.write()
    when = rng.choice((FIRST, dict(kind='main', call_index_gte=2), dict(kind='main', input_tokens_lt=60_000), dict(kind='main')))
    (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=when, route_to='tiny')])))
    args = ('route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.5}', '--json')
    full = cli(capsys, *args)['saving_established']
    for r, in sql_rows(tmp_path, 'SELECT event_id FROM requests ORDER BY started_at'):
        if rng.random() < 0.4:
            sql(tmp_path, 'UPDATE requests SET session_id = NULL WHERE event_id = ?', r)
    assert full or not cli(capsys, *args)['saving_established'], when


def lose_calls(rng, home):
    """Take calls or their ids from sessions of either profile, often of one kind of task only."""
    names, how = rng.choice((['b'], ['a'], ['x'], ['r'], ['q'], ['a', 'r'], ['b', 'a', 'x', 'r', 'q'])), rng.choice(('DELETE FROM requests', 'UPDATE requests SET session_id = NULL'))
    which, rate = rng.choice((('default',), ('helper',), ('default', 'helper'))), rng.choice((0.1, 0.5, 1))
    for profile in which:
        for event, sid in sql_rows(home, 'SELECT event_id, session_id FROM requests WHERE session_id IS NOT NULL ORDER BY started_at, session_id', profile):
            if sid.removeprefix('kid-')[0] in names and rng.random() < rate:
                sql(home, f'{how} WHERE event_id = ?', event, profile=profile)
    return names, how, which, rate


def delegating(home, rng):
    """Tasks around a change whose sessions made several calls, some by a child in either profile, some without an id.
    Some children are listed only by their parent's profile, and some calls before the change failed."""
    w, failed = World(home), rng.random() < 0.5
    for profile in ('default', 'helper'):
        w.session(profile, f'warm-{profile}', CHANGE - 30 * DAY)
        w.call(profile, f'warm-{profile}', CHANGE - 30 * DAY + 1, 10)
    dear = rng.choice((1, 1, 60))  # what a rejected task's child costs
    for name, n, t0, passed, units in (('b', 40, CHANGE - DAY, True, 1000), ('a', 40, CHANGE + DAY, True, 100),
                                       ('r', rng.choice((0, 15)), CHANGE + DAY + 5000, False, 100), ('x', rng.choice((0, 3, 20)), CHANGE - HOUR, rng.random() < 0.5, 300),
                                       ('q', rng.choice((0, 0, 15)), CHANGE + DAY + 7000, False, 100)):
        for i in range(n):
            sid, t = f'{name}{i}', t0 + i * 60
            if name == 'q':  # another profile's task; its child worked in this one
                w.session('helper', sid, t - 1)
                w.call('helper', sid, t, units)
                w.session(rng.choice(('default', 'helper')), f'kid-{sid}', t + 2, parent=sid)
                w.call('default', f'kid-{sid}', t + 3, units)
                w.task(sid, passed, sid)
                continue
            w.session('default', sid, t - 1)
            if name != 'x' or not failed:
                w.call('default', sid, t, units + i % 7)
            if name == 'x' or rng.random() < 0.3:
                w.call('default', sid, t + (2 * HOUR if name == 'x' else 9), units + i % 5)
            if name == 'r' or rng.random() < 0.2:
                child = rng.choice(('default', 'helper'))
                w.session(rng.choice((child, 'default')), f'kid-{sid}', t + 2, parent=sid)
                w.call(child, f'kid-{sid}', t + 3, units * (dear if name == 'r' else 1))
            w.task(sid, passed, sid)
    for _ in range(rng.choice((0, 0, 1, 30))):
        w.call('default', None, CHANGE + rng.uniform(-2, 1.9) * DAY, 50, kind=rng.choice(('main', 'auxiliary')))
    store(w.build().home)
    if failed:
        fail(home, [(sid, start + 1) for sid, _, start, _ in w.sessions['default'] if sid[0] == 'x'])
    for profile in ('default', 'helper'):
        count_calls(home, profile)
    return home


@pytest.mark.parametrize('seed', range(60))
def test_random_loss_with_children_and_two_profiles_never_creates_or_turns_an_experiment_claim(tmp_path, capsys, seed):
    rng = random.Random(1000 + seed)
    home = delegating(tmp_path, rng)
    full, moved = experiment_claims(home, capsys), verdict(home, capsys)['vs_same_length']['verdict'].startswith('inconclusive (control')
    what = lose_calls(rng, home)
    lossy = experiment_claims(home, capsys)
    if moved and 'control not checked' in verdict(home, capsys)['vs_same_length']['verdict']:
        lossy['verdict'] = None  # a control without calls is no control: the per-call verdict says so (docs/experiments.md)
    only_withdrawn(full, lossy, what)


def test_the_random_experiments_make_claims_to_lose(tmp_path, capsys):
    """Otherwise the test above could pass by saying nothing."""
    said = [experiment_claims(delegating(tmp_path / str(i), random.Random(1000 + i)), capsys) for i in range(20)]
    assert sum(x['quality'] is not None for x in said) >= 10 and sum(x['cost'] is not None for x in said) >= 5
    assert {'held', 'regressed'} <= {x['quality'] for x in said}


def test_missing_calls_are_counted_where_they_were_logged(monkeypatch):
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(7 * DAY))
    monkeypatch.delenv('TOKENSCOPE_STUDY', raising=False)
    meta = {'a': dict(profile='default', started=NOW - DAY, calls=2), 'gone': dict(profile='default', started=NOW - DAY, calls=3),
            'early': dict(profile='default', started=NOW - 9 * DAY, calls=3), 'cut': dict(profile='default', started=NOW - 9 * DAY, calls=3),
            'none': dict(profile='default', started=NOW - DAY, calls=0), 'sub': dict(profile='default', started=NOW - DAY, calls=2, parent='a')}
    row = lambda profile, sid, at: dict(profile=profile, session_id=sid, started_at=at, kind='main', outcome='success')
    rows = [row('default', 'cut', NOW - 6 * DAY), row('default', 'a', NOW - DAY), row('default', 'a', NOW - DAY + 1),
            row('helper', 'sub', NOW - DAY), row('helper', 'sub', NOW - DAY + 1)]
    lost = outcomes.lost_calls
    assert lost(rows, meta, now=NOW) == {('default', 'gone'): 3}  # `cut` was pruned, `early` is older than the record
    assert lost(rows, meta) == {('default', 'gone'): 3, ('default', 'cut'): 2}
    monkeypatch.setenv('TOKENSCOPE_STUDY', '1')  # nothing is pruned, so retention explains nothing
    assert lost(rows, meta, now=NOW) == {('default', 'gone'): 3, ('default', 'cut'): 2}
    monkeypatch.delenv('TOKENSCOPE_STUDY')
    # `gone` was not delegated, so it is the default profile's; so is `a`
    assert lost(rows[:-1], meta, ['helper'], NOW) == {('default', 'sub'): 1}
    assert lost(rows[:2] + rows[3:], meta, ['helper'], NOW) == {}
    meta['gone']['parent'] = 'a'  # a delegated child without any call may have run in any profile
    assert lost(rows, meta, ['helper'], NOW) == {('default', 'gone'): 3}
    # a profile without any row: nothing shows that it was ever recorded, which matters only to a claim about it
    other = {'x': dict(profile='b', started=NOW - DAY, calls=4), 'old': dict(profile='b', started=NOW - 9 * DAY, calls=4)}
    assert lost(rows, other, now=NOW) == {}
    assert lost(rows, other, now=NOW, named=['b']) == lost(rows, other, ['b'], NOW) == {('b', 'x'): 4}  # `old` was pruned


def test_how_long_calls_are_kept_is_read_from_the_ledger(tmp_path, monkeypatch, capsys):
    """A ledger kept for a year lost nothing to retention after a week, whatever the process that reads it has set (#233)."""
    monkeypatch.delenv('TOKENSCOPE_STUDY', raising=False)
    path, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(365 * DAY))
    with closing(core.connect_writer(path)) as db, core.writer_transaction(db):
        for i, at in enumerate((20, 20, 1)):
            core.insert(db, core.project('post_api_request', dict(api_request_id=f'r{i}', session_id='s', started_at=now - at * DAY + i, ended_at=now - at * DAY + i + 1,
                                                                  model='m', usage=usage(100))), core.retention_window(db))
    monkeypatch.delenv('TOKENSCOPE_RETENTION_SECONDS')
    state(tmp_path, [('s', None, now - 20 * DAY - 5)])
    with closing(sqlite3.connect(tmp_path / 'state.db')) as db, db:
        db.execute('ALTER TABLE sessions ADD COLUMN api_call_count')
        db.execute('UPDATE sessions SET api_call_count = 5')
    rows, meta = sources.load_attempts(tmp_path), sources.load_sessions(tmp_path)
    assert outcomes.kept_from(tmp_path, now)['default'] == pytest.approx(now - 365 * DAY, abs=60)
    lost = lambda: outcomes.lost_calls(rows, meta, now=now, kept=outcomes.kept_from(tmp_path, now))
    assert lost() == {('default', 's'): 2}
    r = ex.report(dict(name='e', lever='x', profiles=['default'], started_at=now - 10 * DAY, stopped_at=None, created_at=now, config_at_start={}),
                  rows, meta, {}, tmp_path, now=now)
    assert r['before']['calls_not_in_ledger'] == r['after']['calls_not_in_ledger'] == 2
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(7 * DAY))  # the variable still wins: such calls may be pruned at the next write
    assert lost() == {}
    with closing(core.connect_writer(path)) as db, core.writer_transaction(db):  # a study that the ledger notes keeps them all (#245)
        core.set_meta(db, {core.SETTINGS_META: json.dumps({**core._stored_settings(db), core.STUDY: 1})})
    assert lost() == {('default', 's'): 2}


def test_a_lost_call_only_counts_against_a_policy_that_could_move_it(tmp_path, capsys):
    led = Ledger(tmp_path)
    led.ok('s', NOW - DAY, usage(1000))
    led.ok('s', NOW - DAY + 60, usage(1000))
    led.ok(None, NOW - DAY + 70, usage(90_000))
    led.write()
    sql(tmp_path, "UPDATE requests SET kind = 'auxiliary' WHERE session_id IS NULL")
    state(tmp_path, [('s', None, NOW - DAY - 1)])
    count_calls(tmp_path)
    sql(tmp_path, 'DELETE FROM requests WHERE started_at = ?', NOW - DAY + 60)
    for kind, saving, lost in (('main', False, 1), ('auxiliary', True, 0)):
        (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=dict(kind=kind), route_to='tiny')])))
        d = cli(capsys, 'route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.01}', '--json')
        assert (d['saving_established'], d['calls_not_in_ledger']) == (saving, lost), kind


@pytest.mark.parametrize('seed', range(40))
def test_random_loss_in_two_profiles_never_creates_a_simulated_saving(tmp_path, capsys, seed):
    rng = random.Random(2000 + seed)
    for profile in ('default', 'b'):
        led, sessions = Ledger(tmp_path, profile), []
        led.ok(f'first-{profile}', NOW - 2 * DAY, usage(1000))  # the record's start, never lost: see docs/measurement.md
        for s in range(rng.randint(1, 4)):  # the same ids in both
            for i in range(rng.randint(1, 5)):
                size = rng.choice((1000, 50_000, 200_000))
                led.ok(f's{s}', NOW - DAY + s * 1000 + i * 60, usage(size, read=rng.choice((0, size - 500)) if i else 0))
            sessions.append((f's{s}', None, NOW - DAY + s * 1000 - 1))
        led.write()
        state(tmp_path, sessions, *([] if profile == 'default' else [profile]))
        count_calls(tmp_path, profile)
    when = rng.choice((FIRST, dict(kind='main', call_index_gte=1), dict(kind='main', input_tokens_lt=60_000), dict(kind='main')))
    (tmp_path / 'p.json').write_text(json.dumps(dict(rules=[dict(when=when, route_to='tiny')])))
    args = ('route', 'simulate', tmp_path / 'p.json', '--home', tmp_path, '--multipliers', '{"m": 1, "tiny": 0.5}', '--json')
    full = cli(capsys, *args)['saving_established']
    for profile in ('default', 'b'):
        for r, in sql_rows(tmp_path, "SELECT event_id FROM requests WHERE session_id NOT LIKE 'first-%' ORDER BY started_at", profile):
            if rng.random() < 0.3:
                sql(tmp_path, rng.choice(('DELETE FROM requests', 'UPDATE requests SET session_id = NULL')) + ' WHERE event_id = ?', r, profile=profile)
    if sum(len(sql_rows(tmp_path, 'SELECT 1 FROM requests', x)) for x in ('default', 'b')):
        assert full or not cli(capsys, *args)['saving_established'], when


# --- 10. third audit: what a call count does not show, children listed only by their parent, tasks that share a session ---

LOSE_FAILED = {'calls': "DELETE FROM requests WHERE outcome = 'failed'", 'ids': "UPDATE requests SET session_id = NULL WHERE outcome = 'failed'"}


@pytest.mark.parametrize('how', LOSE_FAILED)
@pytest.mark.parametrize('passed,n,rejected,full', [(False, 20, 0, 'improved'), (True, 80, 5, 'rejected (quality regressed)')])
def test_a_lost_failed_call_does_not_move_its_task(tmp_path, capsys, how, passed, n, rejected, full):
    """Hermes counts answered calls only, so its count agrees with and without the failed call before the change."""
    w = sides(tmp_path)
    for t in w.tasks:
        t['passed'] = t['id'][0] == 'b' or int(t['id'][1:]) >= rejected
    for i in range(n):
        w.session('default', f'x{i}', CHANGE - HOUR + i)
        w.call('default', f'x{i}', CHANGE + HOUR + i, 100)
        w.task(f'x{i}', passed, f'x{i}')
    home = store(w.build().home)
    fail(home, [(f'x{i}', CHANGE - HOUR + i + 1) for i in range(n)])
    count_calls(home)
    r = verdict(home, capsys)
    assert r['verdict'] == full and r['quality']['skipped'] == {'spans a window edge': n}
    assert sql(home, LOSE_FAILED[how]) == n
    r = verdict(home, capsys)
    assert r['verdict'] == (NO_IDS if 'ids' in how else 'improved per recorded call (quality unclear)') and r['quality']['unplaced']['after'] >= n


@pytest.mark.parametrize('how', LOSE_FAILED)
def test_a_lost_failed_call_does_not_lower_a_days_pass_rate(tmp_path, capsys, how):
    w, tasks, midnight = World(tmp_path), [], NOW // DAY * DAY - DAY
    w.session('default', 'warm', NOON - 25 * DAY)
    w.call('default', 'warm', NOON - 25 * DAY + 1, 1000)
    for k in range(21, 0, -1):
        for i in range(8 if k == 1 else 2):
            sid, t = f'd{k}-{i}', NOON - k * DAY + i * 60
            w.session('default', sid, t - 5)
            w.call('default', sid, t, (200_000 if k == 1 else 1000) + 10 * k)
            tasks.append(dict(id=sid, passed=not (i and k > 17), session_id=sid))
    for i in range(12):
        w.session('default', f'x{i}', midnight - 600 + i)
        w.call('default', f'x{i}', midnight + 600 + i, 1000)
        tasks.append(dict(id=f'x{i}', passed=False, session_id=f'x{i}'))
    w.build()
    fail(tmp_path, [(f'x{i}', midnight - 500 + i) for i in range(12)])
    results(tmp_path / 'r.jsonl', tasks)
    count_calls(tmp_path)
    assert quality(tmp_path, capsys)['verdict'] == 'no detectable change'
    assert sql(tmp_path, LOSE_FAILED[how]) == 12
    q = quality(tmp_path, capsys)
    assert q['verdict'] == 'record incomplete' and q['unplaced_tasks'] >= 12


@pytest.mark.parametrize('how', ['calls', 'ids'])
@pytest.mark.parametrize('listed_by', ['default', 'helper'])
def test_a_child_listed_only_by_its_parent_may_have_run_in_any_profile(tmp_path, capsys, how, listed_by):
    w = sides(tmp_path)
    w.session('helper', 'hw', CHANGE - 30 * DAY)
    w.call('helper', 'hw', CHANGE - 30 * DAY + 1, 10)
    for i in range(15):
        t = CHANGE + DAY + 5000 + i * 60
        w.session('helper', f'r{i}', t - 1)
        w.call('helper', f'r{i}', t, 100)
        w.session(listed_by, f'kid{i}', t + 2, parent=f'r{i}')
        w.call('default', f'kid{i}', t + 3, 100)
        w.task(f'r{i}', False, f'r{i}')
    home = store(w.build().home)
    assert verdict(home, capsys)['verdict'] == 'rejected (quality regressed)'
    assert sql(home, LOSE_PARENT[how].replace("'r%'", "'kid%'")) == 15
    r = verdict(home, capsys)
    assert r['quality']['status'] == 'unclear' and r['quality']['cost_per_accepted']['result'] == 'unclear'
    assert r['verdict'] == (NO_IDS if how == 'ids' else UNKNOWN)


@pytest.mark.parametrize('how', ['calls', 'ids'])
def test_a_day_is_not_judged_without_children_listed_only_by_their_parent(tmp_path, capsys, how):
    w, tasks = World(tmp_path), []
    for profile in ('default', 'helper'):
        w.session(profile, f'warm-{profile}', NOON - 25 * DAY)
        w.call(profile, f'warm-{profile}', NOON - 25 * DAY + 1, 1000)
    for k in range(21, 0, -1):
        for i in range(40 if k == 1 else 2):
            sid, t, there = f'd{k}-{i}', NOON - k * DAY + i * 60, k == 1 and i >= 8  # there: only its child worked here
            w.session('helper' if there else 'default', sid, t - 5)
            w.call('helper' if there else 'default', sid, t, (200_000 if k == 1 else 1000) + 10 * k)
            if there:
                w.session('helper', f'kid-{sid}', t + 2, parent=sid)
                w.call('default', f'kid-{sid}', t + 3, 1000)
            tasks.append(dict(id=sid, passed=there or k > 1 and not (i and k > 17), session_id=sid))
    w.build()
    results(tmp_path / 'r.jsonl', tasks)
    full = quality(tmp_path, capsys, '--profile', 'default')
    assert (full['tasks'], full['passed'], full['verdict']) == (40, 32, 'no detectable change')
    assert sql(tmp_path, LOSE_PARENT[how].replace("'r%'", "'kid-%'")) == 32
    q = quality(tmp_path, capsys, '--profile', 'default')
    assert q['verdict'] == 'record incomplete' and q['unplaced_tasks'] >= 32


@pytest.mark.parametrize('lost', ['link', 'calls', 'ids'])
@pytest.mark.parametrize('pairs', [1, 40])
def test_tasks_that_share_a_session_do_not_gain_a_verdict_when_one_loses_it(tmp_path, capsys, lost, pairs):
    home = experiment(tmp_path, 0, 0, True, shared=0)
    path = home / 'tokenscope' / 'outcomes.jsonl'
    tasks = [json.loads(x) for x in path.read_text().splitlines()]
    tasks = [dict(t, passed=t['id'][0] == 'b' or int(t['id'][1:]) >= 15) for t in tasks]
    tasks += [dict(tasks[0], id=f'dup{i}', session_id=f'a{39 - i}', passed=39 - i >= 15) for i in range(pairs)]
    path.write_text(''.join(json.dumps(t) + '\n' for t in tasks))
    full = verdict(home, capsys)
    assert full['quality']['shared_calls'] == 2 * pairs
    # one pair cannot change the answer; when every outcome after the change shares calls there is none
    assert full['quality']['status'] == ('regressed' if pairs == 1 else 'not checked')
    assert pairs == 1 or 'not independent' in full['quality']['reason']
    if lost == 'link':
        path.write_text(''.join(json.dumps(t) + '\n' for t in unlink(tasks, {f'dup{i}' for i in range(pairs)})))
    else:
        assert sql(home, {'calls': 'DELETE FROM requests', 'ids': 'UPDATE requests SET session_id = NULL'}[lost]
                   + f" WHERE session_id IN ({','.join('?' * pairs)})", *(f'a{39 - i}' for i in range(pairs))) == pairs
    q = verdict(home, capsys)['quality']
    assert q['status'] in ({'regressed', 'unclear'} if pairs == 1 else {'not checked', 'unclear'})


def test_deleted_transcript_calls_do_not_make_an_accepted_task_cheaper(tmp_path, capsys):
    home = store(sides(tmp_path).build().home)
    path = home / 'tokenscope' / 'outcomes.jsonl'
    tasks = [json.loads(x) for x in path.read_text().splitlines()]
    path.write_text(''.join(json.dumps(dict(t, recorded_at=CHANGE - HOUR) if t['id'][0] == 'b' else t) + '\n' for t in tasks))
    some = "session_id IN ('b0', 'b1', 'b2', 'b3', 'b4', 'b5', 'b6', 'b7', 'b8', 'b9')"
    assert sql(home, f"UPDATE requests SET event_id = 'cc-' || event_id WHERE {some}") == 10
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (periods recorded differently)' and r['quality']['cost_per_accepted']['result'] == 'unclear'
    assert sql(home, f'DELETE FROM requests WHERE {some}') == 10
    r = verdict(home, capsys)
    assert r['quality']['without_calls']['before'] == 10 and r['quality']['cost_per_accepted']['result'] == 'unclear'
    assert r['verdict'] == UNKNOWN and 'which has no count of them' in r['vs_same_length']['note']


def test_a_count_proves_lost_calls_without_a_start_and_beside_a_colliding_id():
    row = lambda profile, sid, at: dict(profile=profile, session_id=sid, started_at=at, kind='main', outcome='success')
    rows = [row('default', 'warm', NOW - 9 * DAY), row('b', 'same', NOW - DAY), row('b', 'same', NOW - DAY + 1)]
    entry = lambda profile, calls, started=NOW - DAY: dict(profile=profile, started=started, calls=calls)
    assert outcomes.lost_calls(rows, {'gone': entry('default', 3, None)}) == {('default', 'gone'): 3}
    # b lists the id itself but has no count: its calls are its own, not the ones the default profile lost
    mine, other = entry('default', 2), entry('b', None)
    meta = {'same': dict(profile=None, started=NOW - DAY, calls=None), ('default', 'same'): mine, ('b', 'same'): other}
    assert outcomes.lost_calls(rows, meta) == {('default', 'same'): 2}
    assert outcomes.lost_calls(rows, {'same': mine}) == {('default', 'same'): 2}  # nobody delegated it, so b's calls are not its own
    assert outcomes.lost_calls(rows, {'same': dict(mine, parent='p')}) == {}  # a delegated child: b logged it


def two_calls(home, after, tasks=True):
    """40 sessions of two calls on each side of the change; those after it have a first call of `after` units and a small one."""
    w = World(home)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t, first, second in ((f'b{i}', CHANGE - DAY + i * 60, 1000, 1000), (f'a{i}', CHANGE + DAY + i * 60, after, 100)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, first + i % 7)
            w.call('default', sid, t + 5, second + i % 7)
            if tasks:
                w.task(sid, True, sid)
    store(w.build().home)
    count_calls(home)
    return home


@pytest.mark.parametrize('tasks', [True, False])
@pytest.mark.parametrize('after,full', [(5000, 'worse'), (1900, 'no detectable change')])
@pytest.mark.parametrize('gone', ['first calls', 'one session', 'one call'])
def test_calls_that_hermes_counted_and_the_ledger_lacks_do_not_make_calls_cheaper(tmp_path, capsys, after, full, tasks, gone):
    home = two_calls(tmp_path, after, tasks)
    assert verdict(home, capsys)['vs_same_length']['verdict'] == full
    where = {'first calls': f"session_id LIKE 'a%' AND input_tokens >= {after}", 'one session': "session_id = 'a3'",
             'one call': f"session_id = 'a3' AND input_tokens >= {after}"}[gone]
    n = sql(home, f'DELETE FROM requests WHERE {where}')
    r = verdict(home, capsys)
    assert r['after']['calls_not_in_ledger'] == n == {'first calls': 40, 'one session': 2, 'one call': 1}[gone]
    v = r['vs_same_length']
    if gone == 'first calls':
        assert v['verdict'] == 'inconclusive (some usage unknown)' and 'not in the ledger' in v['note']
    else:  # one or two free calls do not hide a rise this large
        assert v['verdict'] == ('worse' if full == 'worse' else 'inconclusive (some usage unknown)')


def test_a_lost_call_withholds_a_saving_only_while_its_session_was_active(tmp_path, capsys):
    """One old gap in the ledger must not block every later experiment."""
    w = sides(tmp_path)
    for sid, t in (('old', CHANGE - 20 * DAY), ('x', CHANGE - HOUR)):
        w.session('default', sid, t)
        w.call('default', sid, t + 1, 1000)
        w.call('default', sid, t + 60, 1000)
    home = store(w.build().home)
    count_calls(home)
    recorded(home, 'last_activity_at', {'old': CHANGE - 20 * DAY + 60})
    assert verdict(home, capsys)['vs_same_length']['verdict'] == 'improved'
    assert sql(home, f"DELETE FROM requests WHERE session_id = 'old' AND started_at < {CHANGE - 20 * DAY + 30}") == 1
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved' and r['after']['calls_not_in_ledger'] == 0
    # x began before the change: the call it lost may have been made after it, and have cost anything
    assert sql(home, f"DELETE FROM requests WHERE session_id = 'x' AND started_at < {CHANGE - HOUR + 30}") == 1
    r = verdict(home, capsys)
    assert r['vs_same_length']['verdict'] == 'inconclusive (some usage unknown)'
    assert (r['before']['calls_not_in_ledger'], r['after']['calls_not_in_ledger']) == (1, 1)


def test_a_long_session_that_kept_all_its_calls_has_lost_none(tmp_path, capsys):
    """Without outcomes only recent rows used to be loaded: its older calls are in the ledger all the same."""
    w = sides(tmp_path)
    w.tasks.clear()
    w.session('default', 'long', CHANGE - 29 * DAY)
    for t in (CHANGE - 29 * DAY + 1, CHANGE - DAY, CHANGE + DAY):
        w.call('default', 'long', t, 500)
    home = store(w.build().home)
    count_calls(home)
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved per recorded call (quality not checked)'
    assert [r[k]['calls_not_in_ledger'] for k in ('before', 'after', 'baseline_14d')] == [0, 0, 0]


def test_a_control_that_lost_calls_is_not_cleared(tmp_path, capsys):
    w = sides(tmp_path)
    w.session('helper', 'hw', CHANGE - 30 * DAY)
    w.call('helper', 'hw', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):  # the control fell too: its dear calls before the change show it
        for sid, t, units in ((f'cb{i}', CHANGE - DAY + i * 60, 1900), (f'ca{i}', CHANGE + DAY + i * 60, 100)):
            w.session('helper', sid, t - 1)
            w.call('helper', sid, t, units)
            w.call('helper', sid, t + 5, 100)
    home = store(w.build().home)
    count_calls(home, 'helper')
    assert verdict(home, capsys)['vs_same_length']['verdict'] == 'inconclusive (control moved similarly)'
    assert sql(home, 'DELETE FROM requests WHERE input_tokens = 1900', profile='helper') == 40
    assert verdict(home, capsys)['vs_same_length']['verdict'] == 'inconclusive (control may have moved similarly)'


def test_argparse_keeps_its_own_colours(capsys, monkeypatch):
    """Python 3.14 colours help and usage errors; only recorded text is escaped."""
    from tokenscope.cli import main
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.delenv('NO_COLOR', raising=False)
    for args in (['today', '--help'], ['today', '--no-such-option'], ['latency', '--percentile', '0']):
        with pytest.raises(SystemExit):
            main(args)
        got = capsys.readouterr()
        assert 'usage' in got.out + got.err and '\\u001b' not in got.out + got.err, args


# --- 11. fourth audit: which calls are missing, and where they could have run, is read from Hermes' record only ----------

def recorded(home, column, values, profile='default'):
    """Fill a column of state.db as Hermes does: {session id: value}."""
    with closing(sqlite3.connect((home if profile == 'default' else home / 'profiles' / profile) / 'state.db')) as db, db:
        if column not in [r[1] for r in db.execute('PRAGMA table_info(sessions)')]:
            db.execute(f'ALTER TABLE sessions ADD COLUMN {column}')
        db.executemany(f'UPDATE sessions SET {column} = ? WHERE id = ?', [(v, k) for k, v in values.items()])


def missing(r):
    return [r[k]['calls_not_in_ledger'] for k in ('before', 'after', 'baseline_14d')]


@pytest.mark.parametrize('messages, want', [(None, 'improved'), (0, 'improved'), (2, 'improved per recorded call (cost per accepted task unclear)')])
def test_a_child_that_was_opened_and_never_used_is_no_lost_evidence(tmp_path, capsys, messages, want):
    """None: no such child. Hermes does not count failed calls, so a child with messages and a count of 0 may have lost one."""
    w = sides(tmp_path)
    w.session('helper', 'hw', CHANGE - 30 * DAY)
    w.call('helper', 'hw', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t in ((f'cb{i}', CHANGE - DAY + i * 60), (f'ca{i}', CHANGE + DAY + i * 60)):
            w.session('helper', sid, t - 1)
            w.call('helper', sid, t, 500 + i % 7)
    w.session('helper', 'T', CHANGE + DAY)
    w.call('helper', 'T', CHANGE + DAY + 1, 500)
    w.task('T', True, 'T')
    if messages is not None:
        w.session('helper', 'kidT', CHANGE + DAY + 2, parent='T')
    home = store(w.build().home)
    count_calls(home), count_calls(home, 'helper')
    recorded(home, 'message_count', {'T': 2, 'kidT': messages}, 'helper')
    r = verdict(home, capsys)
    assert r['verdict'] == want
    assert r['quality']['skipped'] == {'not joined to the ledger' if messages else 'other profiles only': 1}


@pytest.mark.parametrize('early', [True, False])
def test_the_calls_that_survive_do_not_say_when_a_session_was_active(tmp_path, capsys, early):
    w, opened = sides(tmp_path), CHANGE - 2 * DAY - 3 * HOUR
    w.tasks.clear()
    for i in range(40):
        w.session('default', f'L{i}', opened + i)
        if early:
            w.call('default', f'L{i}', opened + i + 1, 1000)
        w.call('default', f'L{i}', CHANGE + HOUR + i, 5000)
    home = store(w.build().home)
    count_calls(home)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'L%' AND started_at > ?", CHANGE) == 40
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (some usage unknown)' and missing(r) == [40, 40, 40]
    recorded(home, 'last_activity_at', {f'L{i}': CHANGE + HOUR + i for i in range(40)})
    assert verdict(home, capsys)['verdict'] == 'inconclusive (some usage unknown)'
    # last used before the compared periods: their lost calls were not in them
    recorded(home, 'last_activity_at', {f'L{i}': opened + HOUR for i in range(40)})
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved per recorded call (quality not checked)' and missing(r) == [0, 0, 40]


def test_when_and_where_a_lost_call_may_have_run():
    row = lambda profile, sid, at: dict(profile=profile, session_id=sid, started_at=at, kind='main', outcome='success')
    entry = lambda **k: dict(dict(profile='default', started=1000, calls=2, parent=None, last=None), **k)
    slack, inf = outcomes.EARLY_S, float('inf')
    where = lambda entry, rows=(): outcomes.may_have_run({('default', 's'): 2}, rows, {'s': entry})[('default', 's')]
    assert where(entry()) == (2, 1000, inf, 'default')  # no recorded end
    assert where(entry(last=5000)) == (2, 1000, 5000 + slack, 'default')
    assert where(entry(last=5000), [row('default', 's', 90_000)]) == (2, 1000, 90_000 + slack, 'default')  # a stale record
    assert where(entry(started=None, last=5000)) == (2, -inf, 5000 + slack, 'default')
    assert where(entry(parent='p')) == (2, 1000, inf, None)  # a delegated child without any call: any profile's ledger
    assert where(entry(parent='p'), [row('default', 's', 1500)]) == (2, 1000, inf, 'default')
    lost = outcomes.may_have_run({('default', 's'): 2}, (), {'s': entry(last=5000)})
    inside = lambda a, b, profiles=('default',): ex._lost_in(lost, profiles, a, b)
    assert inside(5000 + slack, 9e9) == inside(0, 1001) == {('default', 's'): 2}
    assert inside(5000 + slack + 1, 9e9) == inside(0, 1000) == inside(0, 9e9, ('b',)) == {}


def control_world(tmp_path):
    """Unaffected profiles: `busy` fell like the change, `quiet` did not move."""
    w = sides(tmp_path)
    for profile, after, n in (('busy', 100, 3), ('quiet', 1000, 2)):
        w.session(profile, f'w{profile}', CHANGE - 30 * DAY)
        w.call(profile, f'w{profile}', CHANGE - 30 * DAY + 1, 10)
        for i in range(40):
            for sid, t, units in ((f'{profile}b{i}', CHANGE - DAY + i * 60, 1000), (f'{profile}a{i}', CHANGE + DAY + i * 60, after)):
                w.session(profile, sid, t - 1)
                for k in range(n):
                    w.call(profile, sid, t + k * 5, units + i % 7)
    home = store(w.build().home)
    for profile in ('default', 'busy', 'quiet'):
        count_calls(home, profile)
    return home


@pytest.mark.parametrize('gone', [90, 120, 240])
def test_the_control_does_not_change_when_it_loses_calls(tmp_path, capsys, gone):
    home = control_world(tmp_path)
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (control moved similarly)' and r['neutral_control']['profile'] == 'busy'
    part = f"SELECT event_id FROM requests WHERE session_id LIKE 'busy%' ORDER BY started_at LIMIT {gone}"
    assert sql(home, f'DELETE FROM requests WHERE event_id IN ({part})', profile='busy') == gone
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (control may have moved similarly)' and r['neutral_control']['profile'] == 'busy'
    assert r['vs_14d_baseline']['verdict'].startswith('inconclusive')


def test_a_control_that_did_not_move_still_clears_an_improvement(tmp_path, capsys):
    home = control_world(tmp_path)
    for f in (home / 'profiles' / 'busy').rglob('*.*'):
        if f.is_file():
            f.unlink()
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved' and r['neutral_control']['profile'] == 'quiet'


def colliding(tmp_path, collide, passed=None):
    """40 dear sessions after the change; `helper` logged calls under the same ids, which its state.db does not list."""
    w = sides(tmp_path)
    if passed is None:
        w.tasks.clear()
    w.session('helper', 'hw', CHANGE - 30 * DAY)
    w.call('helper', 'hw', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        w.session('default', f'd{i}', CHANGE + HOUR + i * 60 - 1)
        w.call('default', f'd{i}', CHANGE + HOUR + i * 60, 9000 if passed is None else 100)
        if collide:
            w.call('helper', f'd{i}', CHANGE + HOUR + i * 60 + 5, 50)
        if passed is not None:
            w.task(f'd{i}', passed, f'd{i}')
    home = store(w.build().home)
    count_calls(home)
    return home


@pytest.mark.parametrize('collide', [False, True])
def test_another_profiles_calls_under_the_same_id_do_not_stand_in_for_lost_ones(tmp_path, capsys, collide):
    home = colliding(tmp_path, collide)
    (home / 'p.json').write_text(json.dumps(dict(rules=[dict(when=dict(kind='main'), route_to='tiny')])))
    simulate = lambda: cli(capsys, 'route', 'simulate', home / 'p.json', '--home', home, '--profile', 'default', '--multipliers', '{"m": 1, "tiny": 0.5}', '--json')
    assert verdict(home, capsys)['verdict'] == 'worse' and simulate()['calls_not_in_ledger'] == 0
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'd%'") == 40
    r, d = verdict(home, capsys), simulate()
    assert r['verdict'] == 'inconclusive (some usage unknown)' and missing(r) == [0, 40, 0]
    assert (d['saving_established'], d['calls_not_in_ledger']) == (False, 40)


@pytest.mark.parametrize('collide', [False, True])
def test_another_profiles_calls_under_the_same_id_do_not_hide_a_rejected_task(tmp_path, capsys, collide):
    home = colliding(tmp_path, collide, passed=False)
    assert verdict(home, capsys)['quality']['status'] == ('unclear' if collide else 'regressed')
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'd%'") == 40
    q = verdict(home, capsys)['quality']
    assert q['status'] == 'unclear' and q['without_calls']['after'] + q['without_calls']['either'] == 40


def helper_became_dearer(tmp_path):
    w = sides(tmp_path)
    w.tasks.clear()
    for i in range(40):
        for sid, t, units in ((f'hb{i}', CHANGE - DAY + i * 60, 1000), (f'ha{i}', CHANGE + DAY + i * 60, 9000)):
            w.session('helper', sid, t - 1)
            w.call('helper', sid, t, units)
    home = store(w.build().home)
    x = json.loads((home / 'x.json').read_text())
    x['experiments'][0]['profiles'] = ['default', 'helper']
    (home / 'x.json').write_text(json.dumps(x))
    count_calls(home), count_calls(home, 'helper')
    recorded(home, 'last_activity_at', {f'h{side}{i}': t + i * 60 for side, t in (('b', CHANGE - DAY), ('a', CHANGE + DAY)) for i in range(40)}, 'helper')
    return home


def test_an_affected_profile_that_lost_every_call_is_not_left_out(tmp_path, capsys):
    home = helper_became_dearer(tmp_path)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert sql(home, 'DELETE FROM requests', profile='helper') == 80
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (some usage unknown)' and missing(r) == [40, 40, 40]
    assert not any('provider' in x for x in r['next']) and any('helper' in x for x in r['next'])


def test_the_digest_gives_no_verdict_with_an_unreadable_ledger(tmp_path, capsys):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('digest_script', Path(__file__).resolve().parents[1] / 'scripts' / 'tokenscope_digest.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home, out = helper_became_dearer(tmp_path / 'h'), tmp_path / 'out'
    out.mkdir()
    (out / 'experiments.json').write_text((home / 'x.json').read_text())
    digest = lambda: '\n'.join(mod.extra_sections(home, out, None, 7, NOW))
    assert 'verdict worse' in digest()
    d = home / 'profiles' / 'helper' / 'tokenscope'
    for f in d.iterdir():
        f.unlink()
    (d / 'ledger.sqlite3').write_bytes(b'not a database' * 100)
    assert 'verdict' not in digest() and 'helper could not be read' in digest() and 'count 0;' in digest()


@pytest.mark.parametrize('rejected, full', [(15, 'not checked'), (0, 'not checked')])
@pytest.mark.parametrize('deep', [False, True])
def test_one_lost_link_puts_every_task_of_that_delegation_tree_in_doubt(tmp_path, capsys, rejected, full, deep):
    """Outcome P names the session that delegated all the tasks after the change, so it shares its calls with each of them."""
    w = World(tmp_path)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    w.session('default', 'orch', CHANGE + DAY - 10)
    w.call('default', 'orch', CHANGE + DAY - 9, 100)
    for i in range(40):
        t = CHANGE + DAY + i * 60
        if deep:
            w.session('default', f'mid{i}', t - 2, parent='orch')
        for sid, t, units, parent in ((f'b{i}', CHANGE - DAY + i * 60, 1000, None), (f'a{i}', t, 100, f'mid{i}' if deep else 'orch')):
            w.session('default', sid, t - 1, parent=parent)
            w.call('default', sid, t, units + i % 7)
            w.task(sid, sid[0] == 'b' or i >= rejected, sid)
    w.task('P', True, 'orch')
    home = store(w.build().home)
    count_calls(home)
    q = verdict(home, capsys)['quality']
    assert q['status'] == full and q['shared_calls'] == 41
    path = home / 'tokenscope' / 'outcomes.jsonl'
    path.write_text(''.join(json.dumps(t) + '\n' for t in unlink([json.loads(x) for x in path.read_text().splitlines()], {'P'})))
    r = verdict(home, capsys)
    assert r['quality']['status'] == 'unclear' and r['verdict'] == 'improved per recorded call (quality unclear)'


def test_an_unlinked_outcome_doubts_one_independent_task_only(tmp_path, capsys):
    home = experiment(tmp_path, 15, 0, True)
    path = home / 'tokenscope' / 'outcomes.jsonl'
    with path.open('a') as f:
        f.write(json.dumps(dict(id='P', passed=True, recorded_at=NOW - 60)) + '\n')
    assert verdict(home, capsys)['quality']['status'] == 'regressed'


def test_links_and_transcript_calls_that_are_both_gone_do_not_make_a_task_cheaper(tmp_path, capsys):
    home, ten = store(sides(tmp_path).build().home), [f'b{i}' for i in range(10)]
    some = f"session_id IN ({','.join('?' * 10)})"
    path = home / 'tokenscope' / 'outcomes.jsonl'
    tasks = [json.loads(x) for x in path.read_text().splitlines()]
    tasks = unlink([dict(t, recorded_at=CHANGE - HOUR) if t['id'][0] == 'b' else t for t in tasks], ten)
    path.write_text(''.join(json.dumps(t) + '\n' for t in tasks))
    assert sql(home, f"UPDATE requests SET event_id = 'cc-' || event_id WHERE {some}", *ten) == 10
    assert verdict(home, capsys)['quality']['cost_per_accepted']['result'] == 'unclear'
    assert sql(home, f'DELETE FROM requests WHERE {some}', *ten) == 10
    r = verdict(home, capsys)
    assert r['quality']['cost_per_accepted']['result'] == 'unclear' and r['verdict'] == UNKNOWN


def test_calls_that_are_missing_are_not_reported_as_no_change(tmp_path, capsys):
    w = World(tmp_path)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t in ((f'b{i}', CHANGE - DAY + i * 60), (f'a{i}', CHANGE + DAY + i * 60)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, 1000 + i % 7)
            if sid[0] == 'a':
                w.call('default', sid, t + 5, 9000)
    home = store(w.build().home)
    count_calls(home)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert sql(home, 'DELETE FROM requests WHERE input_tokens = 9000') == 40
    r = verdict(home, capsys)
    assert r['verdict'] == 'inconclusive (some usage unknown)'
    assert r['vs_same_length']['note'] == '40 calls that Hermes counted are not in the ledger: no change can be shown or ruled out'
    assert not any('reverting' in x or 'provider' in x for x in r['next'])


def test_a_usage_error_cannot_send_terminal_escapes(capsys, monkeypatch):
    """The message goes past the escaping stream, because argparse's own colours do."""
    from tokenscope.cli import main
    monkeypatch.setenv('NO_COLOR', '1')
    evil = 'x\x1b[31mRED\x07\u202e\x9b'
    for args in (['today', f'--{evil}'], [evil], ['latency', '--percentile', evil]):
        with pytest.raises(SystemExit):
            main(args)
        got = capsys.readouterr()
        assert 'RED' in got.err and not {'\x1b', '\x07', '\x9b', '\u202e'} & set(got.err + got.out), args


# --- 12. fifth audit: what is missing on one side only, outcomes tied by time, and children listed by an unrecorded profile ----

def active_until_last_call(home, w, profile='default', lister=None):
    last = {}
    for p, sid, t, *_ in w.calls:
        if p == profile and sid:
            last[sid] = max(t, last.get(sid, 0))
    recorded(home, 'last_activity_at', last, lister or profile)


def finished(w, *others):
    home = store(w.build().home)
    for profile in ('default', *others):
        count_calls(home, profile)
        active_until_last_call(home, w, profile)
    return home


def warmed(home, *others):
    w = World(home)
    for profile in ('default', *others):
        w.session(profile, f'warm-{profile}', CHANGE - 30 * DAY)
        w.call(profile, f'warm-{profile}', CHANGE - 30 * DAY + 1, 10)
    return w


def pairs(w, n, before=1000, after=100, task=lambda sid, i: True, model=lambda sid, i: 'm'):
    for i in range(n):
        for sid, t, units in ((f'b{i}', CHANGE - DAY + i * 60, before), (f'a{i}', CHANGE + DAY + i * 60, after)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, units + i % 7, model(sid, i))
            if task(sid, i):
                w.task(sid, True, sid)


def from_transcripts(home, ids):
    some = f"session_id IN ({','.join('?' * len(ids))})"
    assert sql(home, f"UPDATE requests SET event_id = 'cc-' || event_id WHERE {some}", *ids) == len(ids)
    recorded(home, 'api_call_count', dict.fromkeys(ids, 0))


def affects(home, names):
    x = json.loads((home / 'x.json').read_text())
    x['experiments'][0]['profiles'] = names
    (home / 'x.json').write_text(json.dumps(x))


def edit_tasks(home, change):
    path = home / 'tokenscope' / 'outcomes.jsonl'
    path.write_text(''.join(json.dumps(change(json.loads(x))) + '\n' for x in path.read_text().splitlines()))


UNKNOWN = 'inconclusive (some usage unknown)'
NO_IDS = 'inconclusive (session ids missing)'


def test_lost_calls_before_the_change_do_not_hide_a_model_shift(tmp_path, capsys):
    other = lambda sid, i: 'x' if sid[0] == 'b' and i >= 40 else 'm'
    w = warmed(tmp_path)
    pairs(w, 50, task=lambda sid, i: other(sid, i) == 'm', model=other)
    home = finished(w)
    assert verdict(home, capsys)['verdict'] == 'inconclusive (model mix shifted)'
    assert sql(home, "DELETE FROM requests WHERE session_id IN ('b45', 'b46', 'b47', 'b48', 'b49')") == 5
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and missing(r) == [5, 0, 5]
    assert r['vs_14d_baseline']['verdict'] == UNKNOWN


def test_one_lost_call_before_the_change_withholds_improved(tmp_path, capsys):
    home = finished(sides(tmp_path))
    assert verdict(home, capsys)['verdict'] == 'improved'
    assert sql(home, "DELETE FROM requests WHERE session_id = 'b3'") == 1
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and missing(r) == [1, 0, 1]
    assert r['vs_same_length']['note'] == '1 call that Hermes counted is not in the ledger: the saving cannot be confirmed'


def test_lost_calls_before_the_change_do_not_hide_that_rebuilds_rose(tmp_path, capsys):
    w, led, last = warmed(tmp_path), Ledger(tmp_path), {}
    led.n = 50_000
    for i in range(40):
        for side, t in (('b', CHANGE - DAY + i * 60), ('a', CHANGE + DAY + i * 60)):
            sid, size = f'{side}{i}', 20_000 if side == 'b' else 2000
            w.session('default', sid, t - 1)
            w.task(sid, True, sid)
            led.ok(sid, t, usage(size))
            led.rows.append(('post_auxiliary_call', dict(api_request_id=f'c{sid}', session_id=sid, started_at=t + 5, ended_at=t + 6,
                                                         provider='p', model='m', aux_task='compression', usage=usage(100))))
            if side == 'b':
                led.ok(sid, t + 10, usage(size, read=19_000))
            led.ok(sid, t + 20, usage(size + i))
            last[sid] = t + 20
    led.write()
    home = store(w.build().home)
    count_calls(home)
    recorded(home, 'last_activity_at', last)
    r = verdict(home, capsys)
    assert r['verdict'] == 'no detectable change' and r['vs_same_length']['note'] == 'compression-after-rebuild share rose'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'b%' AND cached_input_tokens = 19000") == 40
    assert verdict(home, capsys)['verdict'] == UNKNOWN


@pytest.mark.parametrize('dearer', [False, True])
def test_lost_calls_do_not_hide_that_the_periods_were_recorded_differently(tmp_path, capsys, dearer):
    """The side that loses calls held 10% from transcripts, the other 30%."""
    w = warmed(tmp_path)
    pairs(w, 50, after=9000 if dearer else 100)
    home, (few, many) = finished(w), 'ab' if dearer else 'ba'
    from_transcripts(home, [f'{few}{i}' for i in range(5)] + [f'{many}{i}' for i in range(15)])
    assert verdict(home, capsys)['verdict'] == 'inconclusive (periods recorded differently)'
    assert sql(home, f"DELETE FROM requests WHERE session_id LIKE '{few}%' AND CAST(substr(session_id, 2) AS INTEGER) >= 30") == 20
    assert verdict(home, capsys)['verdict'] == UNKNOWN


def test_a_profile_seen_only_after_the_change_is_not_forgotten_with_its_calls(tmp_path, capsys):
    w = warmed(tmp_path, 'helper')
    pairs(w, 40, after=9000)
    for i in range(40):
        w.session('helper', f'h{i}', CHANGE + DAY + i * 60 - 1)
        w.call('helper', f'h{i}', CHANGE + DAY + i * 60, 9000)
    home = finished(w, 'helper')
    affects(home, ['default', 'helper'])
    assert verdict(home, capsys)['verdict'] == 'inconclusive (periods recorded differently)'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'h%'", profile='helper') == 40
    assert verdict(home, capsys)['verdict'] == UNKNOWN


def test_worse_survives_lost_calls_that_cannot_undo_it(tmp_path, capsys):
    w = warmed(tmp_path)
    pairs(w, 40, after=9000)
    home = finished(w)
    assert sql(home, "DELETE FROM requests WHERE session_id = 'a3'") == 1
    r = verdict(home, capsys)
    assert r['verdict'] == 'worse' and missing(r) == [0, 1, 0]


def orchestrated(home, side='a', rejected=0, calls=1, collide=False):
    """Every task of one side was delegated by the session that outcome P names: directly, or (collide) through sessions whose
    ids another profile's state.db lists too."""
    w = warmed(home, *(['helper'] if collide else []))
    began = CHANGE + (DAY if side == 'a' else -DAY) - 10
    w.session('default', 'orch', began)
    w.call('default', 'orch', began + 1, 100)
    for i in range(40):
        for sid, t, units in ((f'b{i}', CHANGE - DAY + i * 60, 1000), (f'a{i}', CHANGE + DAY + i * 60, 100)):
            parent = 'orch' if sid[0] == side else None
            if parent and collide:
                w.session('default', f'mid{i}', t - 3, parent='orch')
                w.call('default', f'mid{i}', t - 2, 5)
                w.session('helper', f'mid{i}', CHANGE - 5 * DAY)
                parent = f'mid{i}'
            w.session('default', sid, t - 1, parent=parent)
            for k in range(calls if sid[0] == 'a' else 1):
                w.call('default', sid, t + k, units + i % 7)
            w.task(sid, sid[0] == 'b' or i >= rejected, sid)
    w.task('P', True, 'orch')
    return finished(w, *(['helper'] if collide else []))


@pytest.mark.parametrize('rejected', [0, 15])
@pytest.mark.parametrize('side, tested', [('a', DAY - 10), ('a', DAY + 5 * HOUR), ('b', HOUR), ('b', DAY - 10)])
def test_an_outcome_tied_by_time_may_share_the_calls_of_a_whole_tree(tmp_path, capsys, rejected, side, tested):
    """P's own times say when it was tested, not which session it names."""
    home = orchestrated(tmp_path, side, rejected)
    edit_tasks(home, lambda t: dict(t, started_at=CHANGE + tested, ended_at=CHANGE + tested + 5) if t['id'] == 'P' else t)
    full = verdict(home, capsys)['quality']
    assert full['status'] == 'not checked' and full['shared_calls'] == 41
    edit_tasks(home, lambda t: unlink([t], {'P'})[0])
    r = verdict(home, capsys)
    assert r['quality']['status'] == 'unclear' and r['verdict'] == 'improved per recorded call (quality unclear)'
    assert 'name no session' in r['quality']['reason']


def test_an_outcome_tied_by_time_does_not_make_tasks_dearer(tmp_path, capsys):
    home = orchestrated(tmp_path, calls=20)
    edit_tasks(home, lambda t: dict(t, started_at=CHANGE + DAY - 10, ended_at=CHANGE + DAY - 5) if t['id'] == 'P' else t)
    assert verdict(home, capsys)['verdict'] == 'improved per recorded call (quality not checked)'
    edit_tasks(home, lambda t: unlink([t], {'P'})[0])
    r = verdict(home, capsys)
    assert r['quality']['cost_per_accepted']['result'] == 'unclear' and r['verdict'] == 'improved per recorded call (quality unclear)'


def test_a_delegation_tree_is_read_from_the_profile_that_made_the_calls(tmp_path, capsys):
    home = orchestrated(tmp_path, rejected=15, collide=True)
    assert verdict(home, capsys)['quality']['status'] == 'not checked'
    edit_tasks(home, lambda t: unlink([t], {'P'})[0])
    assert verdict(home, capsys)['quality']['status'] == 'unclear'


@pytest.mark.parametrize('rejected, want', [(15, 'regressed'), (0, 'held')])
def test_outcomes_tied_only_by_time_keep_their_verdict(tmp_path, capsys, rejected, want):
    """None of them can name a tree that others are seen in."""
    w = warmed(tmp_path)
    pairs(w, 40)
    home = finished(w)
    when = lambda t: CHANGE + (DAY if t['id'][0] == 'a' else -DAY) + int(t['id'][1:]) * 60
    edit_tasks(home, lambda t: dict(id=t['id'], passed=t['id'][0] == 'b' or int(t['id'][1:]) >= rejected, recorded_at=when(t) + 2,
                                    started_at=when(t) - 1, ended_at=when(t) + 1))
    q = verdict(home, capsys)['quality']
    assert q['after']['tied_by_time'] == 40 and q['status'] == want


def test_one_outcome_tied_by_time_doubts_one_independent_task_only(tmp_path, capsys):
    home = experiment(tmp_path, 15, 0, True)
    with (home / 'tokenscope' / 'outcomes.jsonl').open('a') as f:
        f.write(json.dumps(dict(id='P', passed=True, recorded_at=NOW - 60, started_at=CHANGE + DAY - 1, ended_at=CHANGE + DAY + 1)) + '\n')
    assert verdict(home, capsys)['quality']['status'] == 'regressed'


def boss(tmp_path, units):
    """`boss` has a state.db and no ledger; it lists 40 children that `default` logged after the change."""
    w = sides(tmp_path)
    w.tasks.clear()
    w.session('boss', 'B', CHANGE - 5 * DAY)
    for i in range(40):
        w.session('boss', f'k{i}', CHANGE + HOUR + i * 60 - 1, parent='B')
        w.call('default', f'k{i}', CHANGE + HOUR + i * 60, units)
    home = store(w.build().home)
    count_calls(home)
    recorded(home, 'api_call_count', {f'k{i}': 1 for i in range(40)}, 'boss')
    active_until_last_call(home, w)
    active_until_last_call(home, w, lister='boss')
    return home


POLICY = dict(rules=[dict(when=dict(kind='main'), route_to='tiny')])


def simulated(home, capsys, *args):
    (home / 'p.json').write_text(json.dumps(POLICY))
    return cli(capsys, 'route', 'simulate', home / 'p.json', '--home', home, '--multipliers', '{"m": 1, "tiny": 0.5}', '--json', *args)


def test_children_listed_by_a_profile_without_a_ledger_may_have_run_in_any(tmp_path, capsys):
    home = boss(tmp_path, 9000)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert simulated(home, capsys, '--profile', 'default')['saving_established'] is True
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'k%'") == 40
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and missing(r) == [0, 40, 0] and any('boss' in x for x in r['next'])
    for args in (('--profile', 'default'), ()):
        d = simulated(home, capsys, *args)
        assert (d['saving_established'], d['calls_not_in_ledger']) == (False, 40), args


def test_a_route_report_names_the_profiles_that_have_no_calls_in_the_ledger(tmp_path, capsys):
    """A ledger that lost every row looks like one that never recorded: the saving is said to be about the others only."""
    w = warmed(tmp_path, 'helper')
    pairs(w, 40)
    w.session('helper', 'h', CHANGE + DAY - 1)
    w.call('helper', 'h', CHANGE + DAY, 10)
    home = finished(w, 'helper')
    assert simulated(home, capsys)['profiles_not_recorded'] == []
    assert sql(home, 'DELETE FROM requests', profile='helper') == 2  # the older one is past the time that rows are kept
    d = simulated(home, capsys)
    assert d['profiles_not_recorded'] == ['helper'] and d['calls_not_in_ledger'] == 0
    assert simulated(home, capsys, '--profile', 'default')['profiles_not_recorded'] == []
    d = simulated(home, capsys, '--profile', 'default', '--profile', 'helper')  # named: the claim is about it
    assert (d['saving_established'], d['calls_not_in_ledger']) == (False, 1)
    said = text(capsys, 'route', 'simulate', home / 'p.json', '--home', home, '--multipliers', '{"m": 1, "tiny": 0.5}')
    assert 'no calls of helper are in the ledger' in said
    advise = ('route', 'recommend', '--home', home, '--multipliers', '{"m": 1, "tiny": 0.5}', '--quality-target', '0.5')
    for args, want in (((), ['helper']), (('--profile', 'default'), [])):
        d = cli(capsys, *advise, '--json', *args)
        assert d['profiles_not_recorded'] == want and any('no calls of helper' in x for x in d['caveats']) is bool(want)


def test_each_comparison_has_its_own_worst_control(tmp_path, capsys):
    """`busy` rose with the change but fell from its 14-day level; `other` fell with the change but not from that level."""
    w = warmed(tmp_path, 'busy', 'other')
    for p, old, b, a, n, k in (('default', 1000, 1000, 100, 40, 1), ('busy', 5000, 100, 1000, 200, 3), ('other', 10, 1000, 100, 1000, 2)):
        for tag, t0, units, many, each in (('o', CHANGE - 10 * DAY, old, n, 1), ('b', CHANGE - DAY, b, 40, k), ('a', CHANGE + DAY, a, 40, k)):
            for i in range(many):
                w.session(p, f'{p}{tag}{i}', t0 + i * 60 - 1)
                for j in range(each):
                    w.call(p, f'{p}{tag}{i}', t0 + i * 60 + j * 3, units + i % 7)
    home = finished(w, 'busy', 'other')
    assert verdict(home, capsys)['vs_14d_baseline']['verdict'] == 'inconclusive (control moved similarly)'
    part = "SELECT event_id FROM requests WHERE session_id LIKE 'busya%' ORDER BY started_at LIMIT 81"
    assert sql(home, f'DELETE FROM requests WHERE event_id IN ({part})', profile='busy') == 81
    r = verdict(home, capsys)
    assert not r['verdict'].startswith('improved') and not r['vs_14d_baseline']['verdict'].startswith('improved')


@pytest.mark.parametrize('last', [0, CHANGE - 20 * DAY], ids=['never', 'before_it_began'])
def test_a_session_cannot_have_ended_before_it_began(tmp_path, capsys, last):
    w = sides(tmp_path)
    w.tasks.clear()
    for i in range(40):
        w.session('default', f'd{i}', CHANGE + HOUR + i * 60 - 1)
        w.call('default', f'd{i}', CHANGE + HOUR + i * 60, 9000)
    home = store(w.build().home)
    count_calls(home)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'd%'") == 40
    recorded(home, 'last_activity_at', {f'd{i}': last for i in range(40)})
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and missing(r) == [0, 40, 0]


def main_row(profile, sid, at):
    return dict(profile=profile, session_id=sid, started_at=at, kind='main', outcome='success', event_id=f'{profile}-{sid}-{at}')


def listed(profile, **k):
    return dict(dict(profile=profile, started=1000, calls=1, messages=2, parent=None, last=None), **k)


def test_every_profile_that_may_have_been_the_busiest_is_a_control():
    a, b, inf = 100, 200, float('inf')
    rows = [main_row('x', 's', a), *(main_row('y', 's', t) for t in (110, 120)), *(main_row('z', 's', b) for _ in range(9)),
            *(main_row('hit', 's', 150) for _ in range(9))]
    controls = lambda lost: ex._controls(rows, lost, ['hit'], a, b)
    assert controls({}) == ['y']  # busiest from a up to b; z ran at b, `hit` is affected
    assert controls({('x', 'l'): (5, a, a, 'x')}) == controls({('x', 'l'): (5, 0, inf, 'x')}) == ['x', 'y']
    assert controls({('x', 'l'): (5, b, inf, 'x')}) == controls({('x', 'l'): (5, 0, a - 1, 'x')}) == ['y']  # outside the period
    assert controls({('hit', 'l'): (5, a, b, 'hit')}) == ['y']
    assert set(controls({('hit', 'l'): (5, a, b, None)})) == {'x', 'y', 'z'}  # a delegated child: any of them
    empty = lambda lost: dict(answered_calls=0, calls_not_in_ledger=lost)
    assert ex._control((empty(3), empty(0)), None, None) == ex._control((empty(0), empty(3)), None, None) == 'may have moved'
    assert ex._control((empty(0), empty(0)), None, None) == 'control insufficient; not checked'


def test_a_session_that_two_profiles_list_is_missing_only_what_was_used():
    entry = listed('B', parent='pb')
    meta = lambda other: {'s': listed(None), ('A', 's'): listed('A', parent='pa'), ('B', 's'): other}
    tree = lambda other: outcomes._tree([main_row('A', 's', 1500)], meta(other))[1]
    assert tree(entry) == {'s', 'pb'}
    assert tree(dict(entry, calls=0, messages=0)) == set()


def test_the_last_call_in_the_ledger_can_move_the_end_of_a_session():
    rows = [main_row('default', 's', 90_000), main_row('default', 's', 1500), main_row('default', 's', None)]
    lost = outcomes.may_have_run({('default', 's'): 2}, rows, {'s': listed('default', last=5000)})
    assert lost['default', 's'] == (2, 1000, 90_000 + outcomes.EARLY_S, 'default')


def test_a_session_as_old_as_the_record_is_covered_by_it():
    lost = lambda started: outcomes.lost_calls([main_row('A', 'w', 1000)], {'s': listed('A', started=started, calls=2)})
    assert lost(1000) == {('A', 's'): 2} and lost(999) == {}


def test_one_short_session_puts_its_whole_task_in_doubt():
    meta = {'p': listed('A', started=1100), 'c': listed('A', started=1200, calls=2, parent='p')}
    rows = [dict(main_row('A', sid, at), model='m') for sid, at in (('w', 1000), ('p', 1101), ('c', 1201))]
    task = dict(id='t', session_id='p', start=None, end=None, passed=True)
    joined = lambda calls: outcomes.join([task], rows, dict(meta, c=dict(meta['c'], calls=calls)))[0]
    assert (joined(1)['covered'], joined(1)['lost_session']) == (True, False)
    assert (joined(2)['covered'], joined(2)['lost_session']) == (False, True)


def test_only_after_the_change_does_the_start_of_the_record_put_a_task_in_doubt():
    task = dict(link='session', lost_session=False, covered=outcomes.MAYBE, began=None, passed=True)
    for after_change in (False, True):
        side = ex._Side(0, 10, (), after_change)
        side.add(task)
        assert (side.sure == []) is after_change


def test_what_two_profiles_agree_on_about_a_session_stays_known(tmp_path):
    w = World(tmp_path)
    for profile, parent in (('default', 'one'), ('helper', 'two')):
        w.session(profile, 's', 5000, parent=parent)
    m = sources.load_sessions(w.build().home)
    assert (m['s']['started'], m['s']['parent'], m['s']['profile']) == (5000, None, None)
    assert m['helper', 's']['parent'] == 'two' and m['default', 's']['parent'] == 'one'


# --- 13. sixth round: evidence that names no owner supports no claim, instead of a model of where it belongs -------------

def run_of_calls(w, profile, sid, t, units, n=1, parent=None, task=None):
    w.session(profile, sid, t - 1, parent=parent)
    for k in range(n):
        w.call(profile, sid, t + k, units + k % 3)
    if task is not None:
        w.task(sid, task, sid)


def lose_link(home, name='P'):
    edit_tasks(home, lambda t: unlink([t], {name})[0])


@pytest.mark.parametrize('timed', [True, False])
@pytest.mark.parametrize('side', ['b', 'a'])
def test_a_lost_link_gives_no_cost_verdict_however_many_other_tasks_there_are(tmp_path, capsys, side, timed):
    """`orch`, which P names, delegated 20 of the 40 tasks of one side."""
    w, began = warmed(tmp_path), CHANGE + (DAY if side == 'a' else -DAY)
    run_of_calls(w, 'default', 'orch', began - 9, 100)
    for i in range(40):
        kid, b, a = i < 20, CHANGE - DAY + i * 200, CHANGE + DAY + i * 200
        many = (5 if kid else 1, 15) if side == 'b' else (1, 60 if kid else 1)
        for sid, t, units, n in ((f'b{i}', b, 1000 + i % 7, many[0]), (f'a{i}', a, 100 + i % 7, many[1])):
            run_of_calls(w, 'default', sid, t, units, n, 'orch' if kid and sid[0] == side else None, True)
    w.task('P', True, 'orch')
    home = finished(w)
    if timed:
        edit_tasks(home, lambda t: dict(t, started_at=began - 10, ended_at=began - 5) if t['id'] == 'P' else t)
    assert verdict(home, capsys)['quality']['cost_per_accepted']['result'] == 'unclear'
    lose_link(home)
    r = verdict(home, capsys)
    assert r['quality']['cost_per_accepted']['result'] == 'unclear' and r['verdict'].startswith('improved per recorded call (')


@pytest.mark.parametrize('rejected', [15, 0])
@pytest.mark.parametrize('timed', [True, False])
def test_outcomes_tied_by_time_inside_one_session_give_no_quality_verdict(tmp_path, capsys, rejected, timed):
    """All 40 tests after the change ran inside session X, which P names."""
    w = warmed(tmp_path)
    w.session('default', 'X', CHANGE + DAY - 1)
    for i in range(40):
        run_of_calls(w, 'default', f'b{i}', CHANGE - DAY + i * 60, 1000 + i % 7)
        run_of_calls(w, 'default', f'c{i}', CHANGE + HOUR + i * 60, 100 + i % 7)
        w.call('default', 'X', CHANGE + DAY + i * 60, 100 + i % 7)
        w.task(f'b{i}', True, None)
        w.task(f'x{i}', i >= rejected, None)
    w.task('P', True, 'X')
    home = finished(w)

    def times(t):
        at = CHANGE + (-DAY if t['id'][0] == 'b' else DAY) + int(t['id'][1:] or 0) * 60
        return dict(t, started_at=at - 1, ended_at=at + 1) if timed or t['id'] != 'P' else t
    edit_tasks(home, times)
    assert verdict(home, capsys)['quality']['status'] == 'not checked'
    lose_link(home)
    r = verdict(home, capsys)
    assert r['quality']['status'] in ('unclear', 'not checked') and r['verdict'].startswith('improved per recorded call (quality ')


@pytest.mark.parametrize('how', ['calls', 'ids'])
@pytest.mark.parametrize('kids', [1, 3])
def test_a_lost_child_that_a_new_profile_may_have_logged_gives_no_worse(tmp_path, capsys, how, kids):
    """`helper` is affected too and was first used after the change, by children that `default` lists."""
    w = warmed(tmp_path)
    pairs(w, 40, after=9000, task=lambda sid, i: False)
    for i in range(kids):
        t = CHANGE + DAY + 9000 + i * 60
        w.session('default', f'k{i}', t - 1, parent='a1')
        w.call('helper', f'k{i}', t, 9000)
    w.session('helper', 'hw', CHANGE - 5 * DAY)
    home = store(w.build().home)
    count_calls(home)
    recorded(home, 'api_call_count', {f'k{i}': 1 for i in range(kids)})
    affects(home, ['default', 'helper'])
    assert verdict(home, capsys)['verdict'] == 'inconclusive (periods recorded differently)'
    assert sql(home, LOSE_PARENT[how].replace("'r%'", "'k%'"), profile='helper') == kids
    assert verdict(home, capsys)['verdict'].startswith('inconclusive')


@pytest.mark.parametrize('rejected', [15, 0])
def test_lost_calls_between_a_task_and_its_children_do_not_make_them_independent(tmp_path, capsys, rejected):
    """P names the top of the tree and keeps its link; the sessions between it and the tasks lose their calls."""
    home = orchestrated(tmp_path, rejected=rejected, collide=True)
    assert verdict(home, capsys)['quality']['status'] == 'not checked'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'mid%'") == 40
    assert verdict(home, capsys)['quality']['status'] in ('not checked', 'unclear')


def test_a_late_row_of_the_listing_profile_does_not_hide_lost_children(tmp_path, capsys):
    home = boss(tmp_path, 9000)
    late = Ledger(home, 'boss')
    late.n = 70_000
    late.ok('late', CHANGE + 1.5 * DAY, usage(10))
    late.write()
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert simulated(home, capsys, '--profile', 'default')['saving_established'] is True
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'k%'") == 40
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and missing(r) == [0, 40, 0]
    for args in (('--profile', 'default'), ()):
        d = simulated(home, capsys, *args)
        assert (d['saving_established'], d['calls_not_in_ledger']) == (False, 40), args


def test_children_from_before_any_hook_recorded_are_not_lost():
    """Transcripts are imported with their old dates: they do not show that TokenScope recorded Hermes then."""
    transcript = dict(main_row('agent:codex', 'c', 100), event_id='cx-1')
    meta = {'kid': listed('default', started=500, parent='p')}
    assert outcomes.lost_calls([transcript, main_row('default', 'w', 1000)], meta) == {}
    assert outcomes.lost_calls([transcript, main_row('helper', 'w', 400), main_row('default', 'w', 1000)], meta) == {('default', 'kid'): 1}
    assert outcomes.lost_calls([transcript], meta) == {}


HIDE = 'input_tokens = NULL, output_tokens = NULL, cached_input_tokens = NULL, cache_write_tokens = NULL'


@pytest.mark.parametrize('dear, full', [(90_000, 'worse'), (1000, 'no detectable change')])
def test_unknown_usage_is_not_reported_as_no_change(tmp_path, capsys, dear, full):
    w = warmed(tmp_path)
    for i in range(40):
        run_of_calls(w, 'default', f'b{i}', CHANGE - DAY + i * 60, 1000 + i % 7)
        run_of_calls(w, 'default', f'a{i}', CHANGE + DAY + i * 60, dear + i % 7 if i % 2 else 1000 + i % 7)
    home = finished(w)
    assert verdict(home, capsys)['verdict'] == full
    assert sql(home, f"UPDATE requests SET {HIDE} WHERE session_id LIKE 'a%' AND substr(session_id, -1) IN ('1', '3', '5', '7', '9')") == 20
    r = verdict(home, capsys)
    assert r['verdict'] == UNKNOWN and 'no change can be shown or ruled out' in r['vs_same_length']['note']


@pytest.mark.parametrize('counted', [True, False])
@pytest.mark.parametrize('dear_side', ['a', 'b'])
@pytest.mark.parametrize('heavy', [1, 2, 6])
def test_calls_without_a_session_id_do_not_make_a_verdict_surer(tmp_path, capsys, counted, dear_side, heavy):
    """Few heavy sessions decide the difference: read as calls of their own they look like many independent ones."""
    w = warmed(tmp_path)
    for i in range(60):
        for side, t in (('b', CHANGE - DAY + i * 60), ('a', CHANGE + DAY + i * 60)):
            run_of_calls(w, 'default', f'{side}{i}', t, 9000 if side == dear_side and i < heavy else 1000 + i % 7, 20)
    home = finished(w)
    if not counted:
        recorded(home, 'api_call_count', {f'{side}{i}': None for side in 'ab' for i in range(60)})
    full = verdict(home, capsys)['verdict']
    assert full == ('no detectable change' if heavy < 6 else 'worse' if dear_side == 'a' else 'improved per recorded call (quality not checked)')
    assert sql(home, f"UPDATE requests SET session_id = NULL WHERE session_id LIKE '{dear_side}%' AND CAST(substr(session_id, 2) AS INTEGER) < 20") == 400
    assert verdict(home, capsys)['verdict'] == (UNKNOWN if counted else NO_IDS)


@pytest.mark.parametrize('counted', [True, False])
def test_a_control_whose_calls_lost_their_session_is_not_cleared(tmp_path, capsys, counted):
    home = control_world(tmp_path)
    if not counted:
        recorded(home, 'api_call_count', {f'busy{side}{i}': None for side in 'ab' for i in range(40)}, 'busy')
    assert verdict(home, capsys)['verdict'] == 'inconclusive (control moved similarly)'
    assert sql(home, "UPDATE requests SET session_id = NULL WHERE session_id LIKE 'busyb%' AND length(session_id) = 6", profile='busy') == 30
    assert verdict(home, capsys)['verdict'] == 'inconclusive (control may have moved similarly)'


# --- 14. calls without a session id: no way of grouping them may make or hide a claim ----------------------------------


def grouped(home, before, after, control=None):
    """Each side is a list of sessions, each a list of call sizes (b0.., a0..). Hermes has no count of their calls."""
    w = warmed(home)
    for profile, pre, sizes in (('default', '', (before, after)), ('ctl', 'c', control or ((), ()))):
        for side, began, sessions in zip('ba', (CHANGE - DAY, CHANGE + DAY), sizes):
            for i, calls in enumerate(sessions):
                w.session(profile, f'{pre}{side}{i}', began + i * 60 - 1)
                for k, units in enumerate(calls):
                    w.call(profile, f'{pre}{side}{i}', began + i * 60 + k, units)
    return store(w.build().home)


def erase_ids(home, side, first, where='1', profile='default'):
    return sql(home, f"UPDATE requests SET session_id = NULL WHERE session_id LIKE '{side}%' AND {where} "
                     f'AND CAST(substr(session_id, {len(side) + 1}) AS INTEGER) >= ?', first, profile=profile)


UNEVEN = [[1000]] * 30 + [[100], [1900]] * 15  # the last 30 cancel out in a sum


@pytest.mark.parametrize('after', [890, 1100])
def test_opposite_calls_without_a_session_id_do_not_cancel_out(tmp_path, capsys, after):
    home = grouped(tmp_path, UNEVEN, [[after]] * 60)
    assert verdict(home, capsys)['verdict'] == 'no detectable change'
    assert erase_ids(home, 'b', 30) == 30
    r = verdict(home, capsys)
    assert r['verdict'] == NO_IDS and 'usage' not in r['vs_same_length']['note']


def test_opposite_calls_without_a_session_id_do_not_clear_a_control(tmp_path, capsys):
    home = grouped(tmp_path, [[1000]] * 40, [[890]] * 40, (UNEVEN, [[1000]] * 60))
    assert verdict(home, capsys)['verdict'] == 'inconclusive (control moved similarly)'
    assert erase_ids(home, 'cb', 30, profile='ctl') == 30
    assert verdict(home, capsys)['verdict'] == 'inconclusive (control may have moved similarly)'


def test_lost_session_ids_that_hide_a_rise_do_not_read_as_no_change(tmp_path, capsys):
    """Every session has a small and a large call, so the rise shows only while both are known to be of one session."""
    home = grouped(tmp_path, [[100, 10_000]] * 60, [[103, 10_300]] * 60)
    assert verdict(home, capsys)['verdict'] == 'worse'
    assert sum(erase_ids(home, side, 40, 'input_tokens >= 10000') for side in 'ab') == 40
    assert verdict(home, capsys)['verdict'] == NO_IDS


@pytest.mark.parametrize('n, want', [(0, 'improved per recorded call (quality not checked)'), (1, NO_IDS), (400, NO_IDS)])
def test_one_sdk_call_without_a_session_withholds_the_claim_and_says_why(tmp_path, capsys, n, want):
    w = warmed(tmp_path)
    for side, began, units in (('b', CHANGE - DAY, 1000), ('a', CHANGE + DAY, 500)):
        for i in range(40):
            run_of_calls(w, 'default', f'{side}{i}', began + i * 60, units + i * 10)
        for i in range(n):
            w.call('default', None, began + i * 20 + 7, units * (3 if i % 2 else 1))
    home = finished(w)
    assert verdict(home, capsys)['verdict'] == want
    if want == NO_IDS:
        out = text(capsys, 'experiment', '--store', home / 'x.json', '--home', home, 'report', 'e')
        assert 'name no session' in out and 'provider' not in out.split('NEXT')[1]


def test_no_claim_about_cost_while_a_main_call_names_no_session():
    """In random worlds: ids erased, usage blanked or both."""
    claims = ('improved', 'worse', 'no detectable')
    seen = 0
    for seed in range(120):
        rng = random.Random(seed)
        spread, factor = rng.choice((0.0, 0.2, 1.0)), rng.choice((0.5, 1, 1.5))
        sides = []
        for f in (1, factor):
            rows = []
            for i in range(rng.randint(30, 45)):
                v = 1000 * f * rng.lognormvariate(0, spread) * (30 if rng.random() < 0.02 else 1)
                gone = rng.random() < 0.1
                rows.append(dict(profile='p', session_id=f's{i}', kind='main', outcome='success', started_at=1000.0 + i, ended_at=1001.0 + i,
                                 model='m', aux_task=None, input_tokens=None if gone else round(v), output_tokens=None if gone else 0,
                                 cached_input_tokens=None if gone else 0, cache_write_tokens=None if gone else 0))
            sides.append(rows)
        side = rng.choice(sides)
        for r in rng.sample(side, rng.choice((1, 2, len(side) // 2))):
            r['session_id'] = None
        before, after = (ex.window_metrics(r, {}, {}, 0, 10_000) for r in sides)
        got = ex.compare(before, after)['verdict']
        assert not got.startswith(claims), (seed, got)
        seen += got == NO_IDS
    assert seen >= 60


@pytest.mark.parametrize('before, after, hidden', [
    ([[1000]] * 60 + [[30_000]], [[800]] * 60, 'b60'),  # improved
    ([[1000]] * 60, [[1200]] * 60 + [[30_000]], 'a60')])  # worse
def test_hiding_one_dear_sessions_usage_creates_no_claim_beside_a_call_without_an_id(tmp_path, capsys, before, after, hidden):
    home = grouped(tmp_path, before, after)
    led = Ledger(home)
    led.n = 500_000
    led.ok(None, CHANGE - DAY + 30, usage(1000))
    led.write()
    assert verdict(home, capsys)['verdict'] == NO_IDS
    assert sql(home, 'UPDATE requests SET input_tokens = NULL, output_tokens = NULL, cached_input_tokens = NULL, cache_write_tokens = NULL '
                     'WHERE session_id = ?', hidden) == 1
    assert not verdict(home, capsys)['verdict'].startswith(('improved', 'worse', 'no detectable'))


def test_auxiliary_calls_without_an_id_do_not_silence_a_cost_claim(tmp_path, capsys):
    """Titles and compressions never have one, also when they are a large share of the use."""
    w = warmed(tmp_path)
    for side, began, units in (('b', CHANGE - DAY, 10_000), ('a', CHANGE + DAY, 7000)):
        for i in range(40):
            run_of_calls(w, 'default', f'{side}{i}', began + i * 600, units + i * 10, 10)
            w.call('default', None, began + i * 600 + 20, units * 2, kind='auxiliary')
    assert verdict(finished(w), capsys)['verdict'] == 'improved per recorded call (quality not checked)'


@pytest.mark.parametrize('rejected, status', [(50, 'regressed'), (0, 'held')])
def test_titles_without_an_id_do_not_make_timed_outcomes_share(tmp_path, capsys, rejected, status):
    w = warmed(tmp_path)
    for side, began, units in (('b', CHANGE - DAY, 1000), ('a', CHANGE + DAY, 500)):
        for i in range(100):
            run_of_calls(w, 'default', f'{side}{i}', began + i * 60, units + i % 9, 2)
            w.task(f'{side}{i}', side == 'b' or i >= rejected, None)
            w.call('default', None, began + i * 60 + 3, 10, kind='auxiliary')
    home = finished(w)

    def times(t):
        at = CHANGE + (-DAY if t['id'][0] == 'b' else DAY) + int(t['id'][1:]) * 60
        return dict(t, started_at=at - 1, ended_at=at + 5)
    edit_tasks(home, times)
    q = verdict(home, capsys)['quality']
    assert q['status'] == status and q['shared_calls'] == 0


@pytest.mark.parametrize('known', ['another profile lists the id', 'an early call is left'])
@pytest.mark.parametrize('rejected', [15, 0])
def test_a_session_that_lost_calls_is_gone_although_some_row_has_its_id(tmp_path, capsys, rejected, known):
    """Hermes has no count of X's calls; it saw X active long after the last row that is left."""
    w = warmed(tmp_path, 'oth')
    early = known == 'an early call is left'
    opened = CHANGE - 3 * DAY if early else CHANGE + DAY - 1
    w.session('default', 'X', opened)
    if early:
        w.call('default', 'X', opened + 1, 100)
    else:
        w.session('oth', 'X', CHANGE - 5 * DAY)
        w.call('oth', 'X', CHANGE - 5 * DAY + 1, 100)
    for i in range(40):
        run_of_calls(w, 'default', f'b{i}', CHANGE - DAY + i * 60, 1000 + i % 7)
        run_of_calls(w, 'default', f'c{i}', CHANGE + DAY + i * 60, 100 + i % 7)
        w.call('default', 'X', CHANGE + DAY + i * 60, 100 + i % 7)
        w.task(f'b{i}', True, None)
        w.task(f'x{i}', i >= rejected, None)
    home = store(w.build().home)
    recorded(home, 'last_activity_at', {'X': CHANGE + DAY + 39 * 60})

    def times(t):
        at = CHANGE + (-DAY if t['id'][0] == 'b' else DAY) + int(t['id'][1:]) * 60
        return dict(t, started_at=at - 1, ended_at=at + 1)
    edit_tasks(home, times)
    assert sql(home, "DELETE FROM requests WHERE session_id = 'X' AND started_at > ?", CHANGE) == 40
    r = verdict(home, capsys)
    assert r['quality']['status'] in ('unclear', 'not checked') and 'regressed' not in r['verdict']


@pytest.mark.parametrize('how', ['UPDATE requests SET session_id = NULL', 'DELETE FROM requests'])
@pytest.mark.parametrize('named', [True, False])
@pytest.mark.parametrize('rejected', [15, 0])
def test_outcomes_tied_by_time_to_a_session_that_is_gone_give_no_quality_verdict(tmp_path, capsys, rejected, named, how):
    """40 tests ran inside session X, while other sessions ran in the same minutes."""
    w = warmed(tmp_path)
    w.session('default', 'X', CHANGE + DAY - 1)
    for i in range(40):
        run_of_calls(w, 'default', f'b{i}', CHANGE - DAY + i * 60, 1000 + i % 7)
        run_of_calls(w, 'default', f'c{i}', CHANGE + DAY + i * 60, 100 + i % 7)
        w.call('default', 'X', CHANGE + DAY + i * 60, 100 + i % 7)
        w.task(f'b{i}', True, None)
        w.task(f'x{i}', i >= rejected, None)
    if named:
        w.task('P', True, 'X')
    home = store(w.build().home)

    def times(t):
        at = CHANGE + (-DAY if t['id'][0] == 'b' else DAY) + int(t['id'][1:] or 0) * 60
        return dict(t, started_at=at - 1, ended_at=at + 1) if t['id'] != 'P' else t
    edit_tasks(home, times)
    assert verdict(home, capsys)['quality']['status'] in ('unclear', 'not checked')
    assert sql(home, f"{how} WHERE session_id = 'X'") == 40
    r = verdict(home, capsys)
    assert r['quality']['status'] in ('unclear', 'not checked') and 'regressed' not in r['verdict']


def test_a_rebuild_whose_call_lost_its_session_id_is_not_taken_for_none(tmp_path, capsys):
    """20 of 40 compressions after the change were followed by a rebuild; those 20 calls lose their ids."""
    w = warmed(tmp_path)
    for i in range(40):
        for sid, t, units in ((f'b{i}', CHANGE - DAY + i * 60, 10_000), (f'a{i}', CHANGE + DAY + i * 60, 1000)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, units)
            w.call('default', sid, t + 20, units)
    home = store(w.build().home)
    led = Ledger(home)
    for i in range(40):
        for sid, t in ((f'b{i}', CHANGE - DAY + i * 60 + 10), (f'a{i}', CHANGE + DAY + i * 60 + 10)):
            led.rows.append(('post_auxiliary_call', dict(api_request_id=f'q{sid}', session_id=sid, started_at=t, ended_at=t + 1, provider='p',
                                                         model='m', aux_task='compression', task='compression', usage=usage(10))))
    led.write()
    rebuilt = "session_id LIKE 'a%' AND CAST(substr(session_id, 2) AS INTEGER) < 20 AND kind = 'main'"
    sql(home, "UPDATE requests SET cached_input_tokens = input_tokens - 10 WHERE kind = 'main'")
    assert sql(home, f'UPDATE requests SET input_tokens = 200, cached_input_tokens = 0 WHERE {rebuilt}') == 40
    r = verdict(home, capsys)
    assert not r['verdict'].startswith('improved') and r['after']['compression_rebuild_share'] == 0.5
    assert sql(home, f'UPDATE requests SET session_id = NULL WHERE {rebuilt} AND CAST(started_at - ? AS INTEGER) % 60 >= 15', CHANGE + DAY) == 20
    r = verdict(home, capsys)
    assert not r['verdict'].startswith('improved') and r['after']['compression_unreported'] == 20


# --- 15. lost records that turned an inconclusive experiment into an improved one (#279) ---------------------------------

MAY_HAVE_MOVED = 'inconclusive (control may have moved similarly)'
BUSY = {'its calls': lambda home: sql(home, 'DELETE FROM requests', profile='busy'),
        'its ledger': lambda home: (home / 'profiles' / 'busy' / 'tokenscope' / 'ledger.sqlite3').unlink()}


@pytest.mark.parametrize('args', [(), ('--control', 'busy')], ids=['chosen', 'named'])
@pytest.mark.parametrize('counted', [True, False])
@pytest.mark.parametrize('gone', BUSY)
def test_a_control_that_lost_every_call_is_not_replaced_by_the_next_one(tmp_path, capsys, gone, counted, args):
    home = control_world(tmp_path)
    if not counted:
        recorded(home, 'api_call_count', {f'busy{side}{i}': None for side in 'ab' for i in range(40)}, 'busy')
    report = lambda *args: cli(capsys, 'experiment', '--store', home / 'x.json', '--home', home, 'report', 'e', '--json', *args)
    assert report(*args)['verdict'] == 'inconclusive (control moved similarly)'
    BUSY[gone](home)
    r = report(*args)
    assert r['verdict'] == MAY_HAVE_MOVED and r['neutral_control']['profile'] == 'busy'
    assert 'calls of the control are not in the ledger' in r['vs_same_length']['note']
    assert report('--control', 'quiet')['verdict'] == 'improved'  # recorded in full, and named by the user


def test_a_profile_without_a_ledger_that_was_less_busy_is_not_the_control(tmp_path, capsys):
    home = control_world(tmp_path)
    assert sql(home, "DELETE FROM sessions WHERE id NOT IN ('busya1', 'busyb1')", profile='busy', file='state.db') == 79
    BUSY['its ledger'](home)
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved' and r['neutral_control']['profile'] == 'quiet'


def test_the_control_named_at_the_start_is_missed_when_it_vanishes(tmp_path, capsys):
    """Its ledger and its state.db are both gone: only the experiment still knows that it was there."""
    home = control_world(tmp_path)
    ex.start(home / 'x.json', 'noted', 'target_ratio', 'now', None, '', home, now=CHANGE, decide='2d')
    was = ex.find(home / 'x.json', 'noted')['control_at_start']
    assert was['profile'] == 'busy' and CHANGE - DAY < was['last_call_at'] < CHANGE
    said = lambda name: cli(capsys, 'experiment', '--store', home / 'x.json', '--home', home, 'report', name, '--json')
    assert said('noted')['verdict'] == 'inconclusive (control moved similarly)'
    for f in (home / 'profiles' / 'busy').rglob('*.*'):
        if f.is_file():
            f.unlink()
    r = said('noted')
    assert r['verdict'] == MAY_HAVE_MOVED and r['neutral_control']['profile'] == 'busy'
    # one that was not active in the compared period is no control of it, and an older record names none
    exps = ex.load(home / 'x.json')
    exps[1]['control_at_start']['last_call_at'] = CHANGE - 10 * DAY
    ex.save(home / 'x.json', exps)
    assert said('noted')['verdict'] == said('e')['verdict'] == 'improved'


def test_an_experiment_without_another_profile_records_no_control(tmp_path):
    home = finished(sides(tmp_path))
    assert ex.start(home / 'x.json', 'alone', 'target_ratio', 'now', None, '', home, now=CHANGE)['control_at_start'] is None


def used_by_two(home, n, counted, lister='default'):
    """15 rejected tasks of `helper`, each with a child whose id the ledgers of both profiles use."""
    w = warmed(home, 'helper')
    pairs(w, 40)
    for i in range(15):
        t = CHANGE + DAY + 5000 + i * 60
        w.session('helper', f't{i}', t - 1)
        w.call('helper', f't{i}', t, 100)
        w.session(lister, f'kid{i}', t + 2, parent=f't{i}')
        for k in range(n):
            w.call('default', f'kid{i}', t + 3 + k, 100)
        w.call('helper', f'kid{i}', t + 9, 100)
        w.task(f't{i}', False, f't{i}')
    home = store(w.build().home)
    if counted:
        count_calls(home), count_calls(home, 'helper')
    return home


@pytest.mark.parametrize('counted', [True, False])
@pytest.mark.parametrize('n', [1, 2])
def test_an_id_of_two_ledgers_stays_in_doubt_when_one_of_them_loses_its_calls(tmp_path, capsys, n, counted):
    home = used_by_two(tmp_path, n, counted)
    assert verdict(home, capsys)['verdict'] == 'rejected (quality regressed)'
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'kid%'") == 15 * n
    r = verdict(home, capsys)
    lost = r['quality']['without_calls']
    assert r['quality']['status'] == 'unclear' and lost['either'] + lost['after'] == 15
    assert 'recorded call' in r['verdict'] or r['verdict'] == UNKNOWN


def uncounted(home, kind):
    """Each session after the change made a cheaper call, and a dear one that Hermes did not count."""
    w = warmed(home)
    pairs(w, 40, 1000, 500)
    for i in range(40):
        w.call('default', f'b{i}', CHANGE - DAY + i * 60 + 9, 100, kind=kind)
        w.call('default', f'a{i}', CHANGE + DAY + i * 60 + 9, 1600, kind=kind)
    return store(w.build().home)


SUMMED = {'an id that only the other profile lists': (lambda home: used_by_two(home, 1, True, 'helper'), "session_id LIKE 'kid%'"),
          'auxiliary calls': (lambda home: uncounted(home, 'auxiliary'), "kind = 'auxiliary'"),
          'all but one call of each session': (lambda home: uncounted(home, 'main'), 'input_tokens = 1600')}


@pytest.mark.parametrize('what', SUMMED)
def test_lost_calls_that_leave_no_trace_in_state_db_are_missed_by_the_daily_history(tmp_path, capsys, what):
    build, where = SUMMED[what]
    home = build(tmp_path)
    assert not verdict(home, capsys)['verdict'].startswith('improved')
    text(capsys, 'history', 'update', '--home', home)
    assert sql(home, f'DELETE FROM requests WHERE {where}') >= 15
    assert verdict(home, capsys)['verdict'].startswith('inconclusive (calls no longer stored)')


@pytest.mark.parametrize('gone', ["kind = 'auxiliary'", 'input_tokens = 3000'], ids=['auxiliary calls', 'all but one call of each session'])
def test_a_verdict_says_that_it_is_about_the_recorded_calls(tmp_path, capsys, gone):
    """Nothing is left that shows the loss (docs/measurement.md, Claims): the report promises no more than it knows."""
    w, kind = warmed(tmp_path), 'auxiliary' if 'kind' in gone else 'main'
    pairs(w, 40, 1000, 500, task=lambda sid, i: False)
    for i in range(40):
        w.call('default', f'a{i}', CHANGE + DAY + i * 60 + 9, 3000, kind=kind)
    home = store(w.build().home)
    assert not verdict(home, capsys)['verdict'].startswith('improved')
    assert sql(home, f'DELETE FROM requests WHERE {gone}') == 40
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved per recorded call (quality not checked)' and r['about'] == ex.ABOUT
    assert f'verdict about {ex.ABOUT}' in text(capsys, 'experiment', '--store', home / 'x.json', '--home', home, 'report', 'e')


@pytest.mark.parametrize('calls', [None, 0])
def test_a_session_that_was_never_counted_and_has_no_calls_withholds_a_saving(tmp_path, capsys, calls):
    """A count of 0 is Hermes saying that nothing was answered: someone opened the session and typed."""
    w = warmed(tmp_path)
    pairs(w, 40, 1000, 500, task=lambda sid, i: False)
    for i in range(40):
        w.session('default', f'd{i}', CHANGE + HOUR + i * 60)
        w.call('default', f'd{i}', CHANGE + HOUR + i * 60 + 1, 1600)
    home = store(w.build().home)
    assert verdict(home, capsys)['verdict'] == 'no detectable change'
    recorded(home, 'message_count', {f'd{i}': 1 for i in range(40)})
    recorded(home, 'api_call_count', {f'd{i}': calls for i in range(40)})
    assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'd%'") == 40
    assert verdict(home, capsys)['verdict'] == (UNKNOWN if calls is None else 'improved per recorded call (quality not checked)')


def aux_row(sid, kind, t, units):
    return dict(main_row('p', sid, float(t)), kind=kind, ended_at=t + 1.0, model='m', aux_task=None, event_id=f'{sid}-{kind}-{t}',
                input_tokens=round(units) + 1, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0)


def auxiliary_world(seed):
    """Two periods in which a few dear auxiliary calls decide how wide the interval is."""
    rng, meta, sides = random.Random(seed), {}, []
    spread, f, known = rng.choice((0, .1, .3)), rng.choice((.55, .7, .8, 1.2, 1.35, 1.6)), rng.random() < .6
    share, p, most, uneven = rng.choice((1, 3, 8)), rng.choice((.08, .2, .6)), rng.choice((1, 4, 12)), rng.choice((0, .7, 1.4))
    aux, step, n, linked = rng.choice((f, f, 1)), rng.choice((60, 900, 7200, 20_000)), rng.choice((12, 30, 45)), rng.random() < .6
    for side, g, ag in ((0, 1, 1), (1, f, aux)):
        rows = []
        for i in range(n):
            t0, size, sid = side * 10_000_000 + i * step + DAY * (i % 4), rng.lognormvariate(0, spread), f's{side}-{i}'
            t = t0
            for k in range(rng.randint(1, 3)):
                t = t0 + k * 20
                rows.append(aux_row(sid, 'main', t, 1000 * g * size))
            if rng.random() < p:
                for _ in range(rng.randint(1, most)):
                    t += 5
                    rows.append(aux_row(sid, 'auxiliary', t, 1000 * share * ag * rng.lognormvariate(0, uneven) * (size ** 2 if linked else 1)))
            if known:
                meta[sid] = listed('p', started=t0 - 1, last=t, calls=None)
        sides.append(sorted(rows, key=lambda r: r['started_at']))
    return rng, sides, meta


def erase_auxiliary(rows):
    for r in rows:
        r['session_id'] = r['session_id'] if r['kind'] == 'main' else None


@pytest.mark.parametrize('first', range(0, 150, 30))
def test_auxiliary_calls_that_lose_their_session_id_create_no_claim(first):
    """Read as units of their own they narrowed the interval: 4 of these 150 worlds then made a claim that is not there."""
    said, tried = lambda sides, meta: ex.compare(*(ex.window_metrics(r, meta, {}, 0, 1e9) for r in sides))['verdict'], 0
    for seed in range(first, first + 30):
        rng, sides, meta = auxiliary_world(seed)
        if said(sides, meta).startswith(('improved', 'worse')):
            continue
        tried += 1
        for i in rng.choice(((0,), (1,), (0, 1), (0, 1))):
            erase_auxiliary(sides[i])
        assert not said(sides, meta).startswith(('improved', 'worse')), seed
    assert tried >= 10


def auxiliary_tasks(home, rng):
    """Tasks whose sessions made auxiliary calls on both sides of the change; some of those cost more than the rest of the task."""
    w, share, some = warmed(home), rng.choice((.05, .5, 2, 6)), rng.choice((.1, .5, 1))
    for side, t0, units in (('b', CHANGE - 1.5 * DAY, 1000), ('a', CHANGE + DAY / 4, rng.choice((300, 600, 800, 1300)))):
        step = rng.choice((60, 3000))
        for i in range(30):
            sid, t = f'{side}{i}', t0 + i * step
            w.session('default', sid, t - 1)
            for k in range(2):
                w.call('default', sid, t + k, units + i % 7)
            if rng.random() < some:
                w.call('default', sid, t + 9, round(1000 * share * rng.lognormvariate(0, 1)), kind='auxiliary')
            w.task(sid, side == 'b' or i >= 3, sid)
    return finished(w) if rng.random() < .5 else store(w.build().home)


@pytest.mark.parametrize('seed', range(30))
def test_random_loss_of_auxiliary_session_ids_never_creates_or_turns_an_experiment_claim(tmp_path, capsys, seed):
    rng = random.Random(seed)
    home = auxiliary_tasks(tmp_path, rng)
    full, side = experiment_claims(home, capsys), rng.choice(('a%', 'b%', '%'))
    sql(home, "UPDATE requests SET session_id = NULL WHERE kind = 'auxiliary' AND session_id LIKE ?", side)
    only_withdrawn(full, experiment_claims(home, capsys), side)


def test_dear_auxiliary_calls_that_lose_their_session_id_do_not_make_a_task_cheaper(tmp_path, capsys):
    home = uncounted(tmp_path, 'auxiliary')
    assert verdict(home, capsys)['quality']['cost_per_accepted']['result'] == 'rose'
    assert sql(home, "UPDATE requests SET session_id = NULL WHERE kind = 'auxiliary'") == 80
    c = verdict(home, capsys)['quality']['cost_per_accepted']
    assert c['result'] == 'unclear' and c['reason'] == 'auxiliary calls without a session id may belong to these tasks'


def test_every_way_to_share_out_calls_of_unknown_session_spreads_them_less():
    """Against each way of giving up to 5 calls to 4 sessions, some of which had ended or not begun."""
    def spread(costs, counts, ratio):
        return sum((c - ratio * n) ** 2 for c, n in zip(costs, counts))
    tried = 0
    for seed in range(400):
        rng = random.Random(seed)
        side = [(rng.choice((100, 500, 1000, 4000)), rng.randint(0, 4)) for _ in range(4)]
        calls = [(rng.choice((10, 300, 3000)), [i for i in range(4) if rng.random() < .6] or [0]) for _ in range(rng.randint(1, 5))]
        used, counts, total = [c for c, _ in side], [n for _, n in side], sum(c for c, _ in calls)
        if not sum(counts):
            continue
        ratio, most = (sum(used) + total) / sum(counts), ex._attach(side, [sum(c for c, may in calls if i in may) for i in range(4)], total)
        assert sum(most) == pytest.approx(sum(used) + total)
        for way in itertools.product(*(may for _, may in calls)):
            costs = list(used)
            for (c, _), i in zip(calls, way):
                costs[i] += c
            assert spread(costs, counts, ratio) <= spread(most, counts, ratio) * (1 + 1e-9), seed
            tried += 1
    assert tried > 500


def test_a_frozen_window_keeps_what_its_calls_without_a_session_may_be():
    _, sides, meta = auxiliary_world(3)
    erase_auxiliary(sides[0])
    m = dict(ex.window_metrics(sides[0], meta, {}, 0, 1e9), no_longer_stored_before=None)
    back = ex.thaw(json.loads(json.dumps(ex.freeze(m))))
    assert m['_adrift'] and all(ex._side(back, dear, True) == ex._side(m, dear, True) for dear in (True, False))
    old = {k: v for k, v in ex.freeze(m).items() if k != '_adrift'}  # by a version that did not set them apart
    assert ex._side(ex.thaw(old), True, True) == [(u[2], u[3], u[5]) for u in m['_units']]


def delegated(home, dear, mine=True):
    """40 tasks after the change with two levels of children, the lower at `dear`; not `mine`: 15 rejected tasks of `helper`."""
    w = warmed(home, 'helper')
    pairs(w, 40)
    for i in range(40 if mine else 15):
        sid, t, p = (f'a{i}', CHANGE + DAY + i * 60, 'default') if mine else (f't{i}', CHANGE + DAY + 5000 + i * 60, 'helper')
        if not mine:
            w.session(p, sid, t - 1)
            w.call(p, sid, t, 100)
            w.task(sid, False, sid)
        w.session(p, f'mid{i}', t + 2, parent=sid)
        w.call('default', f'mid{i}', t + 3, 100)
        w.session(p, f'low{i}', t + 4, parent=f'mid{i}')
        w.call('default', f'low{i}', t + 5, dear)
    return finished(w, 'helper')


@pytest.mark.parametrize('lost', ['mid', 'low'])
def test_a_child_whose_state_db_entry_is_gone_may_belong_to_any_task(tmp_path, capsys, lost):
    home = delegated(tmp_path, 1500)
    assert verdict(home, capsys)['quality']['cost_per_accepted']['result'] == 'rose'
    assert sql(home, f"DELETE FROM sessions WHERE id LIKE '{lost}%'", file='state.db') == 40
    q = verdict(home, capsys)['quality']
    assert q['cost_per_accepted']['result'] == 'unclear' and 'state.db has no entry that names the parent' in q['cost_per_accepted']['reason']


@pytest.mark.parametrize('lost', ['mid', 'low'])
def test_a_rejected_task_does_not_disappear_with_the_state_db_entry_of_its_child(tmp_path, capsys, lost):
    home = delegated(tmp_path, 100, mine=False)
    assert verdict(home, capsys)['verdict'] == 'rejected (quality regressed)'
    assert sql(home, f"DELETE FROM sessions WHERE id LIKE '{lost}%'", profile='helper', file='state.db') == 15
    q = verdict(home, capsys)['quality']
    assert q['status'] in ('unclear', 'regressed') and q['cost_per_accepted']['result'] == 'unclear'


def test_one_session_of_unknown_parent_doubts_one_task(tmp_path, capsys):
    w = warmed(tmp_path)
    pairs(w, 60)
    w.call('default', 'whose', CHANGE + DAY + 30, 100)
    q = verdict(finished(w), capsys)['quality']
    assert q['status'] == 'held' and q['cost_per_accepted']['result'] == 'unclear'


def test_a_session_of_unknown_parent_from_before_the_tasks_is_none_of_theirs(tmp_path, capsys):
    w = warmed(tmp_path)
    pairs(w, 40)
    w.call('default', 'whose', CHANGE - 20 * DAY, 100)
    assert verdict(finished(w), capsys)['verdict'] == 'improved'


def test_a_control_that_lost_every_call_since_does_not_clear_a_lapse(tmp_path):
    """The control rose with the profile that was changed, so the saving may still be there. Without its calls that is not known."""
    for lost in (False, True):
        w = warmed(tmp_path / str(lost), 'ctl')
        for p in ('default', 'ctl'):
            for side, t0, units in (('b', CHANGE - DAY / 2, 1000), ('m', CHANGE + 60, 500 if p == 'default' else 1000), ('l', CHANGE + DAY, 1500)):
                for i in range(40):
                    run_of_calls(w, p, f'{p}{side}{i}', t0 + i * 60, units + i % 7)
        home = finished(w, 'ctl')
        e = dict(json.loads((home / 'x.json').read_text())['experiments'][0], stopped_at=CHANGE + DAY / 2, decision=dict(at=CHANGE + DAY / 2, set_at=CHANGE, moved=[]))
        rows, meta = sources.load_attempts(home), sources.load_sessions(home)
        kept = json.loads(json.dumps(ex.kept(e, rows, meta, {}, home, ex.report(e, rows, meta, {}, home, now=e['stopped_at']))))
        assert kept['control']['profile'] == 'ctl'
        if lost:
            assert sql(home, "DELETE FROM requests WHERE session_id LIKE 'ctll%'", profile='ctl') == 40
        r = ex.monitor(e, kept, sources.load_attempts(home), meta, {}, home, now=NOW)
        assert r['result'] == 'cannot_tell' and 'the control profile ctl may have risen too' in r['reason'], lost


def test_whose_unknown_parent_puts_which_tasks_in_doubt():
    """Hermes profiles are one family and each agent is its own; Claude Code and SDK sessions never name a parent."""
    def doubted(task, session, entry=None):
        rows = [main_row(p, sid, 9000.0) for p, sid in ((task, 't'), (session, 's'))]
        meta = {'t': dict(profile=task, parent=None, started=9000), 'h': dict(profile='default', parent=None), **({'s': dict(entry, profile=session)} if entry else {})}
        return bool(ex._orphans(rows, meta, outcomes.join([outcomes._task('t', True, 't')], rows, meta)))
    assert doubted('default', 'default') and doubted('default', 'helper') and not doubted('default', 'agent:codex')
    assert not doubted('default', 'default', dict(parent=None)) and doubted('default', 'default', dict(parent='gone'))
    for agent, names in (('codex', True), ('opencode', True), ('claude-code', False), ('mine', False)):
        name = f'agent:{agent}'
        assert not doubted(name, name, dict(parent=None, parent_known=True)) and not doubted(name, 'default')
        assert doubted(name, name, dict(parent=None, parent_known=False)) == names
    rows = [main_row('default', sid, 9000.0) for sid in 'ts']  # without any state.db nothing ever named a parent
    assert not ex._orphans(rows, {}, outcomes.join([outcomes._task('t', True, 't')], rows, {}))
