"""One test for each place where missing usage or a shared session id could turn into a wrong conclusion.

Each was written because removing the guard left the rest of the suite green (mutation run, docs/measurement.md).
"""
import json
import os
import sqlite3
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
import synthetic_homes as homes
from test_experiment import EXP
from test_json_schemas import SCHEMAS, errors
from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope import (
    attrib,
    breakdown,
    budgets,
    cachesim,
    claudecode,
    codex,
    dashboard_data,
    evalharness,
    experiment,
    optimise,
    otel,
    outcomes,
    profile,
    roundtrip,
    routing,
    sdk,
    sources,
    summary,
)
from tokenscope import counterfactual as cf
from tokenscope.cli import main


def row(sid, i, start, prompt=1000, read=0, write=0, out=0, prof='a', known=True, **kw):
    return {**dict(event_id=f'{prof}-{sid}-{i}', kind='main', session_id=sid, profile=prof, model='m', started_at=float(start),
                   ended_at=float(start) + 1, input_tokens=prompt if known else None, output_tokens=out if known else None,
                   cached_input_tokens=read if known else None, cache_write_tokens=write if known else None,
                   retry_count=0, outcome='success', error_type=None, aux_task=None,
                   reasoning_tokens=None), **kw}


OLD = row('old', 0, -DAY)  # the profile was recorded long before the calls below: none of their sessions began before that


# --- outcomes and counterfactuals --------------------------------------------------------------------------------

def tasks_and_rows(n, prompt, tag, failed=False):
    rows = [OLD] + [row(f'{tag}{i}', 0, 100 * i, prompt) for i in range(n)]
    if failed:
        rows.append(row(f'{tag}0', 1, 5, known=False, outcome='failed'))
    ts = [dict(outcomes._task(f't{i}', True, f'{tag}{i}'), id=f't{i}') for i in range(n)]
    return outcomes.join(ts, rows, {})


def test_no_interval_for_a_difference_between_lower_bounds():
    base, cur = tasks_and_rows(20, 1000, 'b'), tasks_and_rows(20, 500, 'c')
    assert outcomes.paired(base, cur)['ci95'] is not None
    d = outcomes.paired(base, tasks_and_rows(20, 500, 'c', failed=True))
    assert d['ci95'] is None and d['partially_unknown'] == [0, 1] and 'not established' in d['ci_note']


def test_a_failed_attempt_makes_cost_per_accepted_task_a_lower_bound():
    r = outcomes.report(tasks_and_rows(20, 500, 'c', failed=True))
    assert r['lower_bound'] and r['weighted_per_success'] == 500 and r['weighted_per_success_text'].startswith('at least')


def test_a_task_on_a_session_id_used_by_two_profiles_is_not_joined():
    rows = [row('same', 0, 10, 1000), row('same', 0, 20, 9000, prof='b'), row('own', 0, 30, 700)]
    shared, own = outcomes.join([outcomes._task('t1', True, 'same'), outcomes._task('t2', True, 'own')], rows, {})
    assert shared['cost'] is None and 'more than one profile' in shared['unjoined']
    assert own['cost'] == 700


def test_unsuccessful_tasks_are_paid_for_by_the_accepted_ones():
    rows = [row(f's{i}', 0, 100 * i, 1000) for i in range(10)]
    joined = outcomes.join([outcomes._task(f't{i}', i < 2, f's{i}') for i in range(10)], rows, {})
    assert outcomes.report(joined)['weighted_per_success'] == 5000  # 10 tasks x 1000 / 2 accepted
    none = outcomes.report([dict(t, passed=False) for t in joined])
    assert none['weighted_per_success'] is None and none['weighted_per_success_text'] == outcomes.UNDEFINED


@pytest.mark.parametrize('failed', [False, True])
def test_counterfactual_needs_complete_costs(failed):
    rows, tasks = [OLD], []
    for model in ('big', 'small'):
        for j in range(40):
            rows.append(row(f'{model}{j}', 0, 1000 * j, 1000, out=100, model=model))
            tasks.append(outcomes._task(f'{model}{j}', j < 30, f'{model}{j}'))
    if failed:
        rows.append(row('big0', 1, 3, known=False, model='big', outcome='failed'))
    verdict = cf.compare(tasks, rows, {}, {'big': 2.0, 'small': 0.5}, ['small'], 'big', (0.75, 1.25))['targets'][0]['verdict']
    assert verdict.startswith('inconclusive: some recorded calls' if failed else 'cheaper per verified success')


# --- evaluation harness ------------------------------------------------------------------------------------------

def arm(weighted, **extra):
    return [dict(cost=dict(status='known', weighted=weighted + i % 3, **extra)) for i in range(20)]


def test_eval_verdict_falls_when_failed_calls_could_overturn_it():
    metric = lambda b, h: evalharness._cost_metric(b, h)['verdict']
    assert metric(arm(1000), arm(500)) == 'improvement'
    assert metric(arm(1000), arm(500, failed_calls=1, failed_unknown_calls=1, weighted_bounds=[500, 520])) == 'improvement'
    assert metric(arm(1000), arm(500, failed_calls=9, failed_unknown_calls=9, weighted_bounds=[500, 5000])) == 'inconclusive'
    assert metric(arm(1000), arm(500, failed_calls=1)) == 'inconclusive'  # manifest from before weighted_max
    assert metric(arm(500, failed_calls=9, weighted_bounds=[500, 5000]), arm(1000)) == 'inconclusive'  # the same for a regression
    # a manifest whose limit was the largest call of the attempt itself: not a limit
    assert metric(arm(1000), arm(500, failed_calls=1, failed_unknown_calls=1, weighted_max=520)) == 'inconclusive'


