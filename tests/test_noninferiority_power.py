"""benchmarks/noninferiority_power.py: the rules it tests are the shipped ones, its method checks out, its report is its own."""
import importlib.util
import json
import math
import random
from pathlib import Path

import pytest

from tokenscope import compressexp, paired

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('noninferiority_power', ROOT / 'benchmarks' / 'noninferiority_power.py')
ni = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ni)
REPORT = json.loads((ROOT / 'benchmarks' / 'reports' / 'noninferiority-power.json').read_text(encoding='utf-8'))


def attempt(passed):
    return dict(passed=passed, cost=dict(status='known', weighted=1.0, weighted_bounds=[1.0, 1.0]))


def test_guarded_rule_is_the_shipped_verdict():
    """The sizes are planned with `guarded`; the report must apply the same rule. `code` is the rule it replaced, still
    simulated for comparison: it is the lower end of the report's `interval95`."""
    rng, seen = random.Random(1), set()
    for i in range(60):
        tasks, runs, margin = rng.choice((9, 12, 40)), rng.choice((1, 2, 4)), rng.choice((0.1, 0.15, 0.3))
        cells = ni.draw(rng, tasks, runs, 0.95, 0.8, rng.choice(('same', 'broken')), margin)
        pairs = {t: [p for n, p in zip(c, ((True, True), (False, True), (True, False), (False, False))) for p in [p] * n] for t, c in enumerate(cells)}
        got = compressexp._compare({t: [(attempt(b), attempt(a)) for b, a in v] for t, v in pairs.items()}, margin, i, 200, 'x')
        d = [(c[1] - c[2]) / runs for c in cells]
        if got['verdict'] not in ('quality cost detected', 'too little data'):
            want = ni.guarded(d, margin)
            assert (got['verdict'] == 'non-inferior within margin') is want
            seen.add(want)
        assert got['quality_bound'] == pytest.approx(ni.bound_guarded(d), abs=1e-4)
        assert ni.guarded(d, margin) is (tasks >= ni.least_tasks(margin) and ni.bound_guarded(d) >= -margin)
        assert got['tasks_for_quality'] == ni.least_tasks(margin)
        assert ni.code_bound(cells, f'{i}:x:q', 200) == pytest.approx(got['interval95'][0], abs=1e-4)
    assert seen == {True, False}


def test_cost_bound_is_the_shipped_interval_and_quantiles_match_references():
    d = [random.Random(3).gauss(-0.2, 0.3) for _ in range(20)]
    assert -ni.bound_t([-x for x in d]) == pytest.approx(math.log(paired.ratio_interval(d)['interval'][1]))
    # scipy.stats.chi2.ppf
    assert ni.chi2_quantile(0.975, 5) == pytest.approx(12.832502, abs=1e-5) and ni.chi2_quantile(0.025, 24) == pytest.approx(12.401150, abs=1e-5)


def test_false_claims_at_the_margin():
    # tasks that always pass, a tenth of all such tasks broken: at 36 tasks the claim is made only when none is in the sample
    assert ni.least_tasks(0.10) == 36 and ni.exact_false_claims(0.10, 36, 1, 'guarded') == pytest.approx(0.9 ** 36)
    # the shipped rule counts attempts: 80 of them over 10 tasks pass whenever no broken task was sampled
    assert ni.exact_false_claims(0.05, 10, 8, 'code', 100) == pytest.approx(0.95 ** 10)
    for m in ni.MARGINS:
        assert max(ni.exact_false_claims(m, n, 1, 'guarded') for n in ni.sizes_for(m)) <= 0.0255
    assert not ni.guarded([0.0] * 35, 0.10) and ni.guarded([0.0] * 36, 0.10)


def test_the_shipped_rule_keeps_its_rate_and_the_one_before_it_did_not():
    """Exact worst cases of the committed report, recomputed where they are: tasks lost at the margin, with and without tasks gained."""
    worst = REPORT['false_claims']['exact']['worst_with_gains']
    assert set(worst) == {str(m) for m in ni.EXACT_MARGINS}
    for margin, rules in worst.items():
        assert rules['guarded']['rate'] <= 0.025 < rules['added_t']['rate']
        for name, rule in (('guarded', ni.guarded), ('added_t', ni.added_t)):
            at = rules[name]
            assert ni.exact_with_gains(float(margin), at['tasks'], rule, ni.GAINS) == pytest.approx(at['rate'], abs=1e-5)
    # without gains it is the plain binomial sum
    assert ni.exact_with_gains(0.05, 100, ni.added_t, (0.0,)) == pytest.approx(ni.exact_false_claims(0.05, 100, 1, 'added_t')) == pytest.approx(0.0371, abs=1e-4)


def test_share_upper_matches_the_exact_binomial_interval():
    assert paired.share_upper(0, 36) == pytest.approx(1 - 0.025 ** (1 / 36)) and paired.share_upper(5, 5) == 1.0
    assert paired.share_upper(1, 100) == pytest.approx(0.054459, abs=1e-5) and paired.share_upper(5, 100) == pytest.approx(0.112835, abs=1e-5)
    for k, n in ((0, 72), (3, 90), (11, 400)):
        assert ni.binomial_below(k, n, paired.share_upper(k, n)) == pytest.approx(0.025, abs=1e-9)
    assert paired.share_upper(1, 50) < paired.share_upper(1.5, 50) < paired.share_upper(2, 50)


@pytest.mark.parametrize('shape', [*ni.NULLS, *ni.SUITE])
def test_every_null_loses_exactly_the_margin(shape):
    rng = random.Random(shape)
    tasks, runs = (40, 400) if shape in ni.SUITE else (4000, 4)  # these tasks: exact in the sample; otherwise on average
    cells = ni.draw(rng, tasks, runs, 0.85, 0.5, shape, 0.10)
    assert sum(c[1] - c[2] for c in cells) / (tasks * runs) == pytest.approx(-0.10, abs=0.015)


def test_pilot_noise_comes_from_the_committed_reports():
    m = ni.measured(*(json.loads((ROOT / 'benchmarks/reports' / f).read_text(encoding='utf-8')) for f in ('batching_pilot.json', 'cce-pilot-reanalysis.json')))
    assert m == REPORT['measured']
    b = m['batching_pilot']
    assert b['run_sd'] == pytest.approx(0.104, abs=1e-3) and b['sd_log_ratio'] == pytest.approx(0.250, abs=1e-3)
    assert b['run_sd_range95'][0] < b['run_sd'] < b['run_sd_range95'][1]


def test_committed_report_is_reproduced_and_a_quick_run_works():
    row = next(r for r in REPORT['false_claims']['cells'] if (r['tasks'], r['runs'], r['shape']) == (24, 1, 'broken'))
    again = ni.quality((24, 1, row['pass_rate'], row['rho'], 'broken', row['margin'], REPORT['reps'], REPORT['boot'], REPORT['seed'], ('guarded', 'plain_t')))
    assert again['guarded'] == pytest.approx(row['guarded'], abs=0.002) and again['plain_t'] == pytest.approx(row['plain_t'], abs=0.002)
    r = ni.build(60, 100, 1, 1, quick=True)
    assert r['model_calls'] == 0 and set(r) == set(REPORT)
    assert r['joint'][0]['both']['0.1'] <= min(r['joint'][0]['cheaper'], r['joint'][0]['no_worse']['0.1'])
