"""Missing or damaged evidence may withdraw a claim, never make or flip one (#122, third review).

Rows go through the real writer into SQLite; a call is uncached prompt tokens only, so it costs 1 unit per token.
"""
import json
import time

import pytest
from test_claim_integrity import NOW, T0, World, cur_time, paired, profiles, stratum
from test_experiment_quality import CHEAPER, EXP, T, build, in_projects, rows_with_ids, tasks
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import results, text
from test_route_recommend import HOLD, late_aux, rows_synth, run_rec

from tokenscope import experiment as ex
from tokenscope import outcomes
from tokenscope.cli import main

DAY, HOUR = 86400, 3600
MULT = ('--multipliers', '{"big": 2, "small": 0.5}')
TORN = '{"id":"torn","passed":fal'


def store(home):
    return home / 'tokenscope' / 'outcomes.jsonl'


def append(home, *lines):
    with open(store(home), 'a', encoding='utf-8') as f:
        f.write(''.join(x + '\n' for x in lines))


def line(id_='x', at=NOW - 30, **kw):
    return json.dumps(dict(id=id_, passed=False, **({} if at is None else dict(recorded_at=at)), **kw))


DAMAGE = {'torn': TORN, 'undated': line(at=None, session_id='nowhere')}


# --- 1. holdout -----------------------------------------------------------------------------------------------------

def holdout(passed, lost):
    """40 passing training tasks, 20 tasks after the cut of which `passed` passed. `lost`: their calls kept no session id
    ('id'), or are gone from the ledger ('rows')."""
    rows = rows_synth(n_main=0) + late_aux()
    ts = [outcomes._task(f't{i}', True, f't{i}') for i in range(40)]
    for i in range(20):
        ts.append(dict(outcomes._task(f'h{i}', i < passed, f'ho{i}'), recorded_at=1e6 + 900))
        if lost != 'rows':
            rows.append(dict(profile='p', event_id=f'ho{i}', kind='main', session_id=None if lost else f'ho{i}', started_at=1e6 + 800 + i,
                             model='small', input_tokens=500, cached_input_tokens=0, cache_write_tokens=0, output_tokens=50, aux_task=None))
    return run_rec(rows, ts, HOLD)


@pytest.mark.parametrize('lost', [None, 'id', 'rows'])
def test_a_contradicting_holdout_still_refuses_when_its_calls_lose_their_session(lost):
    d = holdout(0, lost)
    assert not d['recommended']
    # without calls or times of their own, those tasks may have run before the cut too: they already count in training
    why = {None: 'holdout outcomes', 'id': 'without a session id', 'rows': 'lower bound'}[lost]
    assert any(why in r for r in d['reasons'])


def test_a_good_holdout_still_recommends():
    assert holdout(20, None)['recommended']


# --- 2. late sessionless calls --------------------------------------------------------------------------------------

@pytest.mark.parametrize('at, kind, expected', [
    (cur_time(3) + 5 * HOUR, 'main', None),
    (NOW - 60, 'main', None),
    (T0, 'main', 'lower'),
    (NOW - 60, 'auxiliary', 'lower')], ids=['hours later', 'days later', 'before the tasks', 'auxiliary'])
def test_a_sessionless_call_after_the_tasks_began_may_be_theirs(tmp_path, capsys, at, kind, expected):
    w = paired(tmp_path, 100)
    w.call('default', None, at, 50_000, kind=kind)
    assert w.build().pair(capsys)['baseline']['direction'] == expected


# --- 3. damaged store -----------------------------------------------------------------------------------------------

def from_store(tmp_path, capsys, *extra, args=()):
    """paired() with the current side in the outcome store."""
    w = paired(tmp_path, 100)
    w.tasks = w.files.pop('cur')
    w.build()
    append(tmp_path, *extra)
    return cli(capsys, 'outcomes', '--home', tmp_path, '--baseline', tmp_path / 'base.jsonl', *args, '--json')


@pytest.mark.parametrize('how', DAMAGE)
@pytest.mark.parametrize('args', [(), ('--since', 30)])
def test_a_damaged_store_gives_no_baseline_direction(tmp_path, capsys, how, args):
    d = from_store(tmp_path, capsys, DAMAGE[how], args=args)
    b = d['baseline']
    assert b['direction'] is None and b['difference'] is None and b['difference_bounds'] is None
    assert 'damaged' in b['ci_note'] and 'damaged' in d['damaged']


@pytest.mark.parametrize('args', [(), ('--since', 30)])
def test_a_complete_store_gives_a_direction(tmp_path, capsys, args):
    assert from_store(tmp_path, capsys, args=args)['baseline']['direction'] == 'lower'