def test_eval_counts_a_failed_auxiliary_call(tmp_path):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000))
    led.rows.append(('post_auxiliary_call', dict(api_request_id='x', session_id='s', started_at=t + 2, ended_at=t + 3, provider='p',
                                                 model='m', aux_task='title', error='boom', error_type='Timeout')))
    led.write()
    attempts = [dict(task='t', started_at=t - 1, ended_at=t + 10)]
    evalharness.attach_costs(home, attempts, {'t': True}, t - 10)
    c = attempts[0]['cost']
    # the failed call is assumed to have used at most 1,000,000 x 1.25 + 64,000 x 5 = 1,570,000
    assert (c['weighted'], c['failed_calls'], c['failed_unknown_calls'], c['weighted_max']) == (1000, 1, 1, 1_571_000)


# --- gate, budgets, profile, digest, diagnose --------------------------------------------------------------------

def test_waste_budget_is_unknown_when_a_cache_write_was_not_reported(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000))
    led.ok('s', t + 400, dict(prompt_tokens=90_000, input_tokens=90_000, output_tokens=1))  # after an idle gap: maybe a rebuild
    led.write()
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps({'max_waste_tokens_per_day': 10}), encoding='utf-8')
    rule = cli(capsys, 'check', '--home', home, '--json')['rules'][0]
    assert rule['status'] == 'unknown' and 'not recorded for 1 of 2 calls' in rule['reason']


def test_budget_suggestion_leaves_out_days_with_an_unreported_cache_write(tmp_path):
    home, now = tmp_path / 'h', time.time()
    led = Ledger(home)
    for k in range(4):
        led.ok('s', now - k * DAY - 600, usage(1000))
    led.ok('s', now - 100, dict(prompt_tokens=90_000, input_tokens=90_000, output_tokens=1))  # after an idle gap: maybe a rebuild
    led.write()
    with sqlite3.connect(home / 'state.db') as db:  # readable, with no tool result: without it no day's waste is known
        db.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,'
                   ' id INTEGER PRIMARY KEY)')
    values, _, unknown = budgets.observe(home, None, now, 3)['max_waste_tokens_per_day']
    assert (len(values), unknown) == (2, 1)


def test_profile_says_when_rebuilds_are_a_lower_bound():
    rows = [row('s', 0, 0), row('s', 1, 10, 50_000, write=40_000), row('s', 2, 20, 50_000, cache_write_tokens=None)]
    s = profile._sessions(rows, {}, {})[0]
    assert s['cache_rebuilds'] == 1 and s['cache_write_unknown_calls'] == 1


def test_digest_gives_no_change_figure_from_a_lower_bound():
    side = lambda w, unknown: dict(days=7, daily_min=0, daily_max=0,
                                   profiles={'a': dict(weighted=w, calls=10, unknown_usage_calls=unknown)})
    assert summary.diff_metrics(side(7000, 0), side(700, 0))['change_pct'] == -90
    d = summary.diff_metrics(side(7000, 0), side(700, 99))
    assert d['change_pct'] is None and d['partly_unknown_profiles'] == ['a']


def test_diagnose_counts_failed_attempts(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000)), led.fail('s', t + 5)
    led.write()
    w = cli(capsys, '--db', led.path, 'diagnose')['weighted_units']
    assert w['failed_calls'] == 1 and w['total_bounds'] == [1000, None]


# --- identity ----------------------------------------------------------------------------------------------------

def test_delegation_trees_keep_shared_ids_apart():
    meta = {'same': dict(model='m', cwd=None, root=None, parent='boss', started=None)}
    keys = [('a', 'same'), ('b', 'same'), ('a', 'boss')]
    trees = attrib.tree_ids(keys, meta)
    assert trees[('a', 'same')] != trees[('b', 'same')] and trees[('a', 'boss')] == 'boss'
    d = breakdown.sessions_report([row('same', 0, 1, 100), row('same', 0, 2, 9000, prof='b'), row('boss', 0, 3, 7)], meta, tree=True)
    assert sorted(s['weighted'] for s in d['sessions']) == [7, 100, 9000]


