"""A changed price is never read as a changed cost: what is stored says how it was priced (docs/measurement.md, "Stored results").

Attempts are priced by the real attribution from a real ledger. A call of N uncached prompt tokens and no output costs N units
before its multiplier.
"""
import json
import sys
import time

import pytest
from test_compressexp import SAME, TASKS, TYPES, only, synth
from test_findings import BROKEN, DAY, STEADY, World, monitoring, verified
from test_measurement_integrity import Ledger, cli, usage

from tokenscope import compressexp as cx, evalharness as ev, experiment as ex, findings, measure, pricing

T0 = 1_800_000_000
FULL, HALF = (1000, 600, 100, 100), (500, 300, 50, 50)


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    return World(tmp_path / 'home', monkeypatch, capsys)


def limits(home, **multipliers):
    (home / 'tokenscope').mkdir(parents=True, exist_ok=True)
    (home / 'tokenscope' / 'limits.json').write_text(json.dumps({'multipliers': multipliers}), encoding='utf-8')


# --- the version of the rules -------------------------------------------------------------------------------------------

# What each version of the rules stands for. Never change an entry of a released version: add the next one.
VERSIONS = {1: dict(
    weights={'uncached': 1.0, 'cache_read': 0.1, 'cache_write': 1.25, 'output': 5.0},
    thresholds={'measure.CONTEXT_LIMIT': 1_000_000, 'measure.OUTPUT_LIMIT': 64_000, 'compress.REBUILD_READ_SHARE': 0.1,
                'experiment.THRESHOLD': 0.1, 'experiment.MIN_SESSIONS': 30, 'experiment.MIN_SESSIONS_DAYS': 10, 'experiment.MIN_DAYS': 3,
                'experiment.MIX_FLAG': 15.0, 'experiment.CAP': 160_000, 'experiment.IDLE_GAP': 3600, 'experiment.REBUILD_MIN': 30_000,
                'experiment.QUALITY_MIN': 10, 'experiment.QUALITY_MARGIN': 0.1, 'experiment.HOLD_DAYS': 7, 'experiment.SEEN': 0.1,
                'evalharness.MIN_N': 10, 'evalharness.PASS_THRESHOLD': 0.1,
                'compressexp.MIN_TASKS': 10, 'compressexp.MIN_PAIRS': 30, 'compressexp.MIN_EXPOSED': 0.8},
    # (input, output, cache read, cache write), outcome -> [least, most] for a claim: a changed formula shows here
    priced=[((1000, 100, 600, 100), 'success', [985, 985]), ((1000, 100, None, 100), 'success', [715, 1525]),
            ((1000, 100, 600, None), 'success', [960, 1060]), ((None, 100, 600, 100), 'success', [685, None]),
            ((100, 1, 90, 90), 'success', [0, None]), ((None, None, None, None), 'failed', [0, 1_570_000])])}


def drifted():
    """What is not as this version of the rules says, in words."""
    want, now = VERSIONS.get(pricing.RULES), pricing.record({}, [])
    if want is None:
        return [f'VERSIONS has no entry for {pricing.RULES}']
    out = [f'{part} {k}: {want[part].get(k)} -> {now[part].get(k)}' for part in ('weights', 'thresholds')
           for k in sorted({*want[part], *now[part]}) if want[part].get(k) != now[part].get(k)]
    for (i, o, r, w), outcome, span in want['priced']:
        row = dict(input_tokens=i, output_tokens=o, cached_input_tokens=r, cache_write_tokens=w, outcome=outcome)
        got = measure.public(measure.claim_bounds(row, now['weights']))
        out += [] if got == span else [f'{row}: {span} -> {got}']
    return out


def test_a_changed_weight_threshold_or_formula_needs_another_rules_version():
    assert not drifted(), ('stored results cannot be compared across this change. Raise pricing.RULES and add an entry to VERSIONS '
                           '(CONTRIBUTING.md, "Measurement rules version"): ' + '; '.join(drifted()))


@pytest.mark.parametrize('change', ['weight', 'threshold', 'formula'])
def test_the_version_test_notices_a_change(monkeypatch, change):
    if change == 'weight':
        monkeypatch.setitem(pricing.DEFAULT_WEIGHTS, 'output', 4.0)
    elif change == 'threshold':
        monkeypatch.setattr(ex, 'THRESHOLD', 0.05)
    else:
        monkeypatch.setattr(measure, 'failed_ceiling', lambda *a: 1.0)
    assert drifted()


