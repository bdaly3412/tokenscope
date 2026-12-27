"""Where a task, call or session belongs must not be read off the evidence that happens to survive (#122, final audit).

Losing early calls, session ids or a task's link moves things between sides, days and groups. That may withdraw a claim,
never make or flip one. Rows go through the real writer into SQLite, reports come from the CLI.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_claim_integrity import World, profiles
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import results, text
from test_route_recommend import HOLD, rows_synth, late_aux, small_row

from tokenscope import outcomes, sources
from tokenscope import route_recommend as rr

DAY, HOUR = 86400, 3600
NOW = time.time()


def sql(home, statement, *args, profile='default'):
    d = home if profile == 'default' else home / 'profiles' / profile
    with closing(sqlite3.connect(d / 'tokenscope' / 'ledger.sqlite3')) as db, db:
        return db.execute(statement, args).rowcount


def sql_rows(home, query):
    with closing(sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3')) as db:
        return db.execute(query).fetchall()


def unlink(tasks, ids):
    return [{k: v for k, v in t.items() if k != 'session_id'} if t['id'] in ids else t for t in tasks]


# --- 1. experiment: which side of the change a task is on -------------------------------------------------------------

CHANGE = NOW - 2 * DAY


def experiment(home, rejected_after, spanning, spanning_passed, started=True):
    """40 accepted tasks before the change at 1,000 units and 40 after it at 100. `spanning` tasks ran across it."""
    w = World(home)
    w.session('default', 'warm', CHANGE - 30 * DAY)
    w.call('default', 'warm', CHANGE - 30 * DAY + 1, 10)
    for i in range(40):
        for sid, t, units, passed in ((f'b{i}', CHANGE - DAY + i * 60, 1000, True), (f'a{i}', CHANGE + DAY + i * 60, 100, i >= rejected_after)):
            w.session('default', sid, t - 1)
            w.call('default', sid, t, units + i % 7)
            w.task(sid, passed, sid)
    for i in range(spanning):
        if started:
            w.session('default', f'x{i}', CHANGE - HOUR + i)
        w.call('default', f'x{i}', CHANGE - HOUR + i + 1, 1000 + i % 7)
        w.call('default', f'x{i}', CHANGE + HOUR + i, 100 + i % 7)
        w.task(f'x{i}', spanning_passed, f'x{i}')
    w.build()
    (home / 'x.json').write_text(json.dumps({'experiments': [dict(
        name='e', lever='target_ratio', expected=None, profiles=['default'], note='', started_at=CHANGE, created_at=CHANGE,
        stopped_at=None, config_at_start={'default': {}})]}), encoding='utf-8')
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
    assert sql(home, LOSE[how], CHANGE) == 80
    r = verdict(home, capsys)
    assert not r['verdict'].startswith(('improved per call (cost', 'rejected')) and r['verdict'] != 'improved'
    assert r['quality']['status'] == 'unclear' and r['quality']['cost_per_accepted']['result'] == 'unclear'
    assert '80' in r['quality']['reason'] or '160' in r['quality']['reason']


@pytest.mark.parametrize('how', LOSE)
@pytest.mark.parametrize('started', [True, False])
def test_rejected_tasks_that_lose_their_early_calls_do_not_make_a_regression(tmp_path, capsys, how, started):
    if how == 'calls' and not started:
        pytest.skip('a deleted call of a session without a recorded start leaves no trace (docs/measurement.md, limits)')
    home = experiment(tmp_path, 0, 20, False, started)
    assert verdict(home, capsys)['verdict'] == 'improved'
    assert sql(home, LOSE[how], CHANGE) == 20
    r = verdict(home, capsys)
    assert r['verdict'] == 'improved per call (quality unclear)' and r['quality']['status'] == 'unclear'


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
    return {'verdict': None if withheld else q['verdict'],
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
    home = experiment(tmp_path, rng.choice((0, 5, 12)), rng.choice((0, 20, 80)), rng.random() < 0.5)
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
    for r, in sql_rows(tmp_path, 'SELECT event_id FROM requests'):
        if rng.random() < 0.4:
            sql(tmp_path, 'UPDATE requests SET session_id = NULL WHERE event_id = ?', r)
    assert full or not cli(capsys, *args)['saving_established'], when