def test_a_delegation_tree_of_a_shared_id_is_that_of_its_own_state_db():
    entry = lambda prof, parent=None: dict(profile=prof, model='m', cwd=None, root=None, parent=parent)
    listed = lambda **of: {(p, sid): entry(p, up) for p, ids in of.items() for sid, up in ids.items()}
    bare = lambda meta: {**{sid: entry(None) for _, sid in meta}, **meta}  # as load_sessions: merged, and each owner's own
    both = bare(listed(a={'kid': 'mid', 'mid': 'boss', 'boss': None}, b={'kid': 'mid', 'mid': 'boss', 'boss': None}))
    keys = [(p, sid) for p in 'ab' for sid in ('kid', 'mid', 'boss')]
    assert attrib.tree_ids(keys, both) == {(p, sid): (p, 'boss') for p, sid in keys}
    assert attrib.tree_ids([k for k in keys if k[1] == 'kid'], both) == {(p, 'kid'): (p, 'boss') for p in 'ab'}  # parents made no calls
    assert attrib.tree_ids([('a', 'kid'), ('b', 'boss')], both) == {('a', 'kid'): ('a', 'boss'), ('b', 'boss'): ('b', 'boss')}
    # nothing in b's state.db: its calls are in no tree of a
    only_a = {sid: entry('a', up) for sid, up in dict(kid='boss', boss=None).items()}
    assert attrib.tree_ids([('a', 'kid'), ('b', 'kid'), ('a', 'boss')], only_a) == {('a', 'kid'): 'boss', ('b', 'kid'): ('b', 'kid'), ('a', 'boss'): 'boss'}
    # a delegated child is often recorded in the state.db of its parent only, and calls from another profile: one session
    assert attrib.tree_ids([('b', 'kid'), ('a', 'boss')], only_a) == {('b', 'kid'): 'boss', ('a', 'boss'): 'boss'}
    # c made the calls, and a and b each have an entry: whose parent is meant is not known
    assert attrib.tree_ids([('c', 'kid'), ('a', 'mid')], {**both, 'kid': entry(None, 'mid')})['c', 'kid'] == ('c', 'kid')
    loop = {sid: entry('a', up) for sid, up in dict(x='y', y='x').items()}
    assert set(attrib.tree_ids([('a', 'x'), ('a', 'y')], loop)) == {('a', 'x'), ('a', 'y')}  # ends
    rows = [row('kid', k, NOW - 100 + k, 100, prof=p) for k, p in enumerate('ab')] + [row('boss', 0, NOW, 7)]
    got = breakdown.sessions_report(rows, both, tree=True)['sessions']
    assert [(s['session'], s['profile'], s['sessions'], s['children'], s['weighted']) for s in got] == [
        (sources.sid8('boss'), 'a', 2, 1, 107), (sources.sid8('boss'), 'b', 1, 1, 100)]
    trees = attrib.projects_report(rows, both)['delegation_trees']
    assert [(t['tree'], t['sessions'], t['children'], t['weighted']) for t in trees] == [(sources.sid8('boss'), 2, 1, 107)]


def interleaved():
    """Two profiles, one session id, calls alternating in time; every second call belongs to the other profile."""
    return ([row('same', k, 100 * (k + 1), 1000 * (k + 1), prof='ab'[k % 2]) for k in range(6)],
            [dict(session='same', profile='ab'[k % 2], tool='terminal', chars=400, ts=100.0 * (k + 1) + 50, later_calls=1, bounded=False)
             for k in range(6)])


def renamed(items, key):
    return [dict(x, **{key: f"{x[key]}-{x['profile']}"}) for x in items]


NOW = 1_800_000_000


def one_id_two_models():
    """Calls that name no model, of two profiles with one session id, and what each state.db says of it."""
    meta = {('ab'[k], 'same'): dict(profile='ab'[k], model=('dear', 'cheap')[k], cwd=None, root=None, parent=None) for k in (0, 1)}
    return ([row('same', k, NOW - 5000 + 100 * k, 1000, prof='ab'[k % 2], model=None) for k in range(6)],
            {**meta, 'same': dict(profile=None, model=None, cwd=None, root=None, parent=None)}, dict(dear=5.0, cheap=0.5))


def test_a_shared_id_keeps_the_model_that_its_own_state_db_names():
    rows, meta, mult = one_id_two_models()
    s = optimise.Snapshot.of(rows=rows, meta=meta, mult=mult, now=NOW)
    assert [s.w[id(r)] for r in s.rows] == [5000, 500] * 3 == [lo for lo, _ in (s.spans[id(r)] for r in s.rows)]
    assert optimise.capabilities(s)['hermes']['delegation'] == 'available'  # their metadata was found
    assert profile.build(rows, meta, [], multipliers=mult)['weighted'] == 16_500
    d = routing.simulate(rows, meta, mult, dict(rules=[], default=None, name='none'))
    assert d['actual_assumed_multiplier_calls'] == 0 and d['actual_units'] == 16_500


def test_round_trips_and_the_cache_simulation_use_the_model_that_state_db_names():
    rows, meta, mult = one_id_two_models()
    named = [dict(r, model=meta[r['profile'], 'same']['model']) for r in rows]
    results = [dict(session='same', profile=r['profile'], tool='terminal', chars=400, ts=r['ended_at'] + 1, later_calls=1, bounded=False) for r in rows]
    trips = roundtrip.analyse(rows, results, multipliers=mult, meta=meta)
    assert trips == roundtrip.analyse(named, results, multipliers=mult) and trips['window_units'] == 16_500
    turns = lambda: [dict(session='same', profile=r['profile'], ts=r['started_at'] - 1, end=r['ended_at'] + 1, text='how is the total worked out',
                          answer=frozenset({'by'}), tools=False, first=True) for r in rows]
    d = cachesim.simulate(turns(), rows, meta, mult, [1.0])
    assert d == cachesim.simulate(turns(), named, meta, mult, [1.0])
    assert d['all_turn_units'] == 16_500 and d['ledger_rows_assumed_multiplier'] == 0


def as_loaded(**of):
    """sources.load_sessions for the session `same` of several profiles: each one's own entry, and the bare id with what they agree on."""
    of = {p: dict(dict(profile=p, model=None, cwd=None, root=None, parent=None, started=None), **m) for p, m in of.items()}
    first, *rest = of.values()
    return {**{(p, 'same'): m for p, m in of.items()}, 'same': {k: v if all(v == m[k] for m in rest) else None for k, v in first.items()}}


