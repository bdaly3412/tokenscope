"""`compress-experiment`: the limits of a plan, what a run refuses, and what a report recommends. Each test failed against a
planted fault that the other tests let through."""
import json

import pytest
from test_compressexp import BY_ARM, PY, SAME, TASKS, TYPES, cli, exp_data, only, rep, setup, synth, write

from tokenscope import compressexp as cx


def arms(n):
    return [{'label': f'a{i}'} for i in range(n)] + [{'label': 'full'}]


def valid(**kw):
    try:
        cx.validate(exp_data(**kw))
        return True
    except cx.ExpError:
        return False


@pytest.mark.parametrize('key,good,bad', [
    ('arms', [arms(1), arms(5)], [arms(0), arms(6), 'two', {'a': 1, 'b': 2}]),
    ('blocks', [1, 50], [0, 51, 2.0]),
    ('margin', [0.01, 0.99], [0, 1, '0.1']),
    ('cooldown_s', [0, 86400], [-1, 86401]),
    ('sigma_prior', [0.01, 5], [0, 5.1]),
    ('target_saving', [0.01, 0.99], [0, 1]),
    ('suite', ['a/b.json'], ['', 3, '/x.json', 'C:\\x.json', 'a/../x.json', 'a\0b']),
    ('task_types', [{'a': 'code'}], [['a'], {'has space': 'code'}, {'a': 3}, {'a': 'two words'}]),
])
def test_the_limits_of_an_experiment_file(key, good, bad):
    for value in good:
        assert valid(**{key: value}), value
    for value in bad:
        assert not valid(**{key: value}), value


def test_a_duplicate_key_is_named(tmp_path, capsys):
    setup(tmp_path)
    code, _, err = cli(capsys, 'plan', write(tmp_path / 'exp.json', '{"suite": "a", "blocks": 1, "blocks": 2}'))
    assert code == 3 and "duplicate key 'blocks'" in err


def test_a_file_of_the_largest_size_is_read(tmp_path, capsys):
    p = setup(tmp_path)
    text = p.read_bytes()
    p.write_bytes(text + b' ' * (cx.MAX_BYTES - len(text)))
    assert cli(capsys, 'plan', p)[0] == 0
    p.write_bytes(text + b' ' * (cx.MAX_BYTES - len(text) + 1))
    assert cli(capsys, 'plan', p)[0] == 3


def two_tasks():
    return [{'id': t, 'cmd': [PY, '-c', 'pass'], 'llm': False} for t in 'ab']


@pytest.mark.parametrize('tasks,kw,detectable,optimistic,underpowered', [
    (1, {}, False, False, True),
    (2, dict(blocks=1), True, False, True),
    (2, dict(blocks=2), True, True, True),
    (2, dict(blocks=2, sigma_prior=0.3), True, False, True),
])
def test_what_a_plan_says_it_can_detect(tasks, kw, detectable, optimistic, underpowered):
    e = dict(dict(blocks=1), **kw)
    p = cx.power(e, dict(tasks=two_tasks()[:tasks]))
    assert (p['detectable_saving'] is not None, p['detectable_saving_if_run_noise'] is not None, p['underpowered']) == (detectable, optimistic, underpowered)


def test_a_plan_with_exactly_the_tasks_needed_is_not_underpowered():
    need = cx.power(dict(blocks=1), dict(tasks=two_tasks()))['tasks_needed']
    for n, short in ((need, False), (need - 1, True)):
        assert cx.power(dict(blocks=1), dict(tasks=[{'id': str(i)} for i in range(n)]))['underpowered'] is short


def test_an_unreadable_experiment_manifest_is_not_written_over(tmp_path, capsys):
    p, home = setup(tmp_path), tmp_path / 'h'
    manifest = home / 'tokenscope' / 'compress' / 'e1.json'
    manifest.parent.mkdir(parents=True)
    for broken in ('{', json.dumps(dict(schema='other', schedule=[], runs={}, task_types={}, arms=[], margin=0.1))):
        manifest.write_text(broken, encoding='utf-8')
        code, _, err = cli(capsys, 'run', p, '--home', home, '--force', '--restart')
        assert code == 3 and 'unreadable experiment manifest' in err and manifest.read_text(encoding='utf-8') == broken


