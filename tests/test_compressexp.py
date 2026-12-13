import json
import sys

import pytest

from tokenscope import compressexp as cx
from tokenscope.cli import main

PY = sys.executable
SENTINEL = 'SENTINEL-c0mpress'
# pass only under arm 'full'; the arm reaches the child via TOKENSCOPE_ARM
BY_ARM = 'import os, sys; sys.exit(0 if os.environ["TOKENSCOPE_ARM"] == "full" else 1)'


def write(path, data):
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding='utf-8')
    return path


def exp_data(**kw):
    d = {'experiment': 'e1', 'suite': 'suite.json', 'baseline': 'full', 'blocks': 2,
         'arms': [{'label': 'full'}, {'label': 'prune', 'env': {'MY_PRUNE': '0.5'}, 'kind': 'prune'}]}
    return {**d, **kw}


def setup(tmp_path, tasks=None, **kw):
    tasks = tasks or [{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}]
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': tasks})
    return write(tmp_path / 'exp.json', exp_data(**kw))


def cli(capsys, *args):
    code = main(['compress-experiment', *map(str, args)])
    out = capsys.readouterr()
    return code, out.out, out.err


# ---- validation ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('bad', [
    {'extra': 1}, {'baseline': 'nope'}, {'suite': '../suite.json'}, {'suite': '/abs/suite.json'}, {'suite': 'a\\..\\s.json'},
    {'arms': [{'label': 'full'}]}, {'arms': [{'label': 'full'}, {'label': 'full'}]},
    {'arms': [{'label': 'full'}, {'label': 'x', 'bogus': 1}]}, {'arms': [{'label': 'full'}, {'label': 'a b'}]},
    {'arms': [{'label': 'full'}, {'label': 'x', 'kind': 'magic'}]},
    {'arms': [{'label': 'full'}, {'label': 'x', 'env': {'TOKENSCOPE_ARM': 'y'}}]},
    {'arms': [{'label': 'full'}, {'label': 'x', 'env': {'K': 1}}]},
    {'blocks': 0}, {'blocks': True}, {'margin': 1.5}, {'cooldown_s': -1}, {'task_types': {'nosuch': 'code'}},
    {'experiment': 'a.b'},
])
def test_bad_experiment_exits_3(tmp_path, capsys, bad):
    p = setup(tmp_path)
    write(p, exp_data(**bad))
    code, _, err = cli(capsys, 'plan', p)
    assert code == 3 and 'tokenscope compress-experiment' in err


@pytest.mark.parametrize('text', ['{"experiment": "e", "experiment": "f"}', '{"blocks": NaN}', '[]', 'x'])
def test_duplicate_keys_nan_and_junk_refused(tmp_path, capsys, text):
    setup(tmp_path)
    assert cli(capsys, 'plan', write(tmp_path / 'exp.json', text))[0] == 3


def test_size_cap_and_env_case_clash(tmp_path, capsys):
    p = setup(tmp_path)
    p.write_bytes(b' ' * (cx.MAX_BYTES + 1))
    assert cli(capsys, 'plan', p)[0] == 3
    write(p, exp_data(arms=[{'label': 'full'}, {'label': 'x', 'env': {'Path': 'a', 'PATH': 'b'}}]))
    assert cli(capsys, 'plan', p)[0] == 3
    s = json.loads((tmp_path / 'suite.json').read_text())
    s['config']['env'] = {'Foo': '1'}
    write(tmp_path / 'suite.json', s)
    write(p, exp_data(arms=[{'label': 'full'}, {'label': 'x', 'env': {'FOO': 'b'}}]))
    assert cli(capsys, 'plan', p)[0] == 3


# ---- plan ------------------------------------------------------------------------------------------------------------

def test_plan_rotation_counts_and_untyped_warning(tmp_path, capsys):
    tasks = [{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'repeats': 2}, {'id': 'b', 'cmd': [PY, '-c', 'pass'], 'llm': False}]
    p = setup(tmp_path, tasks, blocks=3, task_types={'a': 'code'})
    code, out, _ = cli(capsys, 'plan', p, '--home', tmp_path / 'h')
    assert code == 0
    assert 'block 0: full -> prune' in out and 'block 1: prune -> full' in out and 'block 2: full -> prune' in out
    assert '18 attempts in total, 12 of them LLM attempts' in out and 'spends model quota' in out
    assert "'untyped'" in out and "['b']" in out
    assert not (tmp_path / 'h').exists()  # nothing written
    three = cx.schedule(exp_data(blocks=3, arms=[{'label': x} for x in 'abc']))
    assert [s['arm'] for s in three if s['block'] == 1] == ['b', 'c', 'a']


# ---- run -------------------------------------------------------------------------------------------------------------