def test_a_shared_id_is_in_the_project_of_its_own_profile_for_an_experiment():
    meta = as_loaded(a=dict(cwd='/work/x'), b=dict(cwd='/work/y'))
    rows = [row('same', k, 10 + k, prof='ab'[k % 2]) for k in range(4)]
    mix = lambda ps: experiment.project_mix(rows, meta, ps, 0, 20)
    assert sorted(mix(['a', 'b']).values()) == [50.0, 50.0] and '' not in mix(['a', 'b'])
    assert set(mix(['a'])) | set(mix(['b'])) == set(mix(['a', 'b'])) and len(mix(['a'])) == 1


def test_an_attempt_leaves_out_a_shared_id_by_the_start_of_its_own_session():
    meta = as_loaded(a=dict(started=5.0), b=dict(started=105.0, parent='boss'))
    meta['boss'] = dict(profile='b', started=101.0, parent=None)
    kept, excluded, unscoped = evalharness.scoped([row('same', 0, 110), row('same', 0, 111, prof='b')], 100, 200, meta)
    assert ([r['profile'] for r in kept], [r['profile'] for r in excluded], unscoped) == (['b'], ['a'], 0)
    assert evalharness.preexisting('same:agent-1', 100, meta, 'a') is True and evalharness.preexisting('same:agent-1', 100, meta, 'b') is False


def test_a_failed_attempt_of_another_profile_makes_no_call_a_retry():
    timed = dict(request_id='q', timed=True, first_chunk_at=NOW - 9.5)
    s = optimise.Snapshot.of(rows=[], now=NOW, latency_rows=[
        row('same', 0, NOW - 50, outcome='failed', request_id='q'), row('same', 1, NOW - 10, prof='b', **timed), row('same', 2, NOW - 10, **timed)])
    assert [c['status'] for c in optimise._timed_calls(s)[0]] == ['ok', 'retried']


def test_profile_of_one_session_has_no_calls_of_an_older_one_with_its_id(tmp_path):
    calls = [replace(c, session='same') for c in homes.scenario(1, sessions=1, calls=5, days=1)]
    home = homes.Home(tmp_path / 'root').add('hermes', calls)
    ask = lambda: home.json('profile', '--home', home.home, '--source', 'hermes', '--days', '2', '--session', 'same', '--json')
    alone = {k: v for k, v in ask().items() if k != 'data_trust'}
    home.add('hermes', [replace(c, at=c.at - 6 * DAY) for c in calls], profile='second')
    assert {k: v for k, v in ask().items() if k != 'data_trust'} == alone and len(alone['timeline']) == 5


def test_round_trips_are_the_same_whether_or_not_the_ids_collide():
    rows, results = interleaved()
    got = roundtrip.analyse(rows, results)
    want = roundtrip.analyse(renamed(rows, 'session_id'), renamed(results, 'session'))
    assert (got['follow_up_calls'], got['exposure'], got['tools']) == (want['follow_up_calls'], want['exposure'], want['tools'])


def test_cache_simulation_does_not_charge_one_profile_for_the_other():
    turn = lambda prof, t: dict(session='same', profile=prof, ts=float(t), end=float(t) + 9, text='how is the total worked out',
                                answer=frozenset({'by', 'summing'}), tools=False, first=True)
    rows = [row('same', 0, 12, 1000), row('same', 0, 13, 5000, prof='b')]
    turns = [turn('a', 11), turn('b', 11.5)]
    sim = lambda t, r: cachesim.simulate(t, r, {}, {'m': 1.0}, [1.0])
    assert sim(turns, rows) == sim(renamed(turns, 'session'), renamed(rows, 'session_id'))


def test_optimise_groups_sessions_by_profile(tmp_path):
    home, now = tmp_path / 'h', time.time()
    for prof in ('default', 'coder'):
        led = Ledger(home, prof)
        for i in range(3):
            led.ok('same', now - 3600 + i * 10 + (prof == 'coder'), usage(1000))
        led.write()
    sqlite3.connect(home / 'state.db').close()
    snap = optimise.Snapshot(home, None, 7, now)
    assert sorted(len(v) for v in snap.by_session.values()) == [3, 3]


# --- one request, two sources ------------------------------------------------------------------------------------

def claude_transcript(root, t):
    folder = root / 'projects' / 'p'
    folder.mkdir(parents=True)
    line = dict(type='assistant', requestId='req_1', sessionId='S', timestamp=datetime.fromtimestamp(t, timezone.utc).isoformat(),
                message=dict(id='msg_1', model='m', usage=dict(input_tokens=100, cache_read_input_tokens=0,
                                                               cache_creation_input_tokens=0, output_tokens=10)))
    (folder / 's.jsonl').write_text(json.dumps(line), encoding='utf-8')
    os.utime(folder / 's.jsonl', (t, t))
    return root


def otlp_event(t, name='api_request'):
    text = {'event.name': name, 'request_id': 'req_1', 'session.id': 'S', 'model': 'm'}
    number = dict(input_tokens=100, cache_read_tokens=0, cache_creation_tokens=0, output_tokens=10, duration_ms=1000)
    attrs = [dict(key=k, value=dict(stringValue=v)) for k, v in text.items()]
    attrs += [dict(key=k, value=dict(intValue=str(v))) for k, v in number.items()]
    return otel.map_log(dict(timeUnixNano=str(int(t * 1e9)), attributes=attrs), None)[0]