# --- eval ---------------------------------------------------------------------------------------------------------------

def run(home, name, tokens, t0, record=True, model='m', n=20):
    """One run of n attempts with one call each, priced with the limits.json of now. tokens: N uncached, or a tuple for usage()."""
    led = Ledger(home, name)
    for i in range(n):
        led.ok(f'{name}{i}', t0 + 100 * i + 1, usage(*(tokens if isinstance(tokens, tuple) else (tokens,))))
        led.rows[-1][1]['model'] = model
    led.write()
    attempts = [dict(task=f't{i}', attempt=1, passed=True, reason='x', started_at=t0 + 100.0 * i, ended_at=t0 + 100.0 * i + 50) for i in range(n)]
    priced = {}
    ev.attach_costs(home, attempts, {f't{i}': True for i in range(n)}, t0 - 1, [name], priced)
    m = dict(version=1, run_id=name, suite='s', suite_sha256='h', label=name, env={}, started_at=t0, ended_at=t0, started='x', ended='y',
             pricing=priced, attempts=attempts)
    if not record:  # as runs were stored before
        del m['pricing']
        for a in attempts:
            del a['cost']['by_model']
    ev.eval_dir(home).mkdir(parents=True, exist_ok=True)
    (ev.eval_dir(home) / f'{name}.json').write_text(json.dumps(m), encoding='utf-8')
    return m


def two_runs(home, base, head, before=1.0, after=0.5, old=()):
    """`old`: the runs that were stored without a pricing record."""
    t = time.time() - DAY
    limits(home, m=before)
    b = run(home, 'base', base, t, 'base' not in old)
    limits(home, m=after)
    return b, run(home, 'head', head, t + 40_000, 'head' not in old)


def verdicts(r):
    return {r['metrics'][k]['verdict'] for k in ('cost_per_accepted', 'cost_per_attempt')}


def test_a_changed_multiplier_alone_is_no_improvement(tmp_path, capsys):
    """#276: the same tokens in both runs, and the multiplier of the model went from 1.0 to 0.5 in between."""
    b, h = two_runs(tmp_path, 2000, 2000)
    assert (b['attempts'][0]['cost']['weighted'], h['attempts'][0]['cost']['weighted']) == (2000, 1000)
    r = cli(capsys, 'eval', 'compare', 'base', 'head', '--home', tmp_path, '--json')
    assert r['overall'] == 'no detectable change' and verdicts(r) == {'no detectable change'}
    assert (r['metrics']['cost_per_accepted']['base'], r['metrics']['cost_per_accepted']['head']) == (1000, 1000)
    assert r['pricing']['status'] == pricing.AGAIN and 'multipliers of head' in r['pricing']['note'] and 'm: 1 and 0.5' in r['pricing']['note']
    assert 'pricing: every run was priced again' in ev.render(r)


@pytest.mark.parametrize('head, want', [(1000, 'improvement'), (4000, 'regression')])
def test_a_real_change_is_still_found_at_one_set_of_prices(tmp_path, head, want):
    r, _ = ev.compare_runs(*two_runs(tmp_path, 2000, head, before=0.5, after=1.0))
    assert verdicts(r) == {want} and r['pricing']['status'] == pricing.AGAIN


def test_a_lower_price_does_not_hide_a_regression(tmp_path):
    """Twice the tokens at half the price read as no change."""
    r, code = ev.compare_runs(*two_runs(tmp_path, 1000, 2000))
    assert verdicts(r) == {'regression'} and code == 1


def test_runs_priced_alike_are_left_as_stored(tmp_path):
    r, _ = ev.compare_runs(*two_runs(tmp_path, 2000, 1000, before=0.5))
    assert r['pricing'] == dict(status=pricing.SAME, note=None) and verdicts(r) == {'improvement'}


def test_a_multiplier_of_a_model_that_neither_run_used_changes_nothing(tmp_path):
    t = time.time() - DAY
    b = run(tmp_path, 'base', 2000, t)
    limits(tmp_path, other=3.0)
    r, _ = ev.compare_runs(b, run(tmp_path, 'head', 1000, t + 40_000))
    assert r['pricing'] == dict(status=pricing.SAME, note=None) and verdicts(r) == {'improvement'}