def test_a_torn_line_older_than_the_window_does_not_block(tmp_path, capsys):
    w = paired(tmp_path, 100)
    w.tasks = w.files.pop('cur')
    w.build()
    lines = store(tmp_path).read_text().splitlines()
    store(tmp_path).write_text('\n'.join([TORN, line('old', NOW - 40 * DAY), *lines]) + '\n')

    def direction(*args):
        return cli(capsys, 'outcomes', '--home', tmp_path, '--baseline', tmp_path / 'base.jsonl', *args, '--json')['baseline']['direction']
    assert direction('--since', 30) == 'lower'
    assert direction() is None


def test_replacing_an_outcome_keeps_the_torn_line(tmp_path):
    outcomes.record_outcome(tmp_path, 'a', True)
    append(tmp_path, TORN)
    outcomes.record_outcome(tmp_path, 'a', False, replace=True)
    assert TORN in store(tmp_path).read_text().splitlines()


@pytest.mark.parametrize('how', DAMAGE)
def test_r10_and_r16_withhold_on_a_damaged_store(tmp_path, capsys, how):
    a = profiles(tmp_path / 'a', False)
    b = stratum(tmp_path / 'b')
    for w, rule in ((a, 'R10'), (b, 'R16')):
        append(w.home, DAMAGE[how])
        f, = w.rule(capsys, rule)
        assert f['status'] == 'collect_evidence' and 'damaged' in f['recommendation']['reason']


def models(home, n=35):
    """n passed tasks on 'big' at 1,000 units and n on 'small' at 1,000: cheaper on small by its multiplier alone."""
    w = World(home)
    w.call('default', 'warm', NOW - 3 * DAY, 10, model='big')
    for i in range(2 * n):
        m, t = 'big' if i < n else 'small', NOW - 2 * DAY + i * 60
        w.session('default', f's{i}', t - 2)
        w.call('default', f's{i}', t, 1000 + i % 7, model=m)
        w.task(f's{i}', True, f's{i}')
    return w.build()


@pytest.mark.parametrize('how', DAMAGE)
def test_counterfactual_and_route_withhold_on_a_damaged_store(tmp_path, capsys, how):
    models(tmp_path)
    cf = ('counterfactual', '--home', tmp_path, '--from', 'big', '--to', 'small', *MULT, '--quality-target', '0.7', '--json')
    out = tmp_path / 'p.json'
    rec = ('route', 'recommend', '--home', tmp_path, '--quality-target', '0.7', *MULT, '--write', out, '--json')
    d = cli(capsys, *cf)
    assert d['targets'][0]['verdict'].startswith('cheaper') and d['cheapest_meeting_target'] == 'small'
    assert cli(capsys, *rec)['recommended'] and out.exists()
    out.unlink()
    append(tmp_path, DAMAGE[how])
    d = cli(capsys, *cf)
    b, = d['targets']
    assert 'damaged' in b['verdict'] and d['cheapest_meeting_target'] is None
    assert b['quality']['meets_target'] != 'meets' and b['cost']['change_vs_actual_pct'] == [None] * 3
    r = cli(capsys, *rec)
    assert not r['recommended'] and not out.exists() and any('damaged' in x for x in r['reasons'])
    sim = tmp_path / 'sim.json'
    sim.write_text(json.dumps(dict(rules=[dict(when=dict(kind='main'), route_to='small')])))
    q = cli(capsys, 'route', 'simulate', sim, '--home', tmp_path, *MULT, '--quality-target', '0.7', '--json')['quality']
    assert q['gate'] != 'verified' and 'damaged' in q['by_model']['small']['verdict']


def test_experiment_gives_no_verdict_from_a_damaged_store(tmp_path):
    ts = tasks('b', 30, 30) + tasks('a', 30, 30)
    store(tmp_path).parent.mkdir(parents=True)

    def run(*extra):
        store(tmp_path).write_text(''.join(json.dumps(dict(id=t['id'], passed=t['passed'], session_id=t['session_id'],
                                                            recorded_at=T + 11 * DAY)) + '\n' for t in ts) + ''.join(x + '\n' for x in extra))
        loaded, why = ex.load_outcomes(tmp_path, window_start=ex.window_start(EXP, T + 12 * DAY))
        rows = rows_with_ids(build(*CHEAPER))
        return ex.report(EXP, rows, in_projects(rows), {}, tmp_path, now=T + 12 * DAY, tasks=loaded, outcomes_reason=why)
    assert run()['verdict'] == 'improved'
    r = run(TORN)
    assert r['verdict'] == 'inconclusive (outcome store damaged)' and 'damaged' in r['quality']['reason']


# --- 4. tasks that straddle the holdout cut -------------------------------------------------------------------------

