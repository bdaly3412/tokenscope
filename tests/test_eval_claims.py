"""`eval compare` may only claim a direction that the missing numbers could not overturn (docs/measurement.md).

Attempts are priced by the real attribution from a real ledger. A call of N uncached prompt tokens and no output costs N units.
"""
import json
import random
import time

import pytest
from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope import evalharness, experiment
from tokenscope.cli import main


def run_file(home, tmp_path, name, costs, accepted, t0):
    """An eval manifest priced by the real attribution from a real ledger: one call per attempt, `costs[i]` or None units."""
    led = Ledger(home, name)
    for i, c in enumerate(costs):
        led.ok(f'{name}{i}', t0 + 100 * i + 1, None if c is None else usage(c))
    led.write()
    attempts = [dict(task='t', attempt=i, passed=i < accepted, reason='x', started_at=t0 + 100.0 * i, ended_at=t0 + 100.0 * i + 50) for i in range(len(costs))]
    evalharness.attach_costs(home, attempts, {'t': True}, t0 - 1, [name])
    path = tmp_path / f'{name}.json'
    path.write_text(json.dumps(dict(version=1, run_id=name, suite='s', suite_sha256='h', label=name, env={}, started_at=t0, ended_at=t0, started='x',
                                    ended='y', attempts=attempts)), encoding='utf-8')
    return path


def compare_runs(tmp_path, capsys, base, head, accepted=(20, 20), code=0, text=False):
    home, t = tmp_path / 'h', time.time() - DAY
    files = [run_file(home, tmp_path, 'base', base, accepted[0], t), run_file(home, tmp_path, 'head', head, accepted[1], t + 40_000)]
    if text:
        assert main(['eval', 'compare', *map(str, files)]) == code
        return capsys.readouterr().out
    return cli(capsys, 'eval', 'compare', *files, '--json', code=code)


@pytest.mark.parametrize('rest', [2000, None])
def test_attempts_of_unknown_cost_stay_in_the_comparison(tmp_path, capsys, rest):
    """16 x 800 + 4 x 2,000 = 1,040 per attempt against 1,000. Hidden, those four may have used exactly that."""
    r = compare_runs(tmp_path, capsys, [1000] * 20, [800] * 16 + [rest] * 4)
    for metric in ('cost_per_accepted', 'cost_per_attempt'):
        assert r['metrics'][metric]['verdict'] == ('no detectable change' if rest else 'inconclusive')
    if not rest:  # at least 16 x 800 / 20 = 640 per attempt: a fall of at most 36%, and no upper end
        assert r['metrics']['cost_per_attempt']['change_pct_bounds'] == [-36, None]


def test_unknown_attempts_on_the_dear_side_do_not_undo_a_saving(tmp_path, capsys):
    """At least 18 x 1,000 / 20 = 900 per attempt before, 500 after."""
    r = compare_runs(tmp_path, capsys, [1000] * 18 + [None] * 2, [500] * 20)
    assert r['metrics']['cost_per_attempt']['verdict'] == 'improvement'
    r = compare_runs(tmp_path / 'worse', capsys, [500] * 20, [1000] * 18 + [None] * 2, code=1)
    assert r['metrics']['cost_per_attempt']['verdict'] == 'regression'


def test_cheaper_attempts_with_fewer_accepted_are_not_an_improvement(tmp_path, capsys):
    """1,000 x 20 / 20 = 1,000 per accepted attempt; 850 x 20 / 16 = 1,062.5."""
    r = compare_runs(tmp_path, capsys, [1000] * 20, [850] * 20, (20, 16))
    m = r['metrics']
    assert list(m).index('cost_per_accepted') < list(m).index('cost_per_attempt')
    assert (m['cost_per_accepted']['base'], m['cost_per_accepted']['head'], m['cost_per_accepted']['verdict']) == (1000, 1062.5, 'no detectable change')
    assert m['cost_per_attempt']['verdict'] == 'improvement' and r['overall'] != 'improvement'
    out = compare_runs(tmp_path / 'text', capsys, [1000] * 20, [850] * 20, (20, 16), text=True)
    assert out.index('1000 -> 1062.5') < out.index('cost_per_attempt') and 'overall' in out


def test_eval_overall_is_an_improvement_when_accepted_work_is_cheaper(tmp_path, capsys):
    assert compare_runs(tmp_path, capsys, [1000] * 20, [500] * 20)['overall'] == 'improvement'


def test_no_accepted_attempt_has_no_cost_per_accepted(tmp_path, capsys):
    m = compare_runs(tmp_path, capsys, [1000] * 20, [500] * 20, (20, 0), code=1)['metrics']['cost_per_accepted']
    assert m['head'] is None and m['verdict'] == 'inconclusive' and 'accepted' in m['reason']


