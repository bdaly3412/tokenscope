"""#270 and #274: a budget, a routing policy and a re-priced task answer with the calls that are known to be missing.

OpenCode rows and totals go through the real ingest from a synthetic database. One uncached prompt token costs one unit.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_capture import NAME, ingest
from test_json_schemas import SCHEMAS
from test_json_schemas import check as valid
from test_measurement_integrity import DAY, cli

from tokenscope import capture, counterfactual, gate, outcomes, routing, sdk
from tokenscope import route_recommend as rr
from tokenscope.cli import main

SIZES = ('input_tokens', 'cache_write_tokens')


def small_day(tmp_path, beyond, at=600, since=20):
    """One call of 100 tokens `at` seconds ago, in a session whose own total has `beyond` more; recorded for `since` days."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - since * DAY, 1, 0), ('s', now - at, 100, beyond)])
    return home


def resize(home, **columns):
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:
        done = db.execute(f"UPDATE session_capture SET {', '.join(f'{k} = ?' for k in columns)} WHERE session = ?",
                          (*columns.values(), capture.digest('s'))).rowcount
    assert done == 1


def gate_of(capsys, home, *args, code=0):
    d = cli(capsys, 'check', '--home', home, '--json', *args, code=code)
    assert valid(SCHEMAS / 'check.json', d) == []
    return d['rules'][0]


# ---- check -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('beyond, status, code', [(0, 'ok', 0), (500, 'ok', 0), (900, 'ok', 0), (901, 'unknown', 4), (5000, 'unknown', 4)])
def test_a_limit_holds_only_with_the_use_that_was_not_stored(tmp_path, capsys, beyond, status, code):
    home = small_day(tmp_path, beyond)
    r = gate_of(capsys, home, '--max-day', '1000', '--strict', code=code)
    assert (r['status'], r['observed'], r['observed_max']) == (status, 100, 100 + beyond)
    assert (r.get('capture_gap_sessions'), r.get('capture_gap_at_most')) == ((1, beyond) if beyond else (None, None))
    assert ('agent:opencode counted more use in 1 session than its recorded calls hold' in r['reason']) is bool(beyond)
    assert main(['check', '--home', str(home), '--max-day', '1000', '--strict']) == code
    out = capsys.readouterr().out
    assert f'exit {code}' in out and (not beyond or f'up to {beyond:,} units' in out.split('weighted_day', 1)[1])


def test_a_breach_on_recorded_use_stands_beside_a_gap(tmp_path, capsys):
    r = gate_of(capsys, small_day(tmp_path, 5000), '--max-day', '99', code=1)
    assert (r['status'], r['state'], r['observed_max']) == ('breach', 'breach', 5100) and 'counted more use' in r['reason']


def test_a_gap_of_unknown_size_leaves_no_upper_end(tmp_path, capsys):
    home = small_day(tmp_path, 5)
    resize(home, input_tokens=None)
    r = gate_of(capsys, home, '--max-day', '1e12', '--strict', code=4)
    assert (r['status'], r['observed_max'], r['capture_gap_at_most']) == ('unknown', None, None) and 'not known' in r['reason']


def test_a_gap_counts_in_every_window_that_its_session_touches(tmp_path, capsys):
    home = small_day(tmp_path, 5000, at=2 * DAY)
    d = cli(capsys, 'check', '--home', home, '--json', '--max-5h', '1000', '--max-day', '1000', '--max-week', '1000')
    assert {r['rule']: r['status'] for r in d['rules']} == dict(weighted_5h='ok', weighted_day='ok', weighted_week='unknown')
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:  # the session went on until a minute ago
        db.execute('UPDATE session_capture SET last_at = ? WHERE session = ?', (time.time() - 60, capture.digest('s')))
    d = cli(capsys, 'check', '--home', home, '--json', '--max-5h', '1000', '--max-day', '1000', '--max-week', '1000')
    assert {r['status'] for r in d['rules']} == {'unknown'}