def test_another_model_in_each_run_is_priced_with_one_set(tmp_path):
    """Both multipliers were halved between the runs. The base's model is not in the head, so only the whole map can price it."""
    t = time.time() - DAY
    limits(tmp_path, big=4.0, small=4.0)
    b = run(tmp_path, 'base', 2000, t, model='big')
    limits(tmp_path, big=2.0, small=2.0)
    h = run(tmp_path, 'head', 2000, t + 40_000, model='small')
    r, _ = ev.compare_runs(b, h)
    assert verdicts(r) == {'no detectable change'} and r['metrics']['cost_per_attempt']['base_median'] == 4000
    del b['pricing'], h['pricing']  # then nothing says what the head's prices made of the base's model
    r, _ = ev.compare_runs(b, h)
    assert r['pricing']['status'] == pricing.UNKNOWN and verdicts(r) == {'inconclusive'}


def test_unknown_usage_stays_unknown_when_it_is_priced_again(tmp_path):
    b, h = two_runs(tmp_path, 2000, 2000)
    for m, mult in ((b, 1.0), (h, 0.5)):  # one attempt without rows, one with a partly known call
        m['attempts'][0]['cost'].update(status='unknown', weighted=None, weighted_bounds=[0, None], by_model=[])
        m['attempts'][1]['cost'].update(status='unknown', weighted=None, weighted_bounds=[100 * mult, None],
                                        by_model=[dict(model='m', multiplier=mult, weighted=None, least=100, most=None)])
    status, _, (ab, ah) = ev.priced_alike(b, h)
    assert status == pricing.AGAIN
    for costs in ([a['cost'] for a in x] for x in (ab, ah)):
        assert costs[0]['weighted_bounds'] == [0, None] and costs[1]['weighted_bounds'] == [50, None] and costs[1]['weighted'] is None
    assert b['attempts'][1]['cost']['weighted_bounds'] == [100, None], 'the stored run is not touched'


def test_use_without_a_known_model_is_priced_again_too(tmp_path):
    """A capture gap is priced at the dearest multiplier, so another one changes the most that an attempt can have used."""
    b, h = two_runs(tmp_path, 2000, 2000, before=2.0, after=4.0)
    for m, most in ((b, 2.0), (h, 4.0)):
        c = m['attempts'][0]['cost']
        c.update(capture_gap=100 * most, weighted_bounds=[c['weighted'], c['weighted'] + 100 * most])
    _, _, (ab, ah) = ev.priced_alike(b, h)
    assert ab[0]['cost']['weighted_bounds'] == ah[0]['cost']['weighted_bounds'] == [8000, 8400] and ab[0]['cost']['capture_gap'] == 400


@pytest.mark.parametrize('part, change, says', [
    ('weights', {'output': 4.0}, 'token weight output: 5.0 and 4.0'),
    ('thresholds', {'experiment.THRESHOLD': 0.2}, 'threshold experiment.THRESHOLD: 0.1 and 0.2'),
    ('readers', {'hermes': 2}, 'version of the reader hermes: 1 and 2'), ('rules', 2, 'measurement rules version 1 and 2')])
def test_runs_under_other_rules_get_no_verdict_on_cost_and_the_reason(tmp_path, capsys, part, change, says):
    b, h = two_runs(tmp_path, 2000, 500, after=1.0)
    h['pricing'][part] = change if part == 'rules' else {**h['pricing'][part], **change}
    (ev.eval_dir(tmp_path) / 'head.json').write_text(json.dumps(h), encoding='utf-8')
    r = cli(capsys, 'eval', 'compare', 'base', 'head', '--home', tmp_path, '--json', '--strict', code=4)
    m = r['metrics']['cost_per_accepted']
    assert verdicts(r) == {'inconclusive'} and says in m['reason'] and r['pricing']['status'] == pricing.DIFFERENT
    assert (m['base'], m['head']) == (2000, 500) and r['metrics']['pass_rate']['verdict'] == 'no detectable change'


def test_the_tokenscope_version_alone_withholds_nothing(tmp_path):
    b, h = two_runs(tmp_path, 2000, 1000, after=1.0)
    h['pricing'].update(tokenscope='99.0', readers={'codex': 9})  # and a reader that only one run used is no difference between them
    assert verdicts(ev.compare_runs(b, h)[0]) == {'improvement'}