def test_an_attempt_of_failed_calls_only_is_not_an_attempt_without_calls(tmp_path):
    home, t = tmp_path / 'h', time.time() - DAY
    led = Ledger(home)
    led.fail('a', t + 1, usage=usage(700)), led.fail('b', t + 101)
    led.write()
    attempts = [dict(task='t', started_at=t + 100 * i, ended_at=t + 100 * i + 50) for i in (0, 1)]
    evalharness.attach_costs(home, attempts, {'t': True}, t - 1)
    told, silent = (a['cost'] for a in attempts)
    assert (told['status'], told['weighted'], told['weighted_bounds']) == ('known', 700, [700, 700])
    assert (silent['status'], silent['weighted'], silent['weighted_bounds']) == ('unknown', None, [0, 1_570_000])  # 1M x 1.25 + 64k x 5
    assert 'failed' in silent['reason']


def test_runs_recorded_by_different_sources_are_not_compared(tmp_path, capsys):
    """The base run's calls came from a hook, which shows failures; the head's from a transcript, which cannot."""
    home, t = tmp_path / 'h', time.time() - DAY
    files = [run_file(home, tmp_path, name, [cost] * 20, 20, t + shift) for name, cost, shift in (('base', 1000, 0), ('head', 500, 40_000))]
    run = json.loads(files[1].read_text(encoding='utf-8'))
    assert cli(capsys, 'eval', 'compare', *files, '--json')['overall'] == 'improvement'
    for a in run['attempts']:
        a['cost']['transcript_calls'] = 1
    files[1].write_text(json.dumps(run), encoding='utf-8')
    r = cli(capsys, 'eval', 'compare', *files, '--json')
    assert r['overall'] == r['metrics']['cost_per_attempt']['verdict'] == 'inconclusive' and 'transcripts' in r['metrics']['cost_per_attempt']['reason']


def test_answers_without_a_recorded_first_chunk_block_a_latency_verdict(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - DAY
    files = [run_file(home, tmp_path, name, [100] * 20, 20, t + shift) for name, shift in (('base', 0), ('head', 40_000))]
    for path, seconds in zip(files, (2.0, 1.0)):
        run = json.loads(path.read_text(encoding='utf-8'))
        assert [a['cost']['ttfc_missing'] for a in run['attempts']] == [1] * 20  # these rows carry no stream timing
        for a in run['attempts']:
            a['cost'].update(ttfc_s=[seconds], ttfc_missing=0)
        path.write_text(json.dumps(run), encoding='utf-8')
    assert cli(capsys, 'eval', 'compare', *files, '--json')['metrics']['ttfc_s']['verdict'] == 'improvement'
    run['attempts'][0]['cost'].update(ttfc_s=[], ttfc_missing=1)
    files[1].write_text(json.dumps(run), encoding='utf-8')
    assert cli(capsys, 'eval', 'compare', *files, '--json')['metrics']['ttfc_s']['verdict'] == 'inconclusive'


def test_hiding_a_cost_never_strengthens_a_verdict(monkeypatch):
    """Random runs; then one attempt loses the usage of its failed call, or all of it."""
    monkeypatch.setattr(experiment, 'BOOT', 200)
    rng, seen, changed = random.Random(3), [], 0
    strength = lambda v: (v == 'improvement', v == 'regression')
    judge = lambda b, h: [m['verdict'] for m in (evalharness._cost_metric(b, h, True), evalharness._cost_metric(b, h))]
    for _ in range(150):
        level = rng.choice((.4, .8, 1, 1.3, 2))
        runs = [[dict(passed=rng.random() < rate, cost=dict(status='known', weighted=c, weighted_bounds=[c, c]))
                 for c in (round(3_000_000 * f * rng.uniform(.8, 1.2)) for _ in range(12))]
                for f, rate in ((1, .9), (level, rng.choice((.9, .6))))]
        full = judge(*runs)
        seen += full
        for _ in range(4):
            less = [list(r) for r in runs]
            run, k = rng.choice(less), rng.randrange(12)
            c = run[k]['cost']['weighted']
            run[k] = dict(run[k], cost=rng.choice((dict(status='unknown', weighted=None, weighted_bounds=[0, None]),
                                                   dict(status='known', weighted=c - 1_000_000, weighted_bounds=[c - 1_000_000, c + 570_000]))))
            got = judge(*less)
            changed += got != full
            assert all(x >= y for a, b in zip(full, got) for x, y in zip(strength(a), strength(b))), (full, got)
    assert seen.count('improvement') > 30 and seen.count('regression') > 30 and changed > 50  # otherwise nothing was tested
