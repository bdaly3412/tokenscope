"""Round trips, cumulative exposure and batching candidates (docs/round-trips.md): values worked out by hand."""

import importlib.util
from pathlib import Path

import pytest

from tokenscope import compressexp, roundtrip
from tokenscope import optimise as op

ROOT = Path(__file__).resolve().parents[1]
W = dict(uncached=1.0, cache_read=0.1, cache_write=1.25, output=5.0)


def call(k, inp, read=0, write=0, sid='s', out=10, profile='coder', **kw):
    return dict(session_id=sid, kind='main', profile=profile, model='m', started_at=100.0 * (k + 1), ended_at=100.0 * (k + 1) + 5,
                input_tokens=inp, output_tokens=out, cached_input_tokens=read, cache_write_tokens=write, **kw)


def res(after, tokens, tool='terminal', later=1, bounded=False, sid='s'):
    """A result that came back after call number `after` (0-based), before the next one."""
    return dict(session=sid, tool=tool, chars=tokens * 4, ts=100.0 * (after + 1) + 50, later_calls=later, bounded=bounded)


def run(calls, results, **kw):
    return roundtrip.analyse(calls, results, weights=W, **kw)


def tool(d, name='terminal'):
    return next(t for t in d['tools'] if t['tool'] == name)


def test_exposure_is_the_retained_size_summed_over_later_calls():
    d = run([call(0, 1000), call(1, 2000), call(2, 3000)], [res(0, 100, later=2)])
    assert tool(d)['exposure']['tokens'] == 200 and d['follow_up_calls'] == 1 and d['main_calls'] == 3


def test_exposure_stops_at_a_recorded_compaction():
    calls = [call(k, 5000) for k in range(5)]
    assert tool(run(calls, [res(0, 100, later=2, bounded=True)]))['exposure']['tokens'] == 200
    assert tool(run(calls, [res(0, 100, later=2)]))['exposure']['tokens'] == 400


def test_exposure_never_exceeds_reported_input_and_the_cut_is_permanent():
    d = run([call(0, 1000), call(1, 500), call(2, 9000)], [res(0, 1000, later=2)])
    assert tool(d)['exposure']['tokens'] == 1000  # 500 (capped) + 500: dropped text does not come back
    assert d['exposure']['calls_capped'] == 1 and d['exposure']['tokens'] <= d['exposure']['input_tokens']


def test_a_new_result_is_never_a_cache_read_and_a_retained_one_mostly_is():
    # first call: 100 new tokens fit in the 400 uncached (300 written, 100 fresh). Second: retained, 900 of 1000 read
    e = tool(run([call(0, 1000), call(1, 1000, read=600, write=300), call(2, 1000, read=900, write=100)], [res(0, 100, later=2)]))['exposure']
    assert (e['cache_read'], e['cache_write'], e['fresh'], e['split_unknown']) == (90, 85, 25, 0)


def test_unreported_cache_is_unknown_not_fresh():
    e = tool(run([call(0, 1000), call(1, 1000, read=None, write=None)], [res(0, 100)]))['exposure']
    assert e['split_unknown'] == 100 and e['fresh'] == 0


def test_parallel_results_share_one_call():
    d = run([call(0, 1000), call(1, 2000)], [res(0, 10), res(0, 10, tool='read_file')])
    assert d['follow_up_calls'] == 1 and d['results_per_step'] == 2
    assert sum(t['follow_up_calls'] for t in d['tools']) == 1


def test_results_that_cannot_be_joined_are_counted():
    d = run([call(0, 1000)], [res(0, 10), res(0, 10, sid='elsewhere')])
    assert (d['results'], d['results_joined'], d['results_without_later_call'], d['results_without_session']) == (2, 0, 1, 1)
    assert d['join_coverage'] == 0 and d['follow_up_share'] == 0


def test_resent_units_leave_out_new_content_and_give_it_the_cache_write():
    # 1000 old tokens of which 900 read from cache; 1100 total, so 100 new. Write 150: 100 new + 50 old; 50 old fresh.
    assert roundtrip.resent_units(call(0, 1000), call(1, 1100, read=900, write=150), W) == pytest.approx(900 * .1 + 50 * 1.25 + 50)
    assert roundtrip.resent_units(call(0, 1000), call(1, 1100, read=None), W) is None
    assert roundtrip.resent_units(call(0, None), call(1, 1100), W) is None