@pytest.mark.parametrize('old', [('base',), ('head',), ('base', 'head')], ids='+'.join)
def test_a_run_from_before_is_priced_from_its_stored_tokens(tmp_path, old):
    r, _ = ev.compare_runs(*two_runs(tmp_path, FULL, FULL, old=old))
    assert verdicts(r) == {'no detectable change'} and r['pricing']['status'] == pricing.AGAIN


def test_runs_from_before_whose_tokens_show_one_price_keep_their_verdict(tmp_path):
    r, _ = ev.compare_runs(*two_runs(tmp_path, 2000, 1000, after=1.0, old=('base', 'head')))
    assert verdicts(r) == {'improvement'} and 'not recorded' in r['pricing']['note'] and r['pricing']['status'] == pricing.SAME


def test_an_old_attempt_of_unknown_cost_is_never_priced_as_nothing(tmp_path):
    """Its failed call may have used up to a full context. Nothing stored says of which model, so the run cannot be priced again."""
    b, h = two_runs(tmp_path, 2000, 2000, old=('head',))
    h['attempts'][0]['cost'].update(status='unknown', weighted=None, weighted_bounds=[0, 785_000])
    status, _, (_, ah) = ev.priced_alike(b, h)
    assert status == pricing.UNKNOWN and ah[0]['cost']['weighted_bounds'] == [0, 785_000]


@pytest.mark.parametrize('lost', ['models', 'input_tokens', 'two models'])
def test_pricing_not_recorded_gives_the_figures_and_no_verdict(tmp_path, lost):
    b, h = two_runs(tmp_path, 2000, 1000, after=1.0, old=('base',))
    for a in b['attempts']:
        a['cost'].update({'models': ['m', 'n']} if lost == 'two models' else {lost: None})
    r, code = ev.compare_runs(b, h)
    m = r['metrics']['cost_per_accepted']
    assert verdicts(r) == {'inconclusive'} and code == 0 and r['overall'] == 'inconclusive'
    assert (m['base'], m['head']) == (2000, 1000) and 'pricing not recorded in base' in m['reason'] and 'Make these runs again' in m['reason']


@pytest.mark.parametrize('bad', [
    lambda m: m.update(pricing=None), lambda m: m['pricing'].pop('weights'), lambda m: m['pricing']['multipliers'].update(m='0.5'),
    lambda m: m['pricing']['multipliers'].update(m=0), lambda m: m['attempts'][0]['cost'].update(by_model=[{}]),
    lambda m: m['attempts'][0]['cost']['by_model'][0].update(least=None)])
def test_a_damaged_record_is_an_unreadable_manifest(tmp_path, bad):
    m = run(tmp_path, 'base', 2000, time.time() - DAY)
    assert ev.load_manifest(tmp_path, 'base') == m
    bad(m)
    (ev.eval_dir(tmp_path) / 'base.json').write_text(json.dumps(m), encoding='utf-8')
    with pytest.raises(ev.SuiteError):
        ev.load_manifest(tmp_path, 'base')


@pytest.mark.parametrize('huge', ['Infinity', '1e999', '1' + '0' * 400])
def test_a_multiplier_without_a_size_never_makes_a_finished_run_unreadable(tmp_path, capsys, huge):
    """JSON files may say Infinity. No report weighs with it, so it is not in the record either: a record of it could not be read
    again, and an experiment would lose every run made since."""
    suite = tmp_path / 'suite.json'
    suite.write_text(json.dumps(dict(suite='s', config=dict(label='l'), tasks=[dict(id='t', cmd=[sys.executable, '-c', 'pass'])])), encoding='utf-8')
    exp = tmp_path / 'exp.json'
    exp.write_text(json.dumps(dict(experiment='x', suite='suite.json', baseline='a', arms=[dict(label='a'), dict(label='b')], blocks=1)), encoding='utf-8')
    limits(tmp_path, opus=2.0)
    path = tmp_path / 'tokenscope' / 'limits.json'
    path.write_text(path.read_text(encoding='utf-8').replace('}}', f', "sonnet": {huge}}}}}'), encoding='utf-8')
    for _ in range(2):  # the second one skips what is there
        assert cx.run_experiment(tmp_path, exp, True, False, False, False, log=lambda x: None)['status'] == 'complete'
    assert ev.load_manifest(tmp_path, 'x.a.b0')['pricing']['multipliers'] == {'opus': 2.0}
    assert not cx.report(tmp_path, 'x')['missing_runs']