def test_a_gap_may_belong_to_any_route_of_its_ledger_and_to_no_other_profile(tmp_path, capsys):
    home = small_day(tmp_path, 5000)
    budgets = dict(routes={'p': {'max_weighted_day': 1000, 'max_weighted_week': 10_000}})
    (home / 'tokenscope').mkdir(exist_ok=True)
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps(budgets), encoding='utf-8')
    d = cli(capsys, 'check', '--home', home, '--json')
    assert [(r['route'], r['rule'], r['status']) for r in d['rules']] == [('p', 'weighted_day', 'unknown'), ('p', 'weighted_week', 'ok')]
    assert all('may be of this route' in r['reason'] for r in d['rules'])
    others = gate.evaluate(home, ['default'], dict(max_weighted_day=1000), time.time())
    assert 'counted more use' not in others[0]['reason'] and 'capture_gap_sessions' not in others[0]


@pytest.mark.parametrize('gap, rebuilds, waste', [
    ((29_999, 29_999), 'ok', 'ok'), ((30_000, 30_000), 'unknown', 'unknown'), ((90_000, 100), 'ok', 'ok'),
    ((90_000, None), 'unknown', 'unknown'), ((None, None), 'unknown', 'unknown')])
def test_a_missing_call_may_be_a_rebuild_if_it_is_large_enough(tmp_path, monkeypatch, gap, rebuilds, waste):
    home = small_day(tmp_path, 5)
    resize(home, **dict(zip(SIZES, gap)))
    whole = {'read': {'s'}}
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': whole})))
    budgets = dict(max_cache_rebuilds_per_day=0, max_waste_tokens_per_day=20_000)
    got = {r['rule']: r for r in gate.evaluate(home, None, budgets, time.time())}
    assert got['cache_rebuilds_per_day']['status'] == rebuilds and got['waste_tokens_per_day']['status'] == waste, got
    assert all('counted more use' in r['reason'] and r['capture_gap_sessions'] == 1 for r in got.values())
    assert gap[0] != 29_999 or all(r['reason'].endswith('too little for a rebuild') for r in got.values())


def test_waste_is_not_known_for_a_session_without_any_stored_call(tmp_path, monkeypatch):
    """Its tool output is not read either, so not even a small gap says that nothing was wasted."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - 20 * DAY, 1, 0), ('s', now - 600, 100, 0), ('lost', now - 600, None, 50)])
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': {'read': {'s'}}})))
    (r, w) = gate.evaluate(home, None, dict(max_cache_rebuilds_per_day=0, max_waste_tokens_per_day=10**9), now)
    assert (r['status'], w['status']) == ('ok', 'unknown') and 'whose waste is not known' in w['reason']


def test_a_larger_gap_never_turns_unknown_or_breach_into_ok(tmp_path, monkeypatch):
    rng, home = random.Random(270), small_day(tmp_path, 5)
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': {'read': {'s'}}})))
    rank, seen = dict(ok=0, unknown=1, breach=1), set()
    for _ in range(40):
        budgets = dict({k: rng.choice((50, 500, 40_000, 200_000)) for k in gate.ROUTE_KEYS}, max_cache_rebuilds_per_day=rng.randint(0, 3),
                       max_waste_tokens_per_day=rng.choice((0, 40_000, 100_000)),
                       routes={'p': {'max_weighted_day': rng.choice((50, 500, 40_000))}})
        a, b = sorted(rng.choice((0, 10, 1000, 35_000, 150_000)) for _ in range(2)), sorted(rng.choice((0, 40, 31_000, 95_000)) for _ in range(2))
        steps = [dict(zip(SIZES, x)) for x in ((0, 0), (a[0], b[0]), (a[1], b[1]), (None, None))]
        before = breached = None
        for size in steps:
            resize(home, **size)
            rules = gate.evaluate(home, None, budgets, time.time())
            seen |= {r['status'] for r in rules}
            now = [rank[r['status']] for r in rules]
            assert before is None or all(x <= y for x, y in zip(before, now)), (budgets, size, rules)
            assert before is None or [r['status'] == 'breach' for r in rules] == breached  # a gap proves no breach
            before, breached = now, [r['status'] == 'breach' for r in rules]
    assert seen == {'ok', 'unknown', 'breach'}


# ---- counterfactual, route simulate, route recommend -------------------------------------------------------------------

MULT = {'m': 1.0, 'x': 0.3}


def tasks_home(tmp_path, beyond, n=30, size=1000):
    """n sessions of one call each, every one an accepted task; each session's own total has `beyond` tokens more."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - 40 * DAY, 1, 0)] + [(f's{i}', now - DAY - 600 * i, size, beyond) for i in range(n)])
    results, policy = tmp_path / 'r.jsonl', tmp_path / 'policy.json'
    results.write_text('\n'.join(json.dumps(dict(id=f't{i}', passed=True, session_id=f's{i}')) for i in range(n)), encoding='utf-8')
    policy.write_text(json.dumps(dict(rules=[dict(when=dict(kind='main'), route_to='x')], default='x')), encoding='utf-8')
    return home, results, policy