def test_a_changed_file_needs_a_new_generation(tmp_path, capsys):
    p, home = setup(tmp_path), tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    write(p, exp_data(margin=0.4))
    code, _, err = cli(capsys, 'run', p, '--home', home)
    assert code == 3 and 'changed since the first run' in err
    assert cli(capsys, 'run', p, '--home', home, '--restart', '--force')[0] == 0


def test_one_leftover_eval_manifest_is_enough_to_refuse_its_run_ids(tmp_path, capsys):
    p, home = setup(tmp_path), tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    (home / 'tokenscope' / 'compress' / 'e1.json').unlink()
    for extra in (home / 'tokenscope' / 'eval').glob('e1.prune.*'):
        extra.unlink()
    code, _, err = cli(capsys, 'run', p, '--home', home)
    assert code == 3 and '--force' in err


def test_the_cooldown_runs_between_runs_only(tmp_path):
    slept = []
    for wait, expected in ((7, [7, 7, 7]), (0, [])):
        folder = tmp_path / str(wait)
        folder.mkdir()
        slept.clear()
        cx.run_experiment(folder / 'h', setup(folder, cooldown_s=wait), False, False, False, False, sleep=slept.append, log=lambda *_: None)
        assert slept == expected


def chart(tmp_path, spec, **kw):
    return rep(tmp_path, spec, **kw)


def test_the_cheapest_of_the_eligible_arms_is_recommended(tmp_path):
    r = chart(tmp_path, {'full': (SAME, 10.0), 'b': (SAME, 8.0), 'c': (SAME, 5.0)})
    assert r['recommendations']['code'] == {'arm': 'c', 'eligible': ['b', 'c']}


def test_each_task_type_is_compared_on_its_own_tasks(tmp_path):
    types = {t: 'code' if i < 10 else 'chat' for i, t in enumerate(TASKS)}
    r = chart(tmp_path, {'full': (SAME, 10.0), 'b': (SAME, 5.0)}, types=types)
    got = {c['task_type']: (c['paired_tasks'], c['paired_attempts'], c['unpaired_attempts']) for c in r['comparisons']}
    assert got == {'code': (10, 30, 0), 'chat': (2, 6, 0)}