def test_eval_run_stores_the_record_and_nothing_private(tmp_path):
    limits(tmp_path, opus=5.0)
    suite = tmp_path / 'private-folder.json'
    suite.write_text(json.dumps(dict(suite='s', config=dict(label='l'), tasks=[dict(id='t', cmd=[sys.executable, '-c', 'pass'], llm=False)])), encoding='utf-8')
    p = ev.run_suite(tmp_path, suite)['pricing']
    assert set(p) == {'rules', 'tokenscope', 'weights', 'multipliers', 'thresholds', 'readers'} and p['multipliers'] == {'opus': 5.0}
    assert pricing.valid(p) and str(tmp_path) not in json.dumps(p) and p['tokenscope'] not in ('', 'unknown')


# --- compress-experiment ------------------------------------------------------------------------------------------------

def resumed(home, base, arm, change=None):
    """12 tasks x 3 blocks. The multiplier becomes `change` after the third of the six runs, as when a stopped experiment is resumed."""
    synth(home, {'a': (SAME, 1.0), 'b': (SAME, 1.0)}, TASKS, TYPES)
    led = Ledger(home)
    order = sorted((home / 'tokenscope' / 'eval').glob('x1.*.json'), key=lambda p: (p.stem.rpartition('.b')[2], p.stem))
    runs = [json.loads(p.read_text(encoding='utf-8')) for p in order]
    for n, r in enumerate(runs):
        for i, a in enumerate(r['attempts']):
            a['started_at'], a['ended_at'] = T0 + 1000 * n + 10 * i, T0 + 1000 * n + 10 * i + 5
            scale = 1 + 0.01 * i + (0.02 * (i % 4) if r['label'] == 'b' else 0)  # the pairs must not all be equal
            led.ok(f's{n}.{i}', a['started_at'] + 1, usage(*(round(x * scale) for x in (base if r['label'] == 'a' else arm))))
    led.write()
    for n, (p, r) in enumerate(zip(order, runs)):
        limits(home, m=1.0 if n < 3 or change is None else change)
        r['pricing'] = {}
        ev.attach_costs(home, r['attempts'], dict.fromkeys(TASKS, True), T0, priced=r['pricing'])
        p.write_text(json.dumps(r), encoding='utf-8')
    return order, runs


@pytest.mark.usefixtures('after_the_data')
@pytest.mark.parametrize('arm, recommended', [(FULL, False), (HALF, True)])
def test_a_resumed_experiment_is_priced_again(tmp_path, arm, recommended):
    """Whatever the multiplier did on the way, the report is that of an experiment in which it never changed."""
    resumed(tmp_path / 'still', FULL, arm)
    resumed(tmp_path / 'moved', FULL, arm, change=0.5)
    still, moved = (cx.report(tmp_path / x, 'x1', resamples=300) for x in ('still', 'moved'))
    s, m = only(still), only(moved)
    assert (still['pricing']['status'], moved['pricing']['status']) == (pricing.SAME, pricing.AGAIN)
    assert m['cost_ratio']['ratio'] == pytest.approx(s['cost_ratio']['ratio'], abs=1e-4) and m['cost_ratio']['verdict'] == s['cost_ratio']['verdict']
    assert m['cost_change']['relative_change'] == pytest.approx(s['cost_change']['relative_change'], abs=1e-4)
    assert m['recommended'] is s['recommended'] is recommended
    assert 'pricing: every run was priced again' in cx.render(moved) and 'pricing:' not in cx.render(still)


@pytest.mark.usefixtures('after_the_data')
@pytest.mark.parametrize('base, arm', [(FULL, HALF), (HALF, FULL)])
def test_an_experiment_whose_runs_followed_other_rules_shows_no_direction(tmp_path, base, arm):
    order, runs = resumed(tmp_path, base, arm)
    runs[-1]['pricing']['rules'] = 2
    order[-1].write_text(json.dumps(runs[-1]), encoding='utf-8')
    r = cx.report(tmp_path, 'x1', resamples=300)
    c = only(r)
    assert not c['recommended'] and c['cost_ratio']['verdict'] == 'inconclusive' and not c['cost_change']['eligible'] and c['cost_ratio']['ratio']
    assert 'rules version 1 and 2' in c['priced_differently'] and 'not priced alike' in cx.render(r) and r['recommendations']['code'] is None
    assert c['verdict'] == 'non-inferior within margin', 'quality has no price'