def text_of(capsys, *args):
    assert main([str(a) for a in args]) == 0
    return capsys.readouterr().out.split('\n', 1)[1]  # without the data line


@pytest.mark.parametrize('beyond, saving, most', [(0, True, 0), (200, True, 2813), (50_000, False, 703_125)])
def test_route_simulate_sets_the_gap_against_the_saving(tmp_path, capsys, beyond, saving, most):
    """Recorded: 30,000 units, at most 11,250 on x (x 0.3 x 1.25). A missing token costs at most 1.25 x 0.3 x 1.25 there."""
    home, results, policy = tasks_home(tmp_path, beyond)
    args = ('route', 'simulate', policy, '--home', home, '--multipliers', json.dumps(MULT), '--results', results)
    d = cli(capsys, *args, '--json')
    assert (d['saving_established'], d['capture_gap_sessions'], d['capture_gap_simulated_at_most']) == (saving, 30 if beyond else 0, most)
    assert d['actual_units'] == 30_000 and d['change_pct'] == ([None] * 3 if beyond else [-77.5, -70.0, -62.5])
    out = text_of(capsys, *args)
    assert ('the source of 30 sessions counted more use than their recorded calls hold' in out) is bool(beyond)
    assert ('actual at least 30,000 units' in out, 'no saving is established' in out) == (bool(beyond), not saving)


@pytest.mark.parametrize('beyond', [0, 200, 50_000])
def test_counterfactual_says_at_least_for_a_task_with_a_gap(tmp_path, capsys, beyond):
    home, results, _ = tasks_home(tmp_path, beyond)
    args = ('counterfactual', '--to', 'x', '--home', home, '--multipliers', json.dumps(MULT), '--results', results)
    d = cli(capsys, *args, '--json')
    (b,) = d['targets']
    assert b['actual']['per_task'] == 1000 and b['actual']['lower_bound'] is b['cost']['lower_bound'] is bool(beyond)
    assert d['tasks_with_capture_gap'] == b['actual']['tasks_with_capture_gap'] == (30 if beyond else 0)
    assert d['tasks_without_a_known_model'] == (30 if beyond == 50_000 else 0)  # 200 of 1,200 units leave the model in no doubt
    assert (b['cost']['change_vs_actual_pct'][1] is None) is bool(beyond) and ('counted more use' in b['verdict']) is bool(beyond)
    out = text_of(capsys, *args)
    assert ('actual at least 1,000 units/task' in out) is ('30 tasks have use that their source counted' in out) is bool(beyond)