def test_run_refuses_llm_tasks_without_confirm(tmp_path, capsys):
    marker = tmp_path / 'ran'
    p = setup(tmp_path, [{'id': 'a', 'cmd': [PY, '-c', f'open({str(marker)!r}, "w")']}])
    code, _, err = cli(capsys, 'run', p, '--home', tmp_path / 'h')
    assert code == 3 and '--confirm-spend' in err and not marker.exists()
    assert cli(capsys, 'run', p, '--home', tmp_path / 'h', '--confirm-spend')[0] == 0 and marker.exists()


def test_arm_reaches_child_manifests_hold_no_env_values_and_resume(tmp_path, capsys):
    tasks = [{'id': 'a', 'cmd': [PY, '-c', BY_ARM], 'llm': False}]
    p = setup(tmp_path, tasks, task_types={'a': 'code'}, arms=[{'label': 'full'}, {'label': 'prune', 'env': {'SECRET_K': SENTINEL}}])
    home = tmp_path / 'h'
    code, out, err = cli(capsys, 'run', p, '--home', home)
    assert code == 0, err
    ev_dir = home / 'tokenscope' / 'eval'
    got = {f.stem: json.loads(f.read_text())['attempts'][0]['passed'] for f in ev_dir.glob('*.json')}
    assert got == {'e1.full.b0': True, 'e1.prune.b0': False, 'e1.prune.b1': False, 'e1.full.b1': True}
    m = json.loads((home / 'tokenscope' / 'compress' / 'e1.json').read_text())
    assert m['schema'] == 'tokenscope.compress.v1' and set(m['runs'].values()) == {'complete'} and m['status'] == 'complete'
    assert len(m['experiment_sha256']) == 64 and len(m['suite_sha256']) == 64
    assert len(m['arms'][1]['env']['SECRET_K']) == 64
    for f in home.rglob('*'):
        if f.is_file():
            assert SENTINEL not in f.read_text(encoding='utf-8', errors='ignore'), f
    # resume: everything is complete, nothing re-runs
    code, out, _ = cli(capsys, 'run', p, '--home', home)
    assert code == 0 and out.count('already complete') == 4
    # drop one eval manifest: only that arm-block re-runs? its outcomes exist, so it is refused loudly (never double-counted)
    (ev_dir / 'e1.full.b1.json').unlink()
    code, _, err = cli(capsys, 'run', p, '--home', home)
    assert code == 3 and 'already exists' in err
    # restart needs --force, and starts new run ids while keeping the old runs
    assert cli(capsys, 'run', p, '--home', home, '--restart')[0] == 3
    assert cli(capsys, 'run', p, '--home', home, '--restart', '--force')[0] == 0
    assert (ev_dir / 'e1.full.b0.r1.json').exists() and (ev_dir / 'e1.prune.b0.json').exists()
    # editing the experiment file blocks a plain resume
    write(p, exp_data(blocks=3, task_types={'a': 'code'}))
    assert cli(capsys, 'run', p, '--home', home)[0] == 3


def test_list(tmp_path, capsys):
    home = tmp_path / 'h'
    assert 'no compress experiments' in cli(capsys, 'list', '--home', home)[1]
    cli(capsys, 'run', setup(tmp_path), '--home', home)
    code, out, _ = cli(capsys, 'list', '--home', home, '--json')
    assert code == 0 and json.loads(out)[0]['experiment'] == 'e1' and json.loads(out)[0]['status'] == 'complete'


def test_end_to_end_report_from_stub_run(tmp_path, capsys):
    tasks = [{'id': f't{i}', 'cmd': [PY, '-c', BY_ARM], 'llm': False} for i in range(6)]
    p = setup(tmp_path, tasks, task_types={t['id']: 'code' for t in tasks}, blocks=2)
    home = tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    code, out, _ = cli(capsys, 'report', 'e1', '--home', home, '--json', '--resamples', 200)
    r = json.loads(out)
    c = r['comparisons'][0]
    assert code == 0 and c['verdict'] == 'quality cost detected' and c['quality_difference'] == -1.0
    assert r['recommendations'] == {'code': None}


# ---- report on synthetic manifests -----------------------------------------------------------------------------------

def synth(home, spec, tasks, types, blocks=2, margin=0.05, name='x1'):
    """spec: arm -> (pass_fn(task_index, block) -> bool, cost or None). Writes experiment + eval manifests directly."""
    arms = list(spec)
    sched = [dict(block=b, arm=a, run_id=f'{name}.{a}.b{b}') for b in range(blocks) for a in arms]
    m = dict(schema=cx.SCHEMA, experiment=name, experiment_sha256='0' * 64, suite_sha256='1' * 64, generation=0, baseline=arms[0],
             margin=margin, blocks=blocks, cooldown_s=0, task_types=types, arms=[dict(label=a, kind='other', env={}) for a in arms],
             schedule=sched, runs={s['run_id']: 'complete' for s in sched}, status='complete', started='t')
    (home / 'tokenscope' / 'compress').mkdir(parents=True, exist_ok=True)
    (home / 'tokenscope' / 'compress' / f'{name}.json').write_text(json.dumps(m), encoding='utf-8')
    (home / 'tokenscope' / 'eval').mkdir(parents=True, exist_ok=True)
    for s in sched:
        fn, cost = spec[s['arm']]
        atts = []
        for i, t in enumerate(tasks):
            c = dict(status='known', weighted=cost + i * 0.01, ttfc_s=[]) if cost is not None else dict(status='unknown', weighted=None, ttfc_s=[])
            atts.append(dict(task=t, attempt=1, passed=fn(i, s['block']), reason='x', started_at=1.0, ended_at=2.0, cost=c))
        r = dict(version=1, run_id=s['run_id'], suite='s', suite_sha256='1' * 64, label=s['arm'], env={}, started_at=1.0,
                 ended_at=2.0, started='t', ended='u', attempts=atts)
        (home / 'tokenscope' / 'eval' / f"{s['run_id']}.json").write_text(json.dumps(r), encoding='utf-8')