@pytest.mark.parametrize('part, change, says', [
    ('rules', 2, 'measurement rules version 1 and 2'), ('thresholds', {'experiment.THRESHOLD': 0.2}, 'threshold experiment.THRESHOLD: 0.1 and 0.2'),
    ('weights', {'output': 4.0}, 'token weight output: 5.0 and 4.0'), ('readers', {'hermes': 2}, 'version of the reader hermes: 1 and 2')])
def test_no_quota_is_spent_on_runs_that_cannot_be_compared_with_the_finished_ones(tmp_path, monkeypatch, part, change, says):
    """TokenScope was updated between two arm-blocks: the cost of the runs still to come would never get a verdict."""
    (tmp_path / 's.json').write_text(json.dumps(dict(suite='s', config=dict(label='l'), tasks=[
        dict(id='t', cmd=[sys.executable, '-c', 'pass'])])), encoding='utf-8')
    exp = tmp_path / 'exp.json'
    exp.write_text(json.dumps(dict(experiment='x', suite='s.json', baseline='a', arms=[dict(label='a'), dict(label='b')], blocks=1, cooldown_s=1)), encoding='utf-8')
    run_it = lambda **kw: cx.run_experiment(tmp_path, exp, True, False, False, False, log=lambda x: None, **kw)  # noqa: E731

    def stop(seconds):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        run_it(sleep=stop)
    path = tmp_path / 'tokenscope' / 'eval' / 'x.a.b0.json'
    m = json.loads(path.read_text(encoding='utf-8'))
    m['pricing']['readers'] = {'hermes': 1}
    path.write_text(json.dumps(m), encoding='utf-8')
    with monkeypatch.context() as updated:
        if part == 'rules':
            updated.setattr(pricing, 'RULES', change)
        else:
            target = pricing.READERS if part == 'readers' else pricing.DEFAULT_WEIGHTS if part == 'weights' else None
            for k, v in change.items():
                updated.setattr(ex, 'THRESHOLD', v) if target is None else updated.setitem(target, k, v)
        with pytest.raises(cx.ExpError, match='No attempt was started') as refused:
            run_it(sleep=lambda s: None)
    assert says in str(refused.value) and 'x.a.b0' in str(refused.value) and not (path.parent / 'x.b.b0.json').exists()
    run_it(sleep=lambda s: None)  # the version it began with goes on
    monkeypatch.setattr(pricing, 'RULES', 2)
    run_it()  # nothing is left to run, so nothing is refused


# --- does an improvement still hold? ------------------------------------------------------------------------------------

@pytest.mark.parametrize('after, want', [(STEADY, 'holds'), (BROKEN, 'no_longer_holds')])
def test_a_changed_multiplier_never_changes_whether_an_improvement_holds(world, after, want):
    fid, _ = verified(world)
    world.work(after, days=2.0, n=60)
    model = next(r['model'] for r in findings.sources.load_attempts(world.home))
    state, m = monitoring(world, fid)
    assert m['result'] == want and not any('limits.json' in n for n in m['notes'])
    for multiplier in (0.1, 10.0):
        limits(world.home, **{model: multiplier})
        state_, m_ = monitoring(world, fid)
        assert (state_, m_['result'], m_['reason'], m_['rel']) == (state, want, m['reason'], m['rel'])
        assert any('limits.json has others now' in n for n in m_['notes'])


def rewrite(world, change):
    """The result line of the log with its kept numbers changed, and a checksum that fits."""
    path = findings.log_path(world.home)
    lines = [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]
    for o in lines:
        if o['event'] == 'result':
            change(o['kept'])
            o['sum'] = findings._sum(o)
    path.write_text(''.join(json.dumps(o) + '\n' for o in lines), encoding='utf-8')


@pytest.mark.parametrize('after, passed, want', [(STEADY, 'all', 'cannot_tell'), (BROKEN, 'all', 'cannot_tell'), (STEADY, 0, 'no_longer_holds')])
def test_a_kept_result_that_cannot_be_priced_says_nothing_about_cost(world, after, passed, want):
    """The pass rate has no price: a fall of it still ends the improvement."""
    fid, _ = verified(world)
    world.work(after, days=2.0, n=60, passed=passed)
    for change, says in ((lambda k: k['pricing'].update(rules=0), 'rules version 0 and 1'), (lambda k: k.pop('pricing'), 'pricing not recorded')):
        rewrite(world, change)
        m = monitoring(world, fid)[1]
        assert m['result'] == want
        assert want == 'no_longer_holds' or says in m['reason'] and 'new experiment' in m['reason']


