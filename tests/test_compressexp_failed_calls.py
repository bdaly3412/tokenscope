"""A failed call that reported no usage gives a compression experiment no direction: rows go through the real writer into
a ledger, eval cost attribution, the paired report and recommendation R12. The additive change, the paired ratio and the
price corners are asserted separately: `recommended` needs all of them, so one path alone could regress unseen."""
import json

import pytest
from test_compressexp import SAME, TASKS, TYPES, only, synth
from test_measurement_integrity import Ledger, cli, usage

from tokenscope import compressexp as cx

T0 = 1_800_000_000
pytestmark = pytest.mark.usefixtures('after_the_data')
# prompt, cache read, cache write, output: a configuration that halves every token class is cheaper at every price
FULL, HALF = (1000, 600, 100, 100), (500, 300, 50, 50)


def experiment(tmp_path, base, arm, failed=None, legacy=False):
    """12 tasks x 3 blocks, one answered call per attempt, costs attributed from the ledger as `eval run` does.
    `failed` ('a' or 'b') adds one failed call without usage to the first attempt of that arm. `legacy` writes the cost
    blocks as manifests did before they held `weighted_bounds`."""
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 1.0), 'b': (SAME, 1.0)}, TASKS, TYPES)  # schedule and manifests; costs are replaced below
    led, runs = Ledger(home), []
    for n, path in enumerate(sorted((home / 'tokenscope' / 'eval').glob('x1.*.json'))):
        run = json.loads(path.read_text(encoding='utf-8'))
        for i, a in enumerate(run['attempts']):
            a['started_at'], a['ended_at'] = T0 + 1000 * n + 10 * i, T0 + 1000 * n + 10 * i + 5
            scale = 1 + 0.01 * i + (0.02 * (i % 4) if run['label'] == 'b' else 0)  # the pairs must not all be equal
            led.ok(f's{n}.{i}', a['started_at'] + 1, usage(*(round(x * scale) for x in (base if run['label'] == 'a' else arm))))
            if run['label'] == failed and i == 0 and path.stem.endswith('.b0'):
                led.fail(f's{n}.{i}', a['started_at'] + 2)
        runs.append((path, run))
    led.write()
    cx.ev.attach_costs(home, [a for _, run in runs for a in run['attempts']], dict.fromkeys(TASKS, True), T0)
    for path, run in runs:
        for a in run['attempts'] if legacy else ():
            a['cost'].pop('weighted_bounds', None), a['cost'].pop('weighted_max', None)
        path.write_text(json.dumps(run), encoding='utf-8')
    return home


def r12(capsys, home):
    d = cli(capsys, 'optimise', '--source', 'hermes', '--home', home, '--json')
    return [f for f in d['findings'] if f['rule'] == 'R12']


def test_a_complete_saving_reaches_r12(tmp_path, capsys):
    """The control for the tests below: the same experiment with every call reported is recommended and verified."""
    home = experiment(tmp_path, FULL, HALF)
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_change']['eligible'] and c['cost_change']['interval95'][1] < 0
    assert c['cost_ratio']['verdict'] == 'saves' and c['cost_ratio']['price_corners']['robust'] == 'saves' and c['recommended']
    (f,) = r12(capsys, home)
    assert f['evidence_level'] == 'experimentally_verified' and f['observation']['recommended_by_task_type'] == {'code': 'b'}


def test_a_complete_rise_is_reported_as_a_rise(tmp_path, capsys):
    home = experiment(tmp_path, HALF, FULL)
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_ratio']['verdict'] == 'costs more' and c['cost_ratio']['price_corners']['robust'] == 'costs more'
    assert not c['recommended'] and r12(capsys, home) == []


@pytest.mark.parametrize('legacy', [False, True], ids=['bounds', 'legacy manifest'])
@pytest.mark.parametrize('failed', ['a', 'b'], ids=['baseline call failed', 'arm call failed'])
@pytest.mark.parametrize(('base', 'arm'), [(FULL, HALF), (HALF, FULL)], ids=['saving', 'rise'])
def test_a_failed_call_without_usage_leaves_no_direction_and_no_r12(tmp_path, capsys, base, arm, failed, legacy):
    home = experiment(tmp_path, base, arm, failed, legacy)
    c = only(cx.report(home, 'x1', resamples=300))
    cc, cr = c['cost_change'], c['cost_ratio']
    assert not cc['eligible'] and (cc['known_pairs'], cc['total_pairs']) == (35, 36)  # additive
    assert cr['verdict'] == 'inconclusive' and cr['unknown_pairs'] == 1  # paired ratio
    assert cr['price_corners']['robust'] == 'unreliable' and cr['price_corners']['corners'] == []  # price sensitivity
    assert not c['recommended'] and r12(capsys, home) == []