TASKS = [f't{i}' for i in range(8)]
TYPES = {t: 'code' for t in TASKS}


def rep(tmp_path, spec, tasks=TASKS, types=TYPES, **kw):
    home = tmp_path / 'h'
    synth(home, spec, tasks, types, **kw)
    return cx.report(home, 'x1', resamples=300)


def only(r, arm='b', t='code'):
    return next(c for c in r['comparisons'] if c['arm'] == arm and c['task_type'] == t)


def test_lower_pass_rate_is_quality_cost_detected(tmp_path):
    r = rep(tmp_path, {'a': (lambda i, b: True, 10.0), 'b': (lambda i, b: i >= 4, 5.0)})
    c = only(r)
    assert c['verdict'] == 'quality cost detected' and c['quality_difference'] == -0.5 and c['base_only_pass'] == 8
    assert r['recommendations']['code'] is None  # cheaper but worse: never recommended


def test_equal_quality_lower_cost_recommended_for_that_type_only(tmp_path):
    types = {**TYPES, 't6': 'chat', 't7': 'chat'}
    # type 'chat' has only 2 tasks: too little data; and cost is not lower there
    r = rep(tmp_path, {'a': (lambda i, b: True, 10.0), 'b': (lambda i, b: True, 5.0)}, types=types)
    assert only(r)['verdict'] == 'non-inferior within margin' and only(r)['cost_change']['interval95'][1] < 0
    assert r['recommendations']['code'] == {'arm': 'b', 'eligible': ['b']}
    assert only(r, t='chat')['verdict'] == 'too little data' and r['recommendations']['chat'] is None
    assert 'no recommendation for chat' in cx.render(r) and 'recommendation for code: b' in cx.render(r)


def test_noisy_difference_inconclusive_and_unknown_cost_blocks_recommendation(tmp_path):
    r = rep(tmp_path, {'a': (lambda i, b: True, 10.0), 'b': (lambda i, b: not (i == 0 and b == 0), None)})
    c = only(r)
    assert c['verdict'] == 'inconclusive' and c['cost_change'] is None and not c['recommended']
    assert r['arms']['b']['types']['code']['cost_unknown_attempts'] == 16


def test_zero_passes_cost_per_success_undefined(tmp_path):
    r = rep(tmp_path, {'a': (lambda i, b: True, 10.0), 'b': (lambda i, b: False, 5.0)})
    cell = r['arms']['b']['types']['code']
    assert cell['passes'] == 0 and cell['cost_per_success'] is None and cell['cost_per_attempt'] is not None
    assert r['arms']['a']['types']['code']['cost_per_success'] == pytest.approx(10.035, abs=1e-3)
    assert 'cost/success undefined' in cx.render(r)


def test_json_schema_keys_missing_runs_and_determinism(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (lambda i, b: True, 10.0), 'b': (lambda i, b: True, 5.0)}, TASKS, TYPES)
    (home / 'tokenscope' / 'eval' / 'x1.b.b1.json').unlink()
    r = cx.report(home, 'x1', resamples=300)
    assert set(r) == {'schema', 'label', 'experiment', 'baseline', 'margin', 'resamples', 'seed', 'status', 'missing_runs', 'arms',
                      'comparisons', 'recommendations', 'caveats'}
    assert r['schema'] == 'tokenscope.compress.v1' and r['missing_runs'] == ['x1.b.b1']
    assert only(r)['paired_attempts'] == 8  # only block 0 pairs
    assert 'paired association, not proof' in r['label'] and any('cannot verify' in c for c in r['caveats'])
    assert r == cx.report(home, 'x1', resamples=300)
    assert {'paired_tasks', 'both_pass', 'arm_only_pass', 'base_only_pass', 'quality_difference', 'interval95', 'cost_change',
            'verdict'} <= set(only(r))


def test_report_unknown_experiment_exits_3(tmp_path, capsys):
    code, _, err = cli(capsys, 'report', 'nosuch', '--home', tmp_path / 'h')
    assert code == 3 and 'no readable experiment manifest' in err
    assert cli(capsys, 'report', '../x', '--home', tmp_path / 'h')[0] == 3