def test_a_run_needs_three_small_single_results_of_one_tool_in_adjacent_calls():
    calls = [call(k, 1000) for k in range(6)]
    b = run(calls, [res(0, 10), res(1, 11), res(2, 10)])['batching']
    assert (b['runs'], b['steps'], b['avoidable_calls']) == (1, 3, 2)
    assert b['ceiling_units'] == 2000  # two calls each re-sending 1000 uncached tokens; the last one stays
    for other in ([res(0, 10), res(1, 11)],                                       # too short
                  [res(0, 10), res(1, 10, tool='read_file'), res(2, 10)],         # another tool between
                  [res(0, 10), res(1, 11), res(3, 10)],                           # a call without a result between
                  [res(0, 10), res(1, 11), res(2, 10), res(1, 12)],               # already parallel
                  [res(0, 10), res(1, 10), res(2, 10)],                           # identical sizes: polling or a repeat
                  [res(0, 10), res(1, 501), res(2, 10)]):                         # a large result
        assert run(calls, other)['batching']['runs'] == 0


def test_ceiling_is_unknown_when_no_candidate_call_reported_cache():
    b = run([call(0, 1000), *(call(k, 1000, read=None, write=None) for k in (1, 2, 3))], [res(0, 10), res(1, 11), res(2, 10)])['batching']
    assert b['avoidable_calls'] == b['calls_unknown'] == 2 and b['ceiling_units'] is None and b['known_units'] is None


def test_a_partial_sum_is_never_called_a_ceiling():
    d = run([call(0, 1000), call(1, 1000), call(2, 1000, read=None), call(3, 1000)], [res(0, 10), res(1, 11), res(2, 10)])
    b = d['batching']
    assert (b['calls_unknown'], b['known_units'], b['ceiling_units'], b['ceiling_share']) == (1, 1000, None, None)
    assert 'not counting 1 calls' in roundtrip.render(d)


def test_calls_of_unknown_usage_cannot_raise_a_share_of_the_window():
    """The run re-sends 2,000 units. A call that reported nothing may have used any amount: no share is known to be
    that large. One that reported its prompt but no cache counters used at most 1,250 more than its output."""
    calls, results = [call(k, 1000) for k in range(5)], [res(0, 10), res(1, 11), res(2, 10)]
    assert run(calls, results)['batching']['known_share'] == round(2000 / 5250, 4)
    b = run(calls[:4] + [call(4, None, out=None)], results)['batching']
    assert (b['known_units'], b['known_share']) == (2000, None) and b['ceiling_share'] == round(2000 / 4200, 4)
    assert run(calls[:4] + [call(4, 1000, read=None, write=None)], results)['batching']['known_share'] == round(2000 / 5500, 4)


def test_sources_without_tool_results_do_not_dilute_the_follow_up_share():
    d = run([call(0, 1000), call(1, 1000)] + [call(k, 1000, sid='codex') for k in range(8)], [res(0, 10)])
    assert (d['main_calls'], d['calls_in_sessions_with_results'], d['follow_up_share']) == (10, 2, 0.5)


def test_profiles_are_shares_of_their_own_use_and_empty_input_renders():
    calls = [call(k, 1000) for k in range(4)] + [call(k, 9000, sid='t', profile='research') for k in range(4)]
    d = run(calls, [res(0, 10), res(1, 11), res(2, 10)])
    p = {x['profile']: x for x in d['profiles']}
    assert p['research']['batching']['runs'] == 0 and p['coder']['batching']['ceiling_share'] == round(2000 / (4 * 1050), 4)
    assert 'not a saving' in roundtrip.render(d) and 'no tool results' in roundtrip.render(run([], []))


# ---- the recommendation ----------------------------------------------------------------------------------------------