def test_a_damaged_pricing_record_withholds_the_verdict(world):
    fid, _ = verified(world)
    rewrite(world, lambda k: k['pricing'].pop('multipliers'))
    assert world.life(fid)['state'] == 'withheld'


def test_a_result_kept_with_its_experiment_says_how_it_was_priced(world):
    limits(world.home, zz=2.0)
    fid, _ = verified(world)
    exps = json.loads(world.store.read_text(encoding='utf-8'))
    kept = exps['experiments'][0]['result'].pop('pricing')
    assert kept['multipliers'] == {'zz': 2.0} and pricing.valid(kept)
    world.store.write_text(json.dumps(exps), encoding='utf-8')  # one that an earlier version kept is still listed
    d = json.loads(world.cli('history', '--home', world.home, '--store', world.store, '--days', '7', '--json'))
    assert [e['name'] for e in d['experiments']] == [f'{fid.lower()}-1']


def test_a_suite_run_again_is_judged_at_one_set_of_prices(world):
    """Dearer by its multiplier alone: the change did not stop working."""
    world.work(BROKEN)
    fid, t = world.found()['id'], world.now
    world.now = t + 200_000
    for k, (name, tokens, mult) in enumerate((('b', 1000, 1.0), ('h1', 500, 1.0), ('h2', 500, 3.0))):
        limits(world.home, m=mult)
        m = run(world.home, name, tokens, t + 40_000 * k, n=60)
        m['label'] = 'base' if name == 'b' else 'new'
        ev._manifest_path(world.home, name).write_text(json.dumps(m), encoding='utf-8')
    for name in ('h1', 'h2'):
        world.experiment('link', fid, '--eval', 'b', name)
    first, second = world.life(fid)['experiments']
    assert first['state'] == second['state'] == 'verified' and first['monitoring']['result'] == 'holds'


# --- what makes a record whole, and two records different -------------------------------------------------------------

@pytest.mark.parametrize('broken', [
    lambda r: {k: v for k, v in r.items() if k != 'thresholds'}, lambda r: dict(r, rules='1'), lambda r: dict(r, readers=[]),
    lambda r: dict(r, weights={k: v for k, v in r['weights'].items() if k != 'output'}), lambda r: dict(r, multipliers={'m': 0}),
    lambda r: dict(r, thresholds=dict(r['thresholds'], extra='1')), lambda r: None])
def test_a_record_that_is_not_whole_is_not_valid(broken):
    rec = pricing.record({'m': 2.0}, ['default'])
    assert pricing.valid(rec) and pricing.valid(dict(rec, more=1)) and not pricing.valid(broken(rec))


def test_a_threshold_that_only_one_record_has_is_a_difference_and_a_reader_only_one_used_is_not():
    a, b = pricing.record({}, ['default']), pricing.record({}, ['agent:codex'])
    assert pricing.differences(a, b) == []
    assert pricing.differences(a, dict(a, thresholds=dict(a['thresholds'], new=1))) == ['threshold new: none and 1']


def attempts(multiplier=1.0, gap=False):
    cost = dict(status='known', weighted=1000 * multiplier, input_tokens=1000, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                models=['m'], failed_unknown_calls=0, **(dict(capture_gap=5.0) if gap else {}))
    return [dict(cost=cost)]


@pytest.mark.parametrize('runs, status', [
    # no record at all: the stored tokens show the multipliers, but not what unseen use was priced with
    ([('old', None, attempts()), ('older', None, attempts())], pricing.SAME),
    ([('old', None, attempts(2.0)), ('older', None, attempts())], pricing.AGAIN),
    ([('old', None, attempts(2.0, gap=True)), ('older', None, attempts(gap=True))], pricing.UNKNOWN)])
def test_runs_without_any_record(runs, status):
    assert pricing.align(runs)[0] == status


def test_the_words_name_the_model_and_both_prices():
    rec = lambda m: pricing.record({'m': m}, ['default'])
    status, words, again = pricing.align([('base', rec(2.0), attempts(2.0)), ('head', rec(4.0), attempts(4.0))])
    assert status == pricing.AGAIN and 'multipliers of head' in words and '(m: 2 and 4)' in words
    assert [a[0]['cost']['weighted'] for a in again] == [4000, 4000]