@pytest.mark.parametrize('transcript_first', [True, False])
def test_a_request_seen_by_transcript_and_otlp_is_counted_once(tmp_path, transcript_first):
    home, t = tmp_path / 'h', time.time() - 7200
    root = claude_transcript(tmp_path / 'cc', t)
    steps = [lambda: claudecode.ingest(root, home), lambda: sdk.record_many([otlp_event(t)], home)]
    for step in (steps if transcript_first else steps[::-1]) * 2:
        step()
    sdk.record_many([otlp_event(t - 60, 'api_error')], home)  # a failed try of the same request is a separate attempt
    db = sqlite3.connect(sdk.ledger_path(home, 'claude-code'))
    rows = db.execute('SELECT outcome, input_tokens, request_id FROM requests ORDER BY outcome').fetchall()
    db.close()
    assert [r[:2] for r in rows] == [('failed', None), ('success', 100)]
    if transcript_first:
        assert rows[1][2] == sdk.request_hash('req_1')  # the transcript row keeps a hash, not the id


# --- a ledger that cannot be read --------------------------------------------------------------------------------

@pytest.fixture
def one_corrupt_ledger(tmp_path):
    home, t = tmp_path / 'h', time.time() - 600
    for prof, prompt in (('default', 1000), ('coder', 900_000)):
        led = Ledger(home, prof)
        led.ok('s', t, usage(prompt))
        led.write()
    for suffix in ('-wal', '-shm'):
        Path(f'{led.path}{suffix}').unlink(missing_ok=True)
    led.path.write_bytes(b'garbage' * 4000)
    return home


def test_a_corrupt_ledger_cannot_turn_a_breach_into_ok(one_corrupt_ledger, capsys):
    rule = cli(capsys, 'check', '--home', one_corrupt_ledger, '--max-day', 5000, '--strict', '--json', code=4)['rules'][0]
    assert rule['status'] == 'unknown' and 'coder could not be read' in rule['reason'] and rule['observed_max'] is None
    assert cli(capsys, 'check', '--home', one_corrupt_ledger, '--max-day', 500, '--json', code=1)['rules'][0]['status'] == 'breach'


@pytest.mark.parametrize('command', ['today', 'week', 'models', 'projects'])
def test_totals_without_a_corrupt_ledger_are_lower_bounds(one_corrupt_ledger, capsys, command):
    d = cli(capsys, command, '--home', one_corrupt_ledger, '--json')
    assert d['unreadable_ledgers'] == ['coder']
    assert (d['total'] if command == 'projects' else d)['weighted_bounds'][1] is None


def test_eval_cost_is_unknown_without_every_ledger(one_corrupt_ledger):
    t = time.time()
    attempts = [dict(task='t', started_at=t - 700, ended_at=t)]
    evalharness.attach_costs(one_corrupt_ledger, attempts, {'t': True}, t - 800)
    assert attempts[0]['cost']['status'] == 'unknown' and attempts[0]['cost']['weighted'] is None


def test_conclusions_are_refused_without_every_ledger(one_corrupt_ledger, tmp_path, capsys):
    results = tmp_path / 'r.jsonl'
    results.write_text(json.dumps(dict(id='t', passed=True, session_id='s')) + '\n', encoding='utf-8')
    assert main(['outcomes', '--home', str(one_corrupt_ledger), '--results', str(results), '--json']) == 3
    assert 'coder could not be read' in capsys.readouterr().err


# --- counterexamples from the independent review -----------------------------------------------------------------

def experiment_report(calls_after, passed_after=30):
    """30 one-session tasks a side. Before: 1 call of 1000 each. After: `calls_after` calls of 400 each."""
    s = 1_000_000.0 + 10 * DAY
    exp = dict(EXP, started_at=s, profiles=['a'], decision=dict(at=s + 5 * DAY, set_at=s, moved=[]))
    rows, tasks = [OLD], []
    for i in range(30):
        rows.append(row(f'b{i}', 0, s - 5 * DAY + 3600 * 4 * i, 1000))
        rows += [row(f'c{i}', k, s + 60 + 3600 * 4 * i + 10 * k, 400) for k in range(calls_after)]
        tasks += [dict(outcomes._task(f'b{i}', True, f'b{i}'), id=f'b{i}'),
                  dict(outcomes._task(f'c{i}', i < passed_after, f'c{i}'), id=f'c{i}')]
    return experiment.report(exp, rows, {}, {}, '.', now=s + 5 * DAY, tasks=tasks)


def test_cheaper_calls_but_more_of_them_is_not_an_improvement():
    one, three = experiment_report(1), experiment_report(3)
    assert one['verdict'].startswith('improved') and 'per call' not in one['verdict']
    assert one['quality']['cost_per_accepted']['diff'] == -600
    assert three['vs_same_length']['rel'] == -0.6  # per call, as before
    assert three['quality']['cost_per_accepted']['diff'] == 200 and three['verdict'] == 'rejected (cost per accepted task rose)'


def test_metadata_of_one_profile_is_not_applied_to_another_with_the_same_id():
    meta = {'same': dict(profile='a', model='big', cwd=None, root='/work/alpha', parent=None, started=None)}
    rows = [row('same', 0, 1, 100), row('same', 0, 2, 200, prof='b')]
    got = {p['project']: p['weighted'] for p in attrib.projects_report(rows, meta)['projects']}
    assert got == {'alpha': 100, 'unmatched (session not in state.db)': 200}
    assert {(s['profile'], s['project']) for s in breakdown.sessions_report(rows, meta)['sessions']} == {('a', 'alpha'), ('b', 'unmatched')}
    alone = attrib.projects_report(rows[1:], meta)['projects']  # not shared: metadata in another profile's state.db still counts
    assert [p['project'] for p in alone] == ['alpha']