def snap(experiments=()):
    now, rows, results = 1_800_000_000.0, [], []
    for s in range(10):
        t0 = now - 86400 + 10_000 * s / 10
        for k in range(4):
            rows.append(dict(event_id=f'{s}-{k}', kind='main', session_id=f's{s}', profile='coder', model='m', started_at=t0 + 100 * k,
                             ended_at=t0 + 100 * k + 5, input_tokens=20_000, output_tokens=50, cached_input_tokens=19_000,
                             cache_write_tokens=1_000, retry_count=0, outcome='success', error_type=None))
            if k < 3:
                results.append(dict(session=f's{s}', tool='terminal', chars=200 + 4 * k, ts=t0 + 100 * k + 50, later_calls=3 - k, bounded=False,
                                    path=None, unreferenced=False))
    return op.Snapshot.of(rows=rows, results=results, now=now, experiments=experiments)


def batching(s):
    return [f for f in op.r15_tool_candidates(s) if 'one per model call' in f['title']]


def exp(recommended, verdict, cost='saves', name='e1'):
    return (name, dict(status='complete', arms={'batch': dict(kind='batch')}, comparisons=[
        dict(arm='batch', recommended=recommended, verdict=verdict, cost_ratio=dict(verdict=cost))]))


def test_batching_candidate_proposes_an_experiment_and_claims_only_a_ceiling():
    f, = batching(snap())
    assert f['status'] == 'experiment' and f['evidence_level'] == 'inferred' and f['impact']['qualifier'] == 'upper_bound'


def test_a_failed_batching_experiment_demotes_the_candidate():
    f, = batching(snap([exp(False, 'quality cost detected')]))
    assert f['status'] == 'observation' and f['observation']['own_experiment'] == dict(outcome='quality cost', name='e1')
    ok, unsure = exp(True, 'non-inferior within margin'), exp(False, 'inconclusive', 'no detectable difference')
    assert batching(snap([ok]))[0]['status'] == batching(snap([unsure]))[0]['status'] == 'experiment'
    newer_failure = [exp(False, 'inconclusive', 'costs more', 'new'), ok]
    assert batching(snap(newer_failure))[0]['observation']['own_experiment'] == dict(outcome='costs more', name='new')


# ---- the experiment ----------------------------------------------------------------------------------------------------

def test_workflow_means_keep_unknown_unknown():
    a = dict(started_at=0.0, ended_at=2.0, cost=dict(calls=2, failed_calls=0, input_tokens=100, cache_read_tokens=60, cache_write_tokens=30, output_tokens=5))
    b = dict(started_at=0.0, ended_at=4.0, cost=dict(calls=4, failed_calls=0, input_tokens=100, cache_read_tokens=None, cache_write_tokens=30, output_tokens=5))
    assert compressexp._workflow([a])['fresh_input_tokens'] == 10
    w = compressexp._workflow([a, b])
    assert w['calls'] == 3 and w['wall_s'] == 3 and w['cache_read_tokens'] is None and w['fresh_input_tokens'] is None


def test_batching_fixture_end_to_end(tmp_path):
    spec = importlib.util.spec_from_file_location('batching_bench', ROOT / 'benchmarks' / 'batching.py')
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    home, path, info = bench.build(tmp_path, 'warm', 1)
    compressexp.run_experiment(home, path, True, False, False, False, log=lambda *_: None)
    r = compressexp.report(home, 'batching-warm', resamples=200)
    by = {(c['arm'], c['task_type']): c for c in r['comparisons']}
    want, calls = bench.expected(info, 'batch', 'independent', 'warm')
    assert by['batch', 'independent']['cost_ratio']['ratio'] == pytest.approx(want, abs=1e-3)
    assert r['arms']['batch']['types']['independent']['per_attempt']['calls'] == calls == 2
    bad = r['arms']['batch-all']['types']['dependent']  # cheaper per attempt, but no attempt is accepted
    assert by['batch', 'independent']['batched'] is True and by['batch', 'dependent']['batched'] is False
    assert bad['pass_rate'] == 0 and bad['cost_per_success'] is None and not by['batch-all', 'dependent']['recommended']


@pytest.mark.usefixtures('after_the_data')
def test_only_the_standalone_page_pays_for_round_trips(tmp_path):
    from tokenscope import dashboard_data, demo, webdash
    home = tmp_path / 'home'
    demo.generate(home, end=1_800_000_000)
    assert 'round_trips' not in dashboard_data.tools(home, now=1_800_000_000)
    page = webdash.ROUTES['tools'][1](home, None, 7, 1_800_000_000)
    assert page['round_trips']['main_calls'] > 0