@pytest.mark.parametrize('lost', [False, True])
def test_straddling_tasks_that_lose_late_ids_are_not_training_evidence(lost):
    rows, ts = rows_synth(n_main=0) + late_aux(), [outcomes._task(f't{i}', True, f't{i}') for i in range(40)]
    late = [dict(profile='p', event_id=f'x{i}', kind='main', session_id=None if lost else f't{i}', started_at=1e6 + 700 + i,
                 model='small', input_tokens=500, cached_input_tokens=0, cache_write_tokens=0, output_tokens=50, aux_task=None)
            for i in range(40)]
    d = run_rec(rows + late, ts, HOLD)
    assert d['admissible_targets'] == [] and not d['recommended']


# --- 5. the record starts where it starts ---------------------------------------------------------------------------

def old_record(w):
    """Each profile's only row before the compared calls is 60 days old, outside what optimise loads."""
    firsts = {c[0] for c in w.calls}
    w.calls = [c for c in w.calls if c[2] >= T0 + HOUR]
    for p in firsts:
        w.call(p, 'w' + p, NOW - 60 * DAY, 10)
    for led in [*w.home.rglob('ledger.sqlite3'), *w.home.rglob('state.db')]:
        led.unlink()
    return w.build()


def test_r10_fires_with_an_old_first_row(tmp_path, capsys):
    f, = old_record(profiles(tmp_path, False)).rule(capsys, 'R10')
    assert f['title'] == 'pz uses more per verified success than px'


def test_r16_compares_with_an_old_first_row(tmp_path, capsys):
    f, = old_record(stratum(tmp_path)).rule(capsys, 'R16')
    assert f['observation']['direction']


def test_experiment_cli_compares_with_an_old_first_row(tmp_path, capsys):
    home, now = tmp_path / 'h', time.time()
    start, led, recorded = now - 2 * DAY, Ledger(tmp_path / 'h'), []
    led.ok('ancient', now - 90 * DAY, usage(1))
    for i in range(30):
        for sid, t, units in ((f'b{i}', start - DAY + i * 30, 100), (f'a{i}', start + HOUR + i * 30, 1000)):
            led.ok(sid, t, usage(units))
            recorded.append(dict(id=sid, passed=True, session_id=sid, recorded_at=t + 60))
    led.write()
    store(home).write_text(''.join(json.dumps(t) + '\n' for t in recorded))
    common = ['experiment', '--home', str(home), '--store', str(tmp_path / 'e.json')]
    assert main([*common, 'start', 'e1', '--lever', 'x', '--profile', 'default', '--decide', 'now', '--from',
                 time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(start))]) == 0
    capsys.readouterr()
    d = cli(capsys, *common, 'report', 'e1', '--json')
    assert d['quality']['cost_per_accepted']['result'] == 'rose'  # needs the before tasks' costs to have an upper end


# --- 6. time-window links never raise "at least" --------------------------------------------------------------------

@pytest.mark.parametrize('mine', [usage(1000), {}])
def test_calls_tied_by_time_never_raise_an_at_least_figure(tmp_path, capsys, mine):
    """The task's own call was 1,000 units (or unreported); another agent's 50,000-unit call ran in the same window."""
    home, t = tmp_path / 'h', time.time() - 2 * HOUR
    a, b = Ledger(home), Ledger(home, 'coder')
    a.ok('old', t - HOUR, usage(1)), b.ok('old2', t - HOUR, usage(1))
    a.ok('mine', t + 10, mine)
    b.ok('theirs', t + 20, usage(50_000))
    a.write(), b.write()
    f = results(tmp_path / 'r.jsonl', [dict(id='w', passed=True, started_at=t, ended_at=t + 60)])
    args = ('outcomes', '--results', f, '--home', home, '--group-by', 'kind')
    d = cli(capsys, *args, '--json')
    total = 51_000 if mine else 50_000
    assert d['total_weighted'] == total and d['lower_bound'] is False and d['group_by']['groups'][0]['lower_bound'] is False
    assert d['weighted_per_passed_at_least'] in (None, 0) and d['total_weighted_bounds'] == [0, None]
    out = text(capsys, *args)
    # "all recorded use" counts every call once, tied or not, so it may say "at least"; nothing about the task may
    assert not [x for x in out.splitlines() if 'at least 5' in x.split(' = ')[-1]]


def test_session_tied_calls_keep_their_at_least(tmp_path, capsys):
    w = World(tmp_path)
    w.call('default', 'warm', NOW - 3 * DAY, 10)
    w.session('default', 's', NOW - 2 * DAY)
    w.call('default', 's', NOW - 2 * DAY + 1, 1000)
    w.task('a', True, 's')
    w.task('b', True, 'gone')
    d = w.build().outcomes(capsys)
    assert d['lower_bound'] is True and d['weighted_per_success_text'].startswith('at least 1,000')