def batch_arm(tmp_path, base_calls, arm_calls):
    home = tmp_path / 'h'
    synth(home, {'full': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][1]['kind'] = 'batch'
    p.write_text(json.dumps(m))
    for f in (home / 'tokenscope' / 'eval').glob('*.json'):
        r = json.loads(f.read_text())
        for a in r['attempts']:
            a['cost']['calls'] = arm_calls if r['label'] == 'b' else base_calls
        f.write_text(json.dumps(r))
    return only(cx.report(home, 'x1', resamples=300))


@pytest.mark.parametrize('base,arm,batched', [(5, 2, True), (5, 5, False), (5, None, None), (None, 2, None)])
def test_a_batch_arm_is_recommended_only_when_it_made_fewer_calls(tmp_path, base, arm, batched):
    c = batch_arm(tmp_path, base, arm)
    assert (c['batched'], c['recommended']) == (batched, batched is True)


@pytest.mark.parametrize('arm_pass', [SAME, lambda i, b: i > 0])
def test_pairs_of_one_sided_or_unknown_cost_never_add_up_to_a_direction(tmp_path, arm_pass):
    """A task where one arm used nothing, a scheduled pair that is not there and a pair of unknown cost: each alone, and any
    two together, leave the ratio without a verdict."""
    def run(name, lopsided=False, unknown=False, unpaired=False):
        home = tmp_path / name / 'h'
        synth(home, {'full': (SAME, lambda i: 10.0), 'b': (arm_pass, lambda i: 5.0 + 0.1 * i)}, TASKS, TYPES)
        for f in (home / 'tokenscope' / 'eval').glob('x1.b.b0.json'):
            r = json.loads(f.read_text())
            if lopsided:
                for g in (home / 'tokenscope' / 'eval').glob('x1.b.b*.json'):
                    other = r if g == f else json.loads(g.read_text())
                    other['attempts'][0]['cost'].update(weighted=0, weighted_bounds=[0, 0])
                    if g != f:
                        g.write_text(json.dumps(other))
            if unknown:
                r['attempts'][1]['cost'] = dict(status='unknown', weighted=None, ttfc_s=[])
            if unpaired:
                del r['attempts'][2]
            f.write_text(json.dumps(r))
        return only(cx.report(home, 'x1', resamples=300))['cost_ratio']
    assert run('clean')['verdict'] == 'saves'
    for name, kw in enumerate((dict(lopsided=True), dict(unknown=True), dict(unpaired=True), dict(lopsided=True, unknown=True),
                               dict(lopsided=True, unpaired=True), dict(unknown=True, unpaired=True))):
        assert run(str(name), **kw)['verdict'] != 'saves', kw


def tokens(tmp_path, arm_input):
    home = tmp_path / 'h'
    synth(home, {'full': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    for f in (home / 'tokenscope' / 'eval').glob('*.json'):
        r = json.loads(f.read_text())
        for i, a in enumerate(r['attempts']):
            a['cost'].update(input_tokens=100, cache_read_tokens=30, cache_write_tokens=20, output_tokens=10)
            if r['label'] == 'b':
                a['cost'].update(input_tokens=arm_input if i == 0 else 60)
        f.write_text(json.dumps(r))
    return only(cx.report(home, 'x1', resamples=300))['cost_ratio']['price_corners']


@pytest.mark.parametrize('arm_input,whole', [(60, True), (50, True), (49, False)])
def test_one_prompt_smaller_than_its_cache_tokens_makes_the_price_corners_unreliable(tmp_path, arm_input, whole):
    pc = tokens(tmp_path, arm_input)
    assert (pc['robust'] != 'unreliable') is whole and bool(pc['corners']) is whole


@pytest.mark.parametrize('expect,hits,covered,n,ok', [
    ('present', 4, 4, 5, True), ('present', 3, 5, 5, False), ('absent', 1, 4, 5, True), ('absent', 2, 5, 5, False),
    ('absent', 0, 3, 5, False), ('present', 0, 0, 0, False), ('absent', 0, 0, 0, False),
])
def test_how_many_attempts_must_show_the_treatment(expect, hits, covered, n, ok):
    seen = [dict(with_marker=i < hits, covered=i < covered) for i in range(n)]
    assert cx._exposure_summary(expect, seen)['ok'] is ok


def test_attempts_that_agree_pair_by_pair_leave_no_doubt_and_swapping_the_arms_mirrors_the_interval():
    assert cx._newcombe_paired(20, 0, 0, 20) == pytest.approx((0, 0), abs=1e-9)
    lo, hi = cx._newcombe_paired(20, 9, 2, 5)
    assert cx._newcombe_paired(20, 2, 9, 5) == pytest.approx((-hi, -lo))
    assert lo < 7 / 36 < hi and -1 <= lo and hi <= 1


def test_what_a_cell_of_the_report_counts_as_incomplete(tmp_path):
    c = chart(tmp_path, {'full': (SAME, 10.0), 'b': (SAME, lambda i: None if i < 2 else 5.0)})['arms']['b']['types']['code']
    assert (c['attempts'], c['cost_known_attempts'], c['cost_unknown_attempts'], c['cost_incomplete_attempts']) == (36, 30, 6, 6)


@pytest.mark.parametrize('n,code', [(99, 3), (100, 0), (100000, 0), (100001, 3)])
def test_the_range_of_resamples(tmp_path, capsys, n, code):
    home = tmp_path / 'h'
    synth(home, {'full': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS[:2], {t: 'code' for t in TASKS[:2]}, blocks=1)
    assert cli(capsys, 'report', 'x1', '--home', home, '--resamples', n)[0] == code


def test_list_counts_the_runs_that_are_complete(tmp_path, capsys):
    home = tmp_path / 'h'
    synth(home, {'full': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS[:1], {TASKS[0]: 'code'}, blocks=2)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['runs'][next(iter(m['runs']))] = 'pending'
    p.write_text(json.dumps(m))
    code, out, _ = cli(capsys, 'list', '--home', home, '--json')
    row, = json.loads(out)
    assert (code, row['runs_complete'], row['runs_total']) == (0, 3, 4)
    assert '3/4' in cli(capsys, 'list', '--home', home)[1]


def test_an_arm_is_recorded_as_having_failed_on_every_block(tmp_path, capsys):
    p, home = setup(tmp_path, [{'id': 'a', 'cmd': [PY, '-c', BY_ARM], 'llm': False}]), tmp_path / 'h'
    code, out, _ = cli(capsys, 'run', p, '--home', home)
    assert code == 0 and '4/4 arm-blocks complete' in out