def test_optimise_gives_the_gaps_to_the_counterfactual(tmp_path, capsys, monkeypatch):
    home, results, _ = tasks_home(tmp_path, 200)
    (home / 'tokenscope').mkdir(exist_ok=True)
    tasks = [dict(json.loads(x), recorded_at=time.time()) for x in results.read_text(encoding='utf-8').splitlines()]
    (home / 'tokenscope' / 'outcomes.jsonl').write_text('\n'.join(map(json.dumps, tasks)) + '\n', encoding='utf-8')
    seen, real = [], counterfactual.compare
    monkeypatch.setattr(counterfactual, 'compare', lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    cli(capsys, 'optimise', '--home', home, '--json')
    assert [d['tasks_with_capture_gap'] for d in seen] == [30]


def recommend_home(tmp_path, big=0, small=0, days=1.0):
    """12 sessions on m and 40 accepted tasks on x, at 0.3 of its price. The totals of 3 of the first hold `big` tokens more,
    those of all the others `small`."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - 40 * DAY, 1, 0)] + [(f'b{i}', now - days * DAY - 60 * i, 1000, big if i < 3 else 0) for i in range(12)]
           + [(f'x{i}', now - days * DAY - 60 * i, 500, small) for i in range(40)])
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:
        db.execute("UPDATE requests SET model = 'x' WHERE session_id LIKE 'x%'")
    results = tmp_path / 'r.jsonl'
    results.write_text('\n'.join(json.dumps(dict(id=f't{i}', passed=True, session_id=f'x{i}')) for i in range(40)), encoding='utf-8')
    return home, results


@pytest.mark.parametrize('gap, recommended, reason', [
    ({}, True, None), (dict(big=100), True, 'the saving holds even then'), (dict(big=50_000), False, 'no saving is established'),
    (dict(small=50_000), False, 'x: the recorded quality does not clear the target when use')])
def test_route_recommend_writes_nothing_while_a_gap_could_reverse_it(tmp_path, capsys, gap, recommended, reason):
    home, results = recommend_home(tmp_path, **gap)
    out = tmp_path / 'policy-out.json'
    args = ['route', 'recommend', '--quality-target', '0.7', '--to', 'x', '--home', str(home), '--multipliers', json.dumps(MULT), '--results', str(results),
            '--write', str(out)]
    assert main([*args, '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert (d['recommended'], out.exists()) == (recommended, recommended), d['reasons']
    assert reason is None or any(reason in r for r in d['reasons']), d['reasons']
    text = text_of(capsys, *args, '--force')
    assert reason is None or reason in text


class Args:
    quality_target, to, days, max_candidates, top, token_ratio, no_switch_penalty, profile = 0.7, None, 14, 200, 5, '0.75,1.25', False, None

    def __init__(self, holdout_days):
        self.holdout_days = holdout_days


def row(sid, at, model, size, n=0):
    return dict(profile=NAME, event_id=f'{sid}-{n}', kind='main', session_id=sid, started_at=at, ended_at=at + 1, model=model, outcome='success',
                input_tokens=size, cached_input_tokens=0, cache_write_tokens=0, output_tokens=0, aux_task=None)


def test_a_larger_gap_never_makes_a_recommendation_more_favourable():
    """Random traffic on two dear models, tasks on two cheaper ones, gaps of any session on either side of the holdout cut."""
    rng, now, counted = random.Random(274), 1e9, dict(yes=0, lost=0, simulated=0)
    mult = dict(big=1.0, mid=0.7, low=0.2)
    for _ in range(60):
        rows, tasks = [row('old', now - 40 * DAY, 'big', 1)], []
        for i in range(rng.randint(3, 12)):
            at = now - rng.uniform(0.1, 9.9) * DAY
            rows += [row(f'b{i}', at + 60 * n, 'big', rng.choice((200, 1000, 5000)), n) for n in range(rng.randint(1, 3))]
        good = {m: rng.choice((0.7, 0.95, 1)) for m in ('mid', 'low')}
        for i in range(rng.randint(20, 60)):
            model, at = rng.choice(('mid', 'low', 'low', 'big')), now - rng.uniform(0.1, 9.9) * DAY
            rows.append(row(f't{i}', at, model, rng.choice((300, 900))))
            tasks.append(outcomes._task(f't{i}', rng.random() < good.get(model, 0.9), f't{i}'))
        spans = {r['session_id']: r['started_at'] for r in rows[1:]}
        size = {s: rng.choice((1, 20, 400)) for s in rng.sample(sorted(spans), rng.choice((1, 2, 6)))}
        later = {s: spans[s] + rng.choice((5, 3 * DAY)) for s in size}
        args, policy = Args(rng.choice((None, 3))), routing.parse_policy(dict(rules=[
            dict(when=dict(kind='main', call_index_lt=rng.choice((1, 2, 9))), route_to=rng.choice(('mid', 'low')))]))
        before = None
        for scale in (0, 1, 10, 100, float('inf')):
            gaps = {(NAME, s): (n * scale, spans[s], later[s]) for s, n in size.items()} if scale else {}
            d = rr.recommend(rows, {}, mult, tasks, args, now, gaps=gaps, cold=gaps)
            s = routing.simulate(rows, {}, mult, policy, gaps={k: v[0] for k, v in gaps.items()})
            state = (d['recommended'], s['saving_established'])
            assert before is None or all(x or not y for x, y in zip(before, state)), (scale, size, d['reasons'])
            assert not d['recommended'] or set(r['route_to'] for r in d['policy']['rules']) <= set(d['admissible_targets'])
            counted['lost'] += bool(before and before[0] and not state[0])
            counted['simulated'] += bool(before and before[1] and not state[1])
            counted['yes'] += state[0]
            before = state
    assert min(counted.values()) >= 5, counted


def test_a_gap_reaches_only_the_calls_that_the_policy_could_move():
    rows = [row('s', 100, 'big', 1000), row('s', 200, 'big', 1000, 1), row('other', 150, 'big', 1000)]
    of = lambda when, gaps, **kw: routing.simulate(rows, {}, dict(big=1.0, low=0.2), routing.parse_policy(dict(rules=[dict(when=when, route_to='low')])), gaps=gaps, **kw)
    gap = {(NAME, 's'): 100}
    d = of(dict(profile='elsewhere'), gap)
    assert d['capture_gap_simulated_at_most'] == 0 and 'could move none of it' in routing.gap_text(d) and d['calls_of_unknown_position'] == 0
    d = of(dict(profile=NAME), gap)  # every call moves: 100 x 0.2 x 1.25, and none has to be placed
    assert (d['capture_gap_simulated_at_most'], d['calls_of_unknown_position'], d['saving_established']) == (25, 0, True)
    d = of(dict(kind='main', call_index_lt=2), gap)  # a missing call may come first: both calls of `s` may be later ones
    assert (d['capture_gap_simulated_at_most'], d['calls_of_unknown_position'], d['calls_priced']) == (100, 2, 1)
    d = of(dict(kind='main', call_index_lt=2), gap, switch_penalty=False)
    assert d['capture_gap_simulated_at_most'] == 25


def test_a_recorded_call_may_follow_a_missing_one_that_the_policy_moved():
    """It stays on its model, but finds no cache then: 1,000 x 1.25 in place of 100."""
    rows = [dict(row('s', 100, 'big', 1000), cached_input_tokens=1000), row('s', 200, 'big', 10, 1)]
    policy = routing.parse_policy(dict(rules=[dict(when=dict(kind='main', input_tokens_lt=50), route_to='low')]))
    d = routing.simulate(rows, {}, dict(big=1.0, low=0.2), policy, gaps={(NAME, 's'): 0.0})
    assert d['calls_of_unknown_position'] == 1 and d['unknown_moved']['simulated_at_most'] == 1250
    rows.insert(0, row('s', 50, 'big', 1000, 2))  # also when it is not the first call of its session
    d = routing.simulate(rows, {}, dict(big=1.0, low=0.2), policy, gaps={(NAME, 's'): 0.0})
    assert d['calls_of_unknown_position'] == 1 and d['unknown_moved']['simulated_at_most'] == 1250


def test_a_task_whose_missing_calls_may_lie_past_the_cut_supports_no_model():
    rows = [row(s, at, 'low', 100) for s, at in (('old', -1000), ('early', 100), ('late', 900))]
    split = lambda passed, gaps: [[t['id'] for t in part] for part in rr._split_tasks(
        [outcomes._task(s, passed, s) for s in ('early', 'late')], rows, {}, {}, None, 500, gaps)]
    inside = {(NAME, 'early'): (10, 100, 400), (NAME, 'late'): (10, 600, 950)}
    across = {(NAME, 'early'): (10, 100, 600), (NAME, 'late'): (10, 400, 950)}
    assert split(True, {}) == split(True, inside) == split(False, across) == [['early'], ['late']]  # rejected: it counts against one
    assert split(True, across) == [[], []]


def test_passing_tasks_of_an_unknown_model_cannot_hide_that_the_holdout_contradicts():
    """8 rejected and 2 accepted tasks on low; 40 accepted ones elsewhere, once their model is not established any more."""
    rows = [row(f'l{i}', 100 + i, 'low', 100) for i in range(10)] + [row(f'b{i}', 200 + i, 'big', 100) for i in range(40)]
    rows.append(row('old', -40 * DAY, 'big', 1))
    tasks = [outcomes._task(f'l{i}', i < 2, f'l{i}') for i in range(10)] + [outcomes._task(f'b{i}', True, f'b{i}') for i in range(40)]
    of = lambda gaps: routing.quality_evidence(tasks, rows, {}, dict(big=1.0, low=0.2), ['low'], 0.7, gaps=gaps)['by_model']['low']
    assert of({})['wilson95'][1] < 0.7
    v = of({(NAME, f'b{i}'): (10_000, 0, 1000) for i in range(40)})
    assert v['wilson95'][1] >= 0.7 and v['may_contradict']