def test_model_shares_say_what_they_are_shares_of():
    d = breakdown.models_report([row('s', 0, 1), row('s', 1, 2, known=False, model='other')], {})
    assert d['share_basis'] == 'known usage' and 'shares are of known usage (1 calls unknown)' in breakdown.render_models(d)
    assert breakdown.models_report([row('s', 0, 1)], {})['share_basis'] == 'total'


@pytest.mark.parametrize('hidden', [False, True])
def test_optimise_gives_no_baseline_change_with_unknown_usage(tmp_path, hidden):
    home, now = tmp_path / 'h', time.time()
    led = Ledger(home)
    for k in range(20):
        led.ok('s', now - k * DAY - 3600, usage(1000 if k > 6 else 100))
    if hidden:
        led.ok('s', now - 1800, None)
    led.write()
    sqlite3.connect(home / 'state.db').close()
    ratio = optimise.usage_context(optimise.Snapshot(home, None, 7, now))['baseline']['change_ratio']
    assert ratio is None if hidden else ratio == pytest.approx(-0.9, abs=0.05)


# --- text output -------------------------------------------------------------------------------------------------

def test_text_reports_mark_partial_totals(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 5
    led = Ledger(home)
    led.ok('s', t, usage(1000)), led.ok('s', t + 1, None), led.fail('s', t + 2)
    led.write()

    def text(command):
        assert main([command, '--home', str(home)]) == 0
        return capsys.readouterr().out
    assert 'at least 1,000 weighted units' in text('week') and 'at least 1,000 weighted units' in text('models')
    assert 'weighted at least 1,000' in ' '.join(text('projects').split())
    assert 'rebuilds at least 0' in text('sessions')
    assert '1 calls did not report cache writes' in text('waste') and '1 calls did not report cache writes' in text('week')
    assert 'at least 1,000 input tokens' in text('optimise')


def test_waste_agrees_between_the_digest_and_its_own_report(tmp_path, capsys):
    """A failed attempt just before the rebuild must not hide the idle gap in one report and not the other."""
    home, t = tmp_path / 'h', time.time() - 4000
    led = Ledger(home)
    led.ok('s', t, usage(1000)), led.fail('s', t + 3900), led.ok('s', t + 3905, usage(90_000, 0, 80_000))
    led.write()
    find = lambda fs: [(f['kind'], f['count'], f['tokens']) for f in fs]
    alone = find(cli(capsys, 'waste', '--home', home, '--json')['findings'])
    assert alone == [('idle_gap_cache_rebuilds', 1, 80_000)] == find(cli(capsys, 'week', '--home', home, '--json')['waste'])


# --- counterexamples from the second review ----------------------------------------------------------------------

def test_both_claude_sources_in_one_batch_count_once(tmp_path):
    t = time.time() - 600
    one = dict(agent='claude-code', outcome='success', started_at=t, session_id='s', model='m', input_tokens=100, output_tokens=10,
               cached_input_tokens=0, cache_write_tokens=0)
    pair = [dict(one, event_id='cc-a', request_id=sdk.request_hash('req_1')), dict(one, event_id='otlp-a', request_id='req_1')]
    assert sdk.record_many(pair, tmp_path / 'x') == (1, []) == sdk.record_many(pair[::-1], tmp_path / 'y')


def test_codex_count_is_kept_when_the_newer_record_has_no_usage(tmp_path):
    from test_codex import count, ctx, meta, write
    from test_codex import use as record
    empty = record(1, 'r1')
    empty['payload']['usage'] = None
    write(tmp_path / 'c', [meta(), ctx(), empty, count(1, 110)])
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    rows = sources.load_attempts(tmp_path / 'h')
    assert [(r['input_tokens'], r['cached_input_tokens'], r['output_tokens']) for r in rows] == [(100, 60, 10)]


def test_no_nested_total_stays_exact_without_every_ledger(one_corrupt_ledger, capsys):
    def ends(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in ('weighted_bounds', 'used_bounds') and x:
                    yield x[1]
                elif k != 'sessions':
                    yield from ends(x)
        elif isinstance(v, list):
            for x in v:
                yield from ends(x)
    reports = [cli(capsys, c, '--home', one_corrupt_ledger, '--json') for c in ('today', 'windows', 'trend', 'models', 'projects')]
    reports += [f(one_corrupt_ledger) for f in (dashboard_data.windows, dashboard_data.trend, dashboard_data.models)]
    for d in reports:
        assert d['unreadable_ledgers'] == ['coder'] and list(ends(d)) and set(ends(d)) == {None}
    for f in (dashboard_data.sessions, dashboard_data.anomalies_report):
        assert f(one_corrupt_ledger)['unreadable_ledgers'] == ['coder']
    d = cli(capsys, 'anomalies', '--home', one_corrupt_ledger, '--json', '--fail-on-anomaly', code=4)
    assert d['unreadable_ledgers'] == ['coder']


def test_dashboard_overview_says_when_usage_is_missing(tmp_path):
    home, t = tmp_path / 'h', time.time() - 60
    for prof, u in (('default', usage(100)), ('other', None)):
        led = Ledger(home, prof)
        led.ok('s', t, u)
        led.write()
    week = dashboard_data.overview(home)['week']
    assert (week['weighted'], week['weighted_bounds'], week['unknown_usage_calls'], week['share_basis']) == (100, [100, None], 1, 'known usage')


def test_task_cost_from_a_source_that_hides_failures_is_unclear():
    """Transcripts never show a failed call, so tasks read from them look cheaper than they were."""
    def side(tag, prompt, prefix=''):
        rows = [OLD] + [dict(row(f'{tag}{i}', 0, 100 * i, prompt), event_id=f'{prefix}{tag}{i}') for i in range(20)]
        return outcomes.join([outcomes._task(f'{tag}{i}', True, f'{tag}{i}') for i in range(20)], rows, {})
    cost = lambda b, a: experiment._task_cost(b, a)
    assert cost(side('b', 1000), side('a', 500))['result'] == 'fell'
    assert cost(side('b', 1000, 'cc-'), side('a', 500, 'cc-'))['result'] == 'fell'
    hidden = cost(side('b', 1000), side('a', 500, 'cc-'))
    assert hidden['result'] == 'unclear' and 'transcripts' in hidden['reason']
    assert cost(side('b', 500, 'cc-'), side('a', 1000))['result'] == 'unclear'


def test_task_cost_with_missing_evidence_is_unclear():
    side = lambda cost: [dict(passed=True, session_id=f's{i}', start=None, link='session', rowbounds={(cost, i): (cost + i % 3,) * 3}) for i in range(30)]
    before, after = side(1000), side(500)
    cost = lambda b, a: experiment._task_cost(b, a)['result']
    silent = lambda ts: [dict(ts[0], rowbounds={**ts[0]['rowbounds'], 'silent': (0, float('inf'), float('inf'))}), *ts[1:]]
    assert cost(before, after) == 'fell' and cost(after, before) == 'rose'
    assert cost(before, silent(after)) == 'unclear'  # the after side could be dearer
    assert cost(silent(before), after) == 'fell'  # a dearer before side only helps
    assert cost(before, [dict(after[0], link=None, rowbounds={}), *after[1:]]) == 'unclear'
    assert cost(before, [dict(t, passed=False) for t in after]) == 'unclear'  # no accepted task: undefined, not 0


# --- found on real ledgers ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('now_size, want, text', [(1500, [50, None], 'change is at least +50%'), (100, [-90, None], 'at least -90%')])
def test_week_gives_the_change_that_missing_usage_cannot_alter(tmp_path, capsys, now_size, want, text):
    home, t = tmp_path / 'h', time.time()
    led = Ledger(home)
    led.ok('s', t - 20 * DAY, usage(1))  # the ledger covers all of the earlier week
    led.ok('s', t - 10 * DAY, usage(1000)), led.ok('s', t - 60, usage(now_size)), led.fail('s', t - 30)
    led.write()
    d = cli(capsys, 'week', '--home', home, '--json')
    assert d['change_pct'] is None and d['change_pct_bounds'] == want
    assert main(['week', '--home', str(home)]) == 0 and text in capsys.readouterr().out


def test_projects_says_when_the_list_is_cut():
    rows = [row(f's{i}', 0, i, 100) for i in range(12)]
    meta = {f's{i}': dict(profile='a', model='m', cwd=None, root=f'/w/p{i}', parent=None, started=None) for i in range(12)}
    d = attrib.projects_report(rows, meta)
    assert (len(d['projects']), d['total_projects'], d['total']['weighted']) == (8, 12, 1200)


# --- published schemas -------------------------------------------------------------------------------------------

def unnamed(value, schema, root, path='$'):
    """Fields of a report that its published schema does not describe."""
    if '$ref' in schema:
        return unnamed(value, root['$defs'][schema['$ref'].rsplit('/', 1)[1]], root, path)
    if isinstance(value, list):
        return [e for x in value for e in unnamed(x, schema.get('items', {}), root, f'{path}[]')]
    if not isinstance(value, dict) or 'properties' not in schema:
        return []
    out = []
    for k, x in value.items():
        out += unnamed(x, schema['properties'][k], root, f'{path}.{k}') if k in schema['properties'] else [f'{path}.{k}']
    return out


@pytest.mark.parametrize('name, extra', [('today', ()), ('week', ()), ('models', ()), ('sessions', ()), ('waste', ()),
                                         ('check', ('--max-week', 5000))])
def test_partial_reports_match_their_schemas(one_corrupt_ledger, capsys, name, extra):
    led, t = Ledger(one_corrupt_ledger, 'third'), time.time() - 300
    led.ok('u', t, None), led.fail('u', t + 1), led.ok('v', t + 2, usage(10))
    led.write()
    report = cli(capsys, name, *extra, '--home', one_corrupt_ledger, '--json')
    schema = json.loads((SCHEMAS / f'{name}.json').read_text(encoding='utf-8'))
    assert errors(report, schema, schema) == [] and unnamed(report, schema, schema) == []


# --- counterexamples from the third review -----------------------------------------------------------------------

def codex_inputs(tmp_path, lines):
    from test_codex import ctx, meta, write
    write(tmp_path / 'c', [meta(), ctx(), *lines])
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    return sorted(r['input_tokens'] for r in sources.load_attempts(tmp_path / 'h'))


def test_codex_count_belongs_to_the_record_before_it(tmp_path):
    from test_codex import count
    from test_codex import use as record
    no_id = record(3, 'r2', inp=200)
    no_id['payload']['response_id'] = None
    lines = [record(2, 'r1', inp=100), count(1, 110, (100, 60, 10, 4)),  # stamped before its record: still the same call
             no_id, count(4, 320, (200, 60, 10, 4)),  # its record cannot be stored: the count stands in
             record(5, 'r3', inp=300), count(5, 630, (300, 60, 10, 4))]
    assert codex_inputs(tmp_path, lines) == [100, 200, 300]


def test_codex_record_covers_one_count_only(tmp_path):
    from test_codex import count
    from test_codex import use as record
    lines = [record(1, 'r1', inp=100), count(1, 110, (100, 60, 10, 4)), count(1, 110, (100, 60, 10, 4)),  # repeated
             count(2, 320, (200, 60, 10, 4))]  # a later call that has no record
    assert codex_inputs(tmp_path, lines) == [100, 200]


def test_codex_count_stands_in_for_a_record_the_ledger_rejects(tmp_path):
    from test_codex import count
    from test_codex import use as record
    assert codex_inputs(tmp_path, [record(1, 'r1', inp=5, cached=9), count(1, 110, (100, 60, 10, 4))]) == [100]


@pytest.mark.parametrize('bad_first', [False, True])
def test_codex_stand_in_and_a_good_copy_are_one_call(tmp_path, bad_first):
    from test_codex import count, ctx, meta, write
    from test_codex import use as record
    good = [meta(), ctx(), record(1, 'r1', inp=100), count(1, 110, (100, 60, 10, 4))]
    bad = [meta(), ctx(), record(1, 'r1', inp=5, cached=9), count(1, 110, (100, 60, 10, 4))]
    for name, lines in zip(('rollout-1.jsonl', 'rollout-2.jsonl'), (bad, good) if bad_first else (good, bad)):
        write(tmp_path / 'c', lines, name)
        codex.ingest(tmp_path / 'c', tmp_path / 'h')  # separate runs: the ledger has to catch it
    assert [r['input_tokens'] for r in sources.load_attempts(tmp_path / 'h')] == [100]


def test_codex_unusable_copies_of_one_response_are_one_rejection(tmp_path):
    from test_codex import count, ctx, meta, write
    from test_codex import use as record
    for name in ('rollout-1.jsonl', 'rollout-2.jsonl'):
        write(tmp_path / 'c', [meta(), ctx(), record(1, 'r1', inp=5, cached=9), count(1, 110, (5, 9, 10, 4))], name)
    assert codex.ingest(tmp_path / 'c', tmp_path / 'h')['skipped'] == {'rejected_invalid': 1}


def test_codex_unusable_copy_cannot_displace_a_usable_one(tmp_path):
    from test_codex import count, ctx, meta, write
    from test_codex import use as record
    write(tmp_path / 'c', [meta(), ctx(), record(1, 'r1', inp=5, cached=9), count(1, 110, (5, 9, 10, 4))], 'rollout-1.jsonl')
    write(tmp_path / 'c', [meta(), ctx(), record(1, 'r1', inp=100), count(1, 110, (100, 60, 10, 4))], 'rollout-2.jsonl')
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    assert [r['input_tokens'] for r in sources.load_attempts(tmp_path / 'h')] == [100]


def test_every_mcp_tool_says_when_a_ledger_is_missing(one_corrupt_ledger):
    from tokenscope import mcpserver
    led = Ledger(one_corrupt_ledger, 'third')
    led.ok('u', time.time() - 60, None)
    led.write()
    for name in mcpserver.RUN:
        out = mcpserver.call_tool(one_corrupt_ledger, name, {})
        assert out['content'][0]['text'].startswith('INCOMPLETE'), name
        assert out['structuredContent']['unreadable_ledgers'] == ['hermes'], name
    text = mcpserver.call_tool(one_corrupt_ledger, 'cache_efficiency', {})['content'][0]['text']
    assert 'of calls that reported it' in text and 'cache-write tokens at least 0' in text and 'rebuilds may be missing' in text


def test_optimise_and_profile_name_the_missing_ledger(one_corrupt_ledger, capsys):
    assert cli(capsys, 'optimise', '--home', one_corrupt_ledger, '--json')['notes'][0].startswith('INCOMPLETE: the ledger of coder')
    assert cli(capsys, 'profile', '--home', one_corrupt_ledger, '--json')['unreadable_ledgers'] == ['coder']


# --- partly recorded periods -------------------------------------------------------------------------------------

@pytest.mark.parametrize('age_days, change', [(10, None), (15, 0)])
def test_steady_use_never_reads_as_growth(tmp_path, capsys, age_days, change):
    home, t = tmp_path / 'h', time.time()
    led = Ledger(home)
    for k in range(age_days):
        led.ok('s', t - k * DAY - 600, usage(1000))
    led.write()
    d = cli(capsys, 'week', '--home', home, '--json')
    assert (d['weighted'], d['change_pct'], d['covered'], d['prev_covered']) == (7000, change, True, change is not None)
    if change is None:  # a partly recorded earlier period gives no change figure at all
        assert d['change_pct_bounds'] is None and d['uncovered_profiles'] == ['default']
    else:
        assert d['change_pct_bounds'][0] <= 0 <= d['change_pct_bounds'][1]
    assert main(['week', '--home', str(home)]) == 0
    assert ('does not cover all of the previous period' in capsys.readouterr().out) == (change is None)


def test_check_says_how_much_of_the_window_it_measured(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time()
    led = Ledger(home)
    led.ok('s', t - 2 * DAY, usage(1000)), led.ok('s', t - 60, usage(1000))
    led.write()
    day, week = cli(capsys, 'check', '--home', home, '--max-day', 5000, '--max-week', 5000, '--json')['rules']
    assert (day['status'], day['state']) == ('ok', 'compliant') and 'covered_hours' not in day
    assert (week['status'], week['state'], week['observed_max']) == ('unknown', 'insufficient_coverage', None)  # not ok (#129)
    assert week['covered_hours'] == 48 and 'covers only the last 48 of 168 hours' in week['reason']
