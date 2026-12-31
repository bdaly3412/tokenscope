import errno
import hashlib
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tokenscope import compressexp as cx
from tokenscope import outcomes
from tokenscope.cli import main

PY = sys.executable
ROOT = Path(__file__).resolve().parent.parent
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


def rehash(p, home):
    """Point the experiment manifest at the current experiment file, as if it had been written by a run of that file."""
    mp = home / 'tokenscope' / 'compress' / 'e1.json'
    m = json.loads(mp.read_text())
    m['experiment_sha256'] = hashlib.sha256(p.read_bytes()).hexdigest()
    mp.write_text(json.dumps(m))


def test_resume_refuses_when_eval_manifest_env_label_or_suite_differs(tmp_path, capsys):
    tasks = [{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}]
    p = setup(tmp_path, tasks, arms=[{'label': 'full'}, {'label': 'prune', 'env': {'K': 'v1'}}])
    home = tmp_path / 'h'
    suite_bytes = (tmp_path / 'suite.json').read_bytes()
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    code, out, _ = cli(capsys, 'run', p, '--home', home)
    assert code == 0 and out.count('already complete') == 4  # untampered: all skipped
    mp = home / 'tokenscope' / 'eval' / 'e1.prune.b0.json'
    good = mp.read_text()
    m = json.loads(good)
    assert set(m['env']) == {'K', 'TOKENSCOPE_ARM'}
    for field, value in (('env', {**m['env'], 'K': '0' * 64}), ('env', {'TOKENSCOPE_ARM': m['env']['TOKENSCOPE_ARM']}),
                         ('label', 'other'), ('suite_sha256', '2' * 64)):
        mp.write_text(json.dumps({**m, field: value}))  # suite file and experiment file bytes never change
        code, out, err = cli(capsys, 'run', p, '--home', home)
        assert code == 3 and 'different suite, arm label or environment' in err and 'prune.b0: already complete' not in out, field
    assert (tmp_path / 'suite.json').read_bytes() == suite_bytes
    mp.write_text(good)
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    mp.write_text(json.dumps({k: v for k, v in m.items() if k != 'env'}))  # unreadable for the comparison
    code, _, err = cli(capsys, 'run', p, '--home', home)
    assert code == 3 and 'tokenscope compress-experiment' in err


def test_eval_done_unreadable_manifest_is_exp_error(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    (home / 'tokenscope' / 'eval').mkdir(parents=True)
    (home / 'tokenscope' / 'eval' / 'r1.json').write_text('{}')
    monkeypatch.setattr(cx.ev, 'load_manifest', lambda h, r: {'suite_sha256': 'x', 'env': {}})  # no 'label'
    with pytest.raises(cx.ExpError, match='r1: unreadable eval manifest'):
        cx._eval_done(home, 'r1', 'x', 'full', {})


def test_run_errors_are_not_mapped_to_malformed_manifest(tmp_path, monkeypatch):
    p = setup(tmp_path)

    def boom(*a, **k):
        raise KeyError('bug')

    monkeypatch.setattr(cx, 'run_experiment', boom)
    with pytest.raises(KeyError):
        main(['compress-experiment', 'run', str(p), '--home', str(tmp_path / 'h')])


def test_eval_manifests_without_experiment_manifest_need_force(tmp_path, capsys):
    p = setup(tmp_path)
    home = tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    (home / 'tokenscope' / 'compress' / 'e1.json').unlink()
    code, out, err = cli(capsys, 'run', p, '--home', home)
    assert code == 3 and '--force' in err and 'prune.b0: already complete' not in out
    assert cli(capsys, 'run', p, '--home', home, '--force')[0] == 0
    assert (home / 'tokenscope' / 'eval' / 'e1.full.b0.r1.json').exists()
    assert json.loads((home / 'tokenscope' / 'compress' / 'e1.json').read_text())['generation'] == 1


def test_force_generation_skips_run_ids_that_own_outcomes(tmp_path, capsys):
    p = setup(tmp_path)
    home = tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    (home / 'tokenscope' / 'compress' / 'e1.json').unlink()
    outcomes.record_outcome(home, 'e1.full.b0.r1.a.1', True, kind='eval', labels={'run': 'e1.full.b0.r1'})  # crashed, no manifest
    assert cli(capsys, 'run', p, '--home', home, '--force')[0] == 0
    assert json.loads((home / 'tokenscope' / 'compress' / 'e1.json').read_text())['generation'] == 2
    assert (home / 'tokenscope' / 'eval' / 'e1.full.b0.r2.json').exists()


def test_case_clash_with_tokenscope_arm_and_run_suite_validates_extra_env(tmp_path, capsys):
    p = setup(tmp_path)
    s = json.loads((tmp_path / 'suite.json').read_text())
    for name in ('tokenscope_arm', 'TOKENSCOPE_ARM'):
        s['config']['env'] = {name: 'x'}
        write(tmp_path / 'suite.json', s)
        assert cli(capsys, 'plan', p)[0] == 3
    s['config']['env'] = {'Foo': '1'}
    write(tmp_path / 'suite.json', s)
    from tokenscope import evalharness as ev
    for bad in ({'FOO': 'x'}, {'K': 'a\0b'}, {'bad name': 'x'}, {'K': 1}):
        with pytest.raises(ev.SuiteError):
            ev.run_suite(tmp_path / 'h', tmp_path / 'suite.json', extra_env=bad)
    assert not (tmp_path / 'h').exists()  # refused before anything ran


def test_default_blocks_and_balance_warning(tmp_path, capsys):
    p = setup(tmp_path)
    d = exp_data()
    del d['blocks']
    write(p, d)
    code, out, _ = cli(capsys, 'plan', p)
    assert code == 0 and 'block 3:' in out and 'block 4:' not in out and 'not a multiple' not in out
    write(p, exp_data(blocks=3))
    assert 'warning: blocks (3) is not a multiple of the number of arms (2)' in cli(capsys, 'plan', p)[1]


def test_list(tmp_path, capsys):
    home = tmp_path / 'h'
    home.mkdir()
    assert 'no compress experiments' in cli(capsys, 'list', '--home', home)[1]
    cli(capsys, 'run', setup(tmp_path), '--home', home)
    code, out, _ = cli(capsys, 'list', '--home', home, '--json')
    assert code == 0 and json.loads(out)[0]['experiment'] == 'e1' and json.loads(out)[0]['status'] == 'complete'


def test_end_to_end_report_from_stub_run(tmp_path, capsys):
    tasks = [{'id': f't{i}', 'cmd': [PY, '-c', BY_ARM], 'llm': False} for i in range(10)]
    p = setup(tmp_path, tasks, task_types={t['id']: 'code' for t in tasks}, blocks=3)
    home = tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    code, out, _ = cli(capsys, 'report', 'e1', '--home', home, '--json', '--resamples', 200)
    r = json.loads(out)
    c = r['comparisons'][0]
    assert code == 0 and c['verdict'] == 'quality cost detected' and c['quality_difference'] == -1.0
    assert r['recommendations'] == {'code': None}


# ---- report on synthetic manifests -----------------------------------------------------------------------------------

def synth(home, spec, tasks, types, blocks=3, margin=0.35, name='x1'):
    """spec: arm -> (pass_fn(task_index, block) -> bool, cost). cost is a number, None (unknown) or a function of the
    task index returning a number or None. Writes the experiment manifest and eval manifests directly. The default
    margin needs 9 different tasks, so these small suites can show quality held; the rule itself is tested on its own."""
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
            w = cost(i) if callable(cost) else cost
            c = dict(status='known', weighted=w + i * 0.01, ttfc_s=[]) if w is not None else dict(status='unknown', weighted=None, ttfc_s=[])
            atts.append(dict(task=t, attempt=1, passed=fn(i, s['block']), reason='x', started_at=1.0, ended_at=2.0, cost=c))
        r = dict(version=1, run_id=s['run_id'], suite='s', suite_sha256='1' * 64, label=s['arm'], attribution=cx.ev.ATTRIBUTION, env={'TOKENSCOPE_ARM': hashlib.sha256(s['arm'].encode()).hexdigest()}, started_at=1.0,
                 ended_at=2.0, started='t', ended='u', pricing=cx.ev.pricing.record({}, ['default']), attempts=atts)
        (home / 'tokenscope' / 'eval' / f"{s['run_id']}.json").write_text(json.dumps(r), encoding='utf-8')


TASKS = [f't{i}' for i in range(12)]
TYPES = {t: 'code' for t in TASKS}
SAME = lambda i, b: True  # noqa: E731


def rep(tmp_path, spec, tasks=TASKS, types=TYPES, **kw):
    home = tmp_path / 'h'
    synth(home, spec, tasks, types, **kw)
    return cx.report(home, 'x1', resamples=300)


def only(r, arm='b', t='code'):
    return next(c for c in r['comparisons'] if c['arm'] == arm and c['task_type'] == t)


def test_lower_pass_rate_is_quality_cost_detected(tmp_path):
    r = rep(tmp_path, {'a': (SAME, 10.0), 'b': (lambda i, b: i >= 6, 5.0)})
    c = only(r)
    assert c['verdict'] == 'quality cost detected' and c['quality_difference'] == -0.5 and c['base_only_pass'] == 18
    assert r['recommendations']['code'] is None  # cheaper but worse: never recommended


def test_no_attempt_that_passed_shows_nothing_about_quality(tmp_path):
    never, once = (lambda i, b: False), (lambda i, b: i == 0 and b == 0)
    r = rep(tmp_path / 'none', {'a': (never, 10.0), 'b': (never, 5.0)})
    c = only(r)
    assert c['both_fail'] == c['paired_attempts'] == 36 and c['verdict'] == 'inconclusive' and r['recommendations']['code'] is None
    assert c['cost_ratio']['verdict'] == 'saves'  # what it used is still known
    assert 'no attempt passed in either arm' in cx.render(r)
    for passed in ({'a': (once, 10.0), 'b': (once, 5.0)}, {'a': (never, 10.0), 'b': (SAME, 5.0)}):
        r = rep(tmp_path / str(len(list(tmp_path.iterdir()))), passed)
        assert only(r)['verdict'] == 'non-inferior within margin' and 'no attempt passed' not in cx.render(r)


def test_equal_quality_lower_cost_recommended_for_that_type_only(tmp_path):
    types = {**TYPES, 't10': 'chat', 't11': 'chat'}
    # type 'chat' has only 2 tasks: too little data; and code has 10
    r = rep(tmp_path, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, types=types)
    c = only(r)
    assert c['verdict'] == 'non-inferior within margin' and c['cost_change']['interval95'][1] < 0
    assert (c['cost_change']['known_pairs'], c['cost_change']['total_pairs']) == (30, 30)
    assert r['recommendations']['code'] == {'arm': 'b', 'eligible': ['b']}
    assert only(r, t='chat')['verdict'] == 'too little data' and r['recommendations']['chat'] is None
    assert 'no recommendation for chat' in cx.render(r) and 'recommendation for code: b' in cx.render(r)


def test_zero_discordance_is_not_enough_with_little_data_or_tight_margin(tmp_path):
    few = TASKS[:5]
    r = rep(tmp_path / 'few', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, tasks=few, types={t: 'code' for t in few}, blocks=3)
    assert only(r)['verdict'] == 'too little data' and r['recommendations']['code'] is None
    # 12 tasks x 3 blocks, no discordance at all: a 0.05 margin needs 72 different tasks
    r = rep(tmp_path / 'tight', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, margin=0.05)
    c = only(r)
    assert c['verdict'] == 'inconclusive' and c['interval95'][0] < -0.05 and r['recommendations']['code'] is None
    # 12 tasks but 2 blocks = 24 paired attempts < 30
    r = rep(tmp_path / 'short', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, blocks=2)
    assert only(r)['verdict'] == 'too little data'


def test_newcombe_paired_matches_hand_values():
    lo, hi = cx._newcombe_paired(10, 0, 0, 0)  # all pass in both arms
    assert hi == pytest.approx(0.2775, abs=1e-3) and lo == pytest.approx(-0.2775, abs=1e-3)
    lo, hi = cx._newcombe_paired(0, 0, 0, 10)
    assert lo < 0 < hi
    lo, hi = cx._newcombe_paired(0, 0, 10, 0)  # arm fails everything the baseline passes
    assert hi < 0 and lo >= -1


def test_sparse_known_cost_blocks_recommendation(tmp_path):
    r = rep(tmp_path / 'sparse', {'a': (SAME, 10.0), 'b': (SAME, lambda i: 5.0 if i < 8 else None)})
    c = only(r)
    assert c['verdict'] == 'non-inferior within margin' and c['cost_change']['eligible'] is False
    assert (c['cost_change']['known_tasks'], c['cost_change']['total_tasks']) == (8, 12)
    assert r['recommendations']['code'] is None and '8/12 tasks' in cx.render(r)
    r = rep(tmp_path / 'most', {'a': (SAME, 10.0), 'b': (SAME, lambda i: 5.0 if i < 10 else None)})
    assert not only(r)['cost_change']['eligible'] and r['recommendations']['code'] is None  # the other two may have cost anything
    r = rep(tmp_path / 'all', {'a': (SAME, 10.0), 'b': (SAME, 5.0)})
    assert only(r)['cost_change']['eligible'] and r['recommendations']['code']['arm'] == 'b'


def test_unknown_cost_blocks_recommendation(tmp_path):
    r = rep(tmp_path, {'a': (SAME, 10.0), 'b': (lambda i, b: not (i == 0 and b == 0), None)})
    c = only(r)
    assert c['cost_change'] is None and not c['recommended'] and r['recommendations']['code'] is None
    assert r['arms']['b']['types']['code']['cost_unknown_attempts'] == 36


def test_zero_passes_cost_per_success_undefined(tmp_path):
    r = rep(tmp_path, {'a': (SAME, 10.0), 'b': (lambda i, b: False, 5.0)})
    cell = r['arms']['b']['types']['code']
    assert cell['passes'] == 0 and cell['cost_per_success'] is None and cell['cost_per_attempt'] is not None
    assert r['arms']['a']['types']['code']['cost_per_success'] == pytest.approx(10.055, abs=1e-3)
    assert 'cost/success undefined' in cx.render(r)


def test_json_schema_keys_missing_and_invalid_runs_and_determinism(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    ed = home / 'tokenscope' / 'eval'
    (ed / 'x1.b.b1.json').unlink()
    bad = json.loads((ed / 'x1.b.b2.json').read_text())
    bad['suite_sha256'] = '2' * 64
    (ed / 'x1.b.b2.json').write_text(json.dumps(bad))
    r = cx.report(home, 'x1', resamples=300)
    assert set(r) == {'schema', 'label', 'experiment', 'baseline', 'margin', 'resamples', 'seed', 'status', 'missing_runs', 'capture',
                      'invalid_runs', 'arms', 'exposure', 'exposure_by_task_type', 'comparisons', 'pricing', 'recommendations', 'caveats'}
    assert r['schema'] == 'tokenscope.compress.v1' and r['missing_runs'] == ['x1.b.b1']
    assert [i['run_id'] for i in r['invalid_runs']] == ['x1.b.b2']
    assert only(r)['paired_attempts'] == 12  # only block 0 pairs
    assert r['arms']['b']['types']['code']['attempts'] == 12 and r['arms']['a']['types']['code']['attempts'] == 36
    text = cx.render(r)
    assert 'invalid eval runs' in text and 'include attempts that are unpaired' in text
    assert 'paired association, not proof' in r['label'] and any('exposure' in c for c in r['caveats'])
    assert r == cx.report(home, 'x1', resamples=300)
    assert {'paired_tasks', 'both_pass', 'arm_only_pass', 'base_only_pass', 'quality_difference', 'interval95', 'cost_change',
            'verdict'} <= set(only(r))
    bad['suite_sha256'], bad['label'] = '1' * 64, 'zzz'  # wrong label is invalid too
    (ed / 'x1.b.b2.json').write_text(json.dumps(bad))
    assert [i['run_id'] for i in cx.report(home, 'x1', resamples=300)['invalid_runs']] == ['x1.b.b2']


def test_the_report_says_why_runs_of_an_earlier_version_are_left_out(tmp_path):
    """0.10.0 wrote no attribution into its eval manifests: a finished experiment then reads as too little data, and only the JSON said why."""
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    for path in (home / 'tokenscope' / 'eval').glob('*.json'):
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k not in ('attribution', 'pricing')}))
    odd = home / 'tokenscope' / 'eval' / 'x1.b.b2.json'
    odd.write_text(json.dumps(dict(json.loads(odd.read_text()), suite_sha256='2' * 64)))
    r = cx.report(home, 'x1', resamples=300)
    text = cx.render(r)
    assert len(r['invalid_runs']) == 6 and only(r)['verdict'] == 'too little data'
    old, other = {i['reason'] for i in r['invalid_runs'] if i['run_id'] != 'x1.b.b2'}, r['invalid_runs'][-1]
    assert len(old) == 1 and other['run_id'] == 'x1.b.b2'
    assert 'invalid eval runs (left out): x1.a.b0, x1.b.b0, x1.a.b1, x1.b.b1, x1.a.b2, x1.b.b2\n' in text
    assert text.count(old.pop()) == text.count(other['reason']) == 1  # each reason once, with the runs it is about
    assert f"  x1.b.b2: {other['reason']}" in text


def test_report_bad_input_exits_3(tmp_path, capsys):
    (tmp_path / 'h').mkdir()
    code, _, err = cli(capsys, 'report', 'nosuch', '--home', tmp_path / 'h')
    assert code == 3 and 'no readable experiment manifest' in err
    assert cli(capsys, 'report', '../x', '--home', tmp_path / 'h')[0] == 3
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    for n in ('99', '100001', '0', '-5'):
        code, _, err = cli(capsys, 'report', 'x1', '--home', home, '--resamples', n)
        assert code == 3 and '--resamples' in err
    assert cli(capsys, 'report', 'x1', '--home', home, '--resamples', '100')[0] == 0
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    del m['baseline']  # passes load_manifest, breaks the report
    p.write_text(json.dumps(m))
    code, _, err = cli(capsys, 'report', 'x1', '--home', home)
    assert code == 3 and 'malformed' in err and 'Traceback' not in err
    m['baseline'] = 'a'
    m['arms'] = [{'label': 'a'}, {'label': 'b'}]  # no 'kind'
    p.write_text(json.dumps(m))
    assert cli(capsys, 'report', 'x1', '--home', home)[0] == 3


def test_cost_gate_counts_pairs_not_only_tasks(tmp_path):
    # 12 tasks x 3 blocks; the arm's cost is unknown in blocks 1 and 2: every task has a known pair, but only 12/36 pairs do
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    ed = home / 'tokenscope' / 'eval'
    for b in (1, 2):
        f = ed / f'x1.b.b{b}.json'
        r = json.loads(f.read_text())
        for a in r['attempts']:
            a['cost'] = dict(status='unknown', weighted=None, ttfc_s=[], reason='x')
        f.write_text(json.dumps(r))
    r = cx.report(home, 'x1', resamples=300)
    cc = only(r)['cost_change']
    assert (cc['known_tasks'], cc['total_tasks'], cc['known_pairs'], cc['total_pairs']) == (12, 12, 12, 36)
    assert cc['eligible'] is False and r['recommendations']['code'] is None


def test_report_marks_run_invalid_when_env_hashes_or_arm_hash_differ(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    mp = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(mp.read_text())
    m['arms'][1]['env'] = {'K': hashlib.sha256(b'v').hexdigest()}  # the arm was supposed to set K, the eval runs did not
    mp.write_text(json.dumps(m))
    r = cx.report(home, 'x1', resamples=100)
    assert sorted(i['run_id'] for i in r['invalid_runs']) == ['x1.b.b0', 'x1.b.b1', 'x1.b.b2']
    m['arms'][1]['env'] = {}
    mp.write_text(json.dumps(m))
    f = home / 'tokenscope' / 'eval' / 'x1.b.b0.json'
    e = json.loads(f.read_text())
    e['env']['TOKENSCOPE_ARM'] = '0' * 64
    f.write_text(json.dumps(e))
    assert [i['run_id'] for i in cx.report(home, 'x1', resamples=100)['invalid_runs']] == ['x1.b.b0']


def test_plan_states_minimum_pairs_and_default_margin_can_recommend(tmp_path, capsys):
    p = setup(tmp_path)
    out = cli(capsys, 'plan', p)[1]
    n = cx.min_pairs(0.05)
    assert n == 72 and f'at least 72 different tasks and {n} paired attempts per arm' in out and 'margin 0.05' in out
    assert cx.min_pairs(0.2) == cx.MIN_PAIRS
    # at the default margin 0.05, 72 tasks, no discordance: non-inferior and cheaper -> recommended
    tasks = [f't{i}' for i in range(72)]
    r = rep(tmp_path / 'big', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, tasks, {t: 'code' for t in tasks}, blocks=1, margin=0.05)
    assert only(r)['paired_attempts'] == 72 and only(r)['verdict'] == 'non-inferior within margin'
    assert only(r)['quality_bound'] >= -0.05 and r['recommendations']['code'] == {'arm': 'b', 'eligible': ['b']}
    r = rep(tmp_path / 'edge', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, tasks[:71], {t: 'code' for t in tasks[:71]}, blocks=2, margin=0.05)
    assert only(r)['verdict'] == 'inconclusive' and 'needs at least 72 different tasks, has 71' in cx.render(r)


def test_repeating_few_tasks_does_not_show_quality_held(tmp_path):
    """12 tasks x 8 blocks, 96 clean pairs: the hull is inside the margin, but these tasks cannot speak for tasks like them."""
    r = rep(tmp_path, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, blocks=8, margin=0.05)
    c = only(r)
    assert c['paired_attempts'] == 96 and c['interval95'][0] >= -0.05
    assert c['verdict'] == 'inconclusive' and not c['recommended'] and r['recommendations'] == {'code': None}


def test_quality_bound_is_the_lower_of_the_added_task_and_the_exact_binomial_bound():
    # 36 tasks and no difference: a harm that breaks a share p of tasks stays out of all 36 with a chance of 2.5% at p = 9.7%
    assert cx.quality_bound([0.0] * 36) == pytest.approx(-(1 - 0.025 ** (1 / 36)), abs=1e-6)
    # by hand: 5 gained, 5 lost, 26 equal and the added task at -1; mean -1/37, sum of squares 11 - 1/37, t(0.975, 36) = 2.02809
    d = [1.0] * 5 + [-1.0] * 5 + [0.0] * 26
    assert cx.quality_bound(d) == pytest.approx(-1 / 37 - 2.02809 * ((11 - 1 / 37) / 36 / 37) ** 0.5, abs=1e-5)
    # one task gained does not hide one lost
    assert cx.quality_bound([-1.0, 1.0] + [0.0] * 98) <= cx.quality_bound([-1.0] + [0.0] * 99) == pytest.approx(-0.0545, abs=1e-4)


def test_an_arm_that_loses_exactly_the_margin_passes_in_at_most_one_experiment_in_forty():
    """Exact, no simulation: the arm fails one task in twenty and gains none. At 100 tasks the bound let 3.7% of them pass, at 95 4.6%."""
    def passes(n, lost):
        return cx.quality_bound([-1.0] * lost + [0.0] * (n - lost)) >= -0.05
    for n in (72, 95, 100, 130, 230):
        rate = sum(math.comb(n, k) * 0.05 ** k * 0.95 ** (n - k) for k in range(12) if passes(n, k))
        assert 0 < rate <= 0.025, n


def test_compare_returns_early_without_pairs():
    c = cx._compare({}, 0.05, 0, 100, 'x')
    assert c['verdict'] == 'too little data' and c['quality_difference'] is None and c['paired_attempts'] == 0


def test_run_children_never_see_yolo_mode_and_an_arm_cannot_set_it(tmp_path, capsys, monkeypatch):
    """Catalog rule 12: a Hermes started by an arm's command still asks for approval."""
    monkeypatch.setenv('HERMES_YOLO_MODE', '1')
    code = 'import os, sys; sys.exit(0 if "HERMES_YOLO_MODE" not in os.environ else 1)'
    p = setup(tmp_path, [{'id': 'a', 'cmd': [PY, '-c', code], 'llm': False}], task_types={'a': 'code'}, blocks=1)
    home = tmp_path / 'h'
    assert cli(capsys, 'run', p, '--home', home)[0] == 0
    got = [json.loads(f.read_text())['attempts'][0]['passed'] for f in (home / 'tokenscope' / 'eval').glob('*.json')]
    assert got == [True, True]
    bad = setup(tmp_path, arms=[{'label': 'full'}, {'label': 'x', 'env': {'HERMES_YOLO_MODE': '1'}}])
    assert cli(capsys, 'run', bad, '--home', tmp_path / 'h2')[0] == 3


# ---- power, cost ratio and exposure ----------------------------------------------------------------------------------

def test_plan_reports_cost_power_and_missing_exposure(tmp_path, capsys):
    out = cli(capsys, 'plan', setup(tmp_path))[1]
    assert 'smallest saving this detects with 80% power is n/a' in out  # one task: no interval possible
    assert 'warning: underpowered for a 20% saving' in out
    assert 'no arm declares "exposure"' in out
    tasks = [{'id': f't{i}', 'cmd': [PY, '-c', 'pass'], 'llm': False} for i in range(30)]
    p = setup(tmp_path, tasks, sigma_prior=0.2, target_saving=0.3,
              arms=[{'label': 'full'}, {'label': 'prune', 'kind': 'prune', 'exposure': {'tools': ['x'], 'expect': 'present'}}])
    out = cli(capsys, 'plan', p)[1]
    assert 'σ 0.2 of ln(cost ratio) per task (declared)' in out and 'underpowered' not in out and 'declares "exposure"' not in out


@pytest.mark.parametrize('bad', [{'sigma_prior': 0}, {'sigma_prior': 'x'}, {'target_saving': 1}, {'target_saving': -0.1},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'tools': ['x']}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'expect': 'present'}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'tools': 'x', 'expect': 'present'}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'tools': ['a b'], 'expect': 'present'}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'tools': ['x'], 'expect': 'maybe'}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'exposure': {'tools': ['x'], 'expect': 'present', 'z': 1}}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'profiles': []}]},
                                 {'arms': [{'label': 'full'}, {'label': 'p', 'profiles': 'cce-on'}]}])
def test_bad_power_and_exposure_fields_rejected(tmp_path, capsys, bad):
    assert cli(capsys, 'plan', setup(tmp_path, **bad))[0] == 3


def test_cost_ratio_is_paired_log_ratio_per_task(tmp_path):
    c = only(rep(tmp_path, {'a': (SAME, lambda i: 10.0 * (i + 1)), 'b': (SAME, lambda i: 5.0 * (i + 1) * (1 + 0.04 * (i % 3)))}))['cost_ratio']
    assert c['unit'] == 'task' and c['tasks'] == 12
    assert 0.5 < c['ratio'] < 0.53 and c['interval95'][1] < 1 and c['verdict'] == 'saves'
    assert c['signflip_p'] < 0.001 and c['price_corners'] is None  # synthetic costs carry no token split


def test_exposure_failure_blocks_recommendation(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][1]['exposure'] = {'tools': ['cce'], 'families': ['cce'], 'expect': 'present'}
    m['arms'][0]['exposure'] = {'families': ['cce'], 'expect': 'absent'}
    p.write_text(json.dumps(m))
    assert only(cx.report(home, 'x1', resamples=300, tool_rows=[]))['recommended'] is False
    r = cx.report(home, 'x1', resamples=300, tool_rows=[])
    assert r['exposure']['b'] == dict(expect='present', attempts=36, with_marker=0, covered=0, share=0.0, ok=False)
    assert r['exposure']['a']['ok'] is False and only(r)['exposure_failed'] == ['a', 'b']  # no tool results: no evidence
    assert 'exposure check failed for a, b' in cx.render(r) and 'FAILED' in cx.render(r)
    rows = [dict(ts=1.5, tool='terminal', family='cce')]
    r = cx.report(home, 'x1', resamples=300, tool_rows=rows)  # same window for both arms in synth: baseline contaminated
    assert r['exposure']['b']['ok'] is True and r['exposure']['a']['ok'] is False
    assert only(r)['exposure_failed'] == ['a'] and only(r)['recommended'] is False


@pytest.mark.parametrize(('lab', 'expect', 'bad_evidence'), [
    ('b', 'present', 'other-tool'), ('a', 'absent', 'marker'), ('a', 'absent', 'silence'),
])
def test_exposure_gates_each_task_type_even_when_arm_passes(tmp_path, lab, expect, bad_evidence):
    # 50 code tasks and 12 chat tasks, each with three paired attempts. Both types would otherwise qualify.
    # The code type alone meets the arm-wide 80% threshold, masking a failure on every chat attempt.
    tasks = [f't{i}' for i in range(62)]
    types = {t: ('code' if i < 50 else 'chat') for i, t in enumerate(tasks)}
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, tasks, types)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][0 if lab == 'a' else 1]['exposure'] = {'tools': ['marker'], 'expect': expect}
    p.write_text(json.dumps(m))
    rows, meta = [], {}
    for i, f in enumerate(sorted((home / 'tokenscope' / 'eval').glob('x1.*.json'))):
        e = json.loads(f.read_text())
        for j, a in enumerate(e['attempts']):
            lo = 1 + 1000 * i + 3 * j
            a.update(started_at=lo, ended_at=lo + 1)
            if e['label'] != lab:
                continue
            # The normal evidence satisfies the arm's declaration. The chat evidence fails only that type.
            tool = ('marker' if expect == 'present' else 'other-tool') if types[a['task']] == 'code' else bad_evidence
            if tool != 'silence':
                session = f'{i}-{j}'
                rows.append(dict(ts=lo + 0.5, tool=tool, session=session))
                meta[session] = dict(started=lo + 0.2)
        e.update(started_at=e['attempts'][0]['started_at'], ended_at=e['attempts'][-1]['ended_at'])
        f.write_text(json.dumps(e))
    r = cx.report(home, 'x1', resamples=300, tool_rows=rows, meta=meta)
    assert r['exposure'][lab]['ok'] is True  # the aggregate passes
    assert only(r)['recommended'] is True and r['recommendations']['code']['arm'] == 'b'
    chat = only(r, t='chat')
    assert chat['verdict'] == 'non-inferior within margin' and chat['cost_ratio']['verdict'] == 'saves'
    assert chat['exposure_failed'] == [lab] and chat['recommended'] is False
    assert r['recommendations']['chat'] is None
    assert r['exposure_by_task_type'][lab]['code']['ok'] is True
    assert r['exposure_by_task_type'][lab]['chat']['ok'] is False
    assert 'no recommendation for chat' in cx.render(r)
    # The normal report must apply the same per-type gate to persisted evidence.
    declaration = m['arms'][0 if lab == 'a' else 1]['exposure']
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text())
        if e['label'] != lab:
            continue
        for a in e['attempts']:
            a['exposure_evidence'] = cx.ev.exposure_evidence(home, a, declaration, tool_rows=rows, meta=meta)
        f.write_text(json.dumps(e))
    saved = cx.report(home, 'x1', resamples=300)
    assert saved['exposure'] == r['exposure']
    assert saved['exposure_by_task_type'] == r['exposure_by_task_type']
    assert saved['recommendations'] == r['recommendations']


def test_additive_saving_driven_by_big_tasks_is_not_recommended(tmp_path):
    """Half the tasks are large and halve in cost, half are small and rise 60%: the mean unit difference is clearly down
    but the typical task is not cheaper, so the paired log-ratio gate refuses."""
    r = rep(tmp_path, {'a': (SAME, lambda i: 100.0 if i % 2 == 0 else 1.0), 'b': (SAME, lambda i: 50.0 if i % 2 == 0 else 1.6)})
    c = only(r)
    assert c['verdict'] == 'non-inferior within margin' and c['cost_change']['interval95'][1] < 0
    assert c['cost_ratio']['verdict'] == 'no detectable difference' and c['recommended'] is False


def test_old_attribution_runs_are_invalid_not_paired(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'eval' / 'x1.b.b0.json'
    m = json.loads(p.read_text())
    p.write_text(json.dumps({k: v for k, v in m.items() if k != 'attribution'}))  # priced before scoping existed
    r = cx.report(home, 'x1', resamples=300, tool_rows=[], meta={})
    assert [x['run_id'] for x in r['invalid_runs']] == ['x1.b.b0'] and 'time window (old)' in r['invalid_runs'][0]['reason']


def _capture_fixture_exposure(home, manifest):
    """Freeze synthetic eval attempts as the run would, before report time."""
    for f in (home / 'tokenscope' / 'eval').glob('*.json'):
        e = json.loads(f.read_text())
        arm = next(a for a in manifest['arms'] if a['label'] == e['label'])
        for a in e['attempts']:
            a['exposure_evidence'] = cx.ev.exposure_evidence(home, a, arm['exposure'], arm.get('profiles'), meta={})
        f.write_text(json.dumps(e))


def test_exposure_absent_needs_tool_evidence_and_loads_per_arm_profiles(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][0]['exposure'] = {'families': ['cce'], 'expect': 'absent'}
    m['arms'][0]['profiles'] = ['off']
    m['arms'][1]['exposure'] = {'families': ['cce'], 'expect': 'present'}
    m['arms'][1]['profiles'] = ['on']
    p.write_text(json.dumps(m))
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text())
        e['profiles'] = ['off'] if '.a.' in f.name else ['on']
        f.write_text(json.dumps(e))
    calls = []

    def fake(h, only=None, since=None, big_tokens=0, *, strict=False):
        assert strict
        calls.append(only)
        return [dict(ts=1.5, tool='terminal', family='cce', session='s')] if only == ['on'] else []
    monkeypatch.setattr(cx.sources, 'load_tool_results', fake)
    _capture_fixture_exposure(home, m)
    assert len(calls) == 72 and set(map(tuple, calls)) == {('off',), ('on',)}  # capture each attempt in its own profile
    calls.clear()
    r = cx.report(home, 'x1', resamples=300)
    assert calls == []  # reporting never reconstructs exposure from live history
    assert r['exposure']['b']['ok'] is True
    a = r['exposure']['a']
    assert a == dict(expect='absent', attempts=36, with_marker=0, covered=0, share=0.0, ok=False)  # silence is not evidence
    assert only(r)['exposure_failed'] == ['a'] and only(r)['recommended'] is False


def test_unknown_family_rejected(tmp_path, capsys):
    p = setup(tmp_path, arms=[{'label': 'full'}, {'label': 'p', 'exposure': {'families': ['cec'], 'expect': 'present'}}])
    code, _, err = cli(capsys, 'plan', p)
    assert code == 3 and 'unknown command families' in err


def _synth_with_profiles(tmp_path, suite_profiles=None, arm_profiles=None, run_profiles=None):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    if suite_profiles:
        m['suite_profiles'] = suite_profiles
    for a, pr in zip(m['arms'], arm_profiles or [None, None]):
        if pr:
            a['profiles'] = pr
    p.write_text(json.dumps(m))
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text())
        pr = (run_profiles or {}).get('a' if '.a.' in f.name else 'b')
        if pr:
            e['profiles'] = pr
        f.write_text(json.dumps(e))
    return home


def test_suite_profiles_are_part_of_the_pairing_check_for_arms_without_own_profiles(tmp_path):
    home = _synth_with_profiles(tmp_path, suite_profiles=['p1'], run_profiles={'a': ['p1'], 'b': ['p1']})
    assert cx.report(home, 'x1', resamples=300, tool_rows=[], meta={})['invalid_runs'] == []
    home2 = _synth_with_profiles(tmp_path / 'two', suite_profiles=['p1'], run_profiles={'a': ['p1'], 'b': ['p2']})
    inv = cx.report(home2, 'x1', resamples=300, tool_rows=[], meta={})['invalid_runs']
    assert len(inv) == 3 and all('over profiles [\'p2\']' in x['reason'] for x in inv)  # all of b's blocks
    home3 = _synth_with_profiles(tmp_path / 'three', suite_profiles=None, run_profiles={'a': ['p1'], 'b': None})
    assert len(cx.report(home3, 'x1', resamples=300, tool_rows=[], meta={})['invalid_runs']) == 3  # a ran restricted, suite says all


def test_eval_done_refuses_old_attribution_and_other_profiles_even_without_declared_profiles(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    env = {'TOKENSCOPE_ARM': 'a'}
    assert cx._eval_done(home, 'x1.a.b0', '1' * 64, 'a', env, None) is True
    with pytest.raises(cx.ExpError, match='another attribution method or profile set'):
        cx._eval_done(home, 'x1.a.b0', '1' * 64, 'a', env, ['p1'])  # run was priced over every profile
    p = home / 'tokenscope' / 'eval' / 'x1.a.b0.json'
    e = json.loads(p.read_text())
    e['profiles'] = ['p1']
    p.write_text(json.dumps(e))
    with pytest.raises(cx.ExpError, match='another attribution method or profile set'):
        cx._eval_done(home, 'x1.a.b0', '1' * 64, 'a', env, None)  # suite no longer restricts, the run was
    assert cx._eval_done(home, 'x1.a.b0', '1' * 64, 'a', env, ['p1']) is True
    e.pop('attribution')
    p.write_text(json.dumps(e))
    with pytest.raises(cx.ExpError, match='another attribution method or profile set'):
        cx._eval_done(home, 'x1.a.b0', '1' * 64, 'a', env, ['p1'])


def test_scoping_warning_when_an_arm_with_profiles_had_older_sessions_in_its_window(tmp_path):
    m = dict(arms=[dict(label='a', profiles=['pa']), dict(label='b'), dict(label='c')])
    att = lambda ex: {(0, 't', 1): dict(cost=dict(excluded_calls=ex))}  # noqa: E731
    by = {'a': att(3), 'b': att(5), 'c': att(0)}
    w = cx._scoping_warnings(m, by)
    assert len(w) == 1 and "arm 'a': 1 attempts" in w[0]  # b has no profile restriction: older sessions there are expected
    assert len(cx._scoping_warnings(dict(m, suite_profiles=['p']), by)) == 2  # the suite's profiles restrict b too
    assert cx._scoping_warnings(m, {'a': att(0)}) == []


def _with_tokens(home, split_for):
    """Give every attempt a token 4-vector: split_for(arm) -> (input, cache_read, cache_write, output); the arm's vector
    differs by task (+0..9%) so the per-task ratios vary."""
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text())
        for k, a in enumerate(e['attempts']):
            f_ = 1 + 0.03 * (k % 4) if e['label'] != 'a' else 1
            a['cost'].update(zip(('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens'),
                                 (None if x is None else round(x * f_) for x in split_for(e['label']))))
        f.write_text(json.dumps(e))


def test_price_corners_gate_the_recommendation_through_report(tmp_path):
    base = (1000, 600, 100, 100)
    # every token class halves: cheaper at every price
    home = tmp_path / 'one' / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _with_tokens(home, lambda arm: base if arm == 'a' else (500, 300, 50, 50))
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_ratio']['price_corners']['robust'] == 'saves' and c['recommended'] is True
    # the headline units say cheaper but the token split says dearer at every price (output tokens up 8x): not recommended
    home = tmp_path / 'two' / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _with_tokens(home, lambda arm: base if arm == 'a' else (500, 300, 50, 800))
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_ratio']['verdict'] == 'saves' and c['cost_ratio']['price_corners']['robust'] == 'costs more'
    assert c['recommended'] is False and 'across price corners: costs more' in cx.render(cx.report(home, 'x1', resamples=300))
    # a source whose input_tokens excludes the cache: corners are unreliable, not silently clamped
    home = tmp_path / 'three' / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _with_tokens(home, lambda arm: (100, 600, 100, 100))
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_ratio']['price_corners']['robust'] == 'unreliable' and c['recommended'] is False
    # cache writes not reported: unknown is not zero, so no corner verdict and no recommendation
    home = tmp_path / 'four' / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _with_tokens(home, lambda arm: base if arm == 'a' else (500, 300, None, 50))
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_ratio']['price_corners']['robust'] == 'unreliable' and c['recommended'] is False


def test_exposure_ignores_sessions_older_than_the_attempt_and_no_llm_attempts(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][1]['exposure'] = {'families': ['cce'], 'expect': 'present'}
    p.write_text(json.dumps(m))
    rows = [dict(ts=1.5, tool='terminal', family='cce', session='driver')]
    r = cx.report(home, 'x1', resamples=300, tool_rows=rows, meta={'driver': dict(started=0.5)})  # started before the attempts (1.0)
    assert r['exposure']['b']['with_marker'] == 0 and r['exposure']['b']['ok'] is False
    r = cx.report(home, 'x1', resamples=300, tool_rows=rows, meta={'driver': dict(started=1.2)})  # started during them
    assert r['exposure']['b']['with_marker'] == 36 and r['exposure']['b']['ok'] is True
    for f in (home / 'tokenscope' / 'eval').glob('x1.b.*.json'):  # tasks t0..t3 declared llm:false
        e = json.loads(f.read_text())
        for a in e['attempts'][:4]:
            a['cost'].update(status='known', reason='declared no llm', weighted=0.0)
        f.write_text(json.dumps(e))
    r = cx.report(home, 'x1', resamples=300, tool_rows=rows, meta={'driver': dict(started=1.2)})
    assert r['exposure']['b']['attempts'] == 24 and r['exposure']['b']['with_marker'] == 24
    assert r['exposure_by_task_type']['b']['code'] == r['exposure']['b']


def test_exposure_through_the_real_tool_result_loader(tmp_path):
    """No monkeypatching: state.db rows of the arm's profile reach the check with the keys it reads (session, ts, family)."""
    import sqlite3
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    p = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(p.read_text())
    m['arms'][0]['exposure'] = {'families': ['cce'], 'expect': 'absent'}
    m['arms'][0]['profiles'] = ['off']
    m['arms'][1]['exposure'] = {'families': ['cce'], 'expect': 'present'}
    m['arms'][1]['profiles'] = ['on']
    p.write_text(json.dumps(m))
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text())
        e['profiles'] = ['off'] if '.a.' in f.name else ['on']
        f.write_text(json.dumps(e))

    def state(profile, command):
        d = home / 'profiles' / profile
        d.mkdir(parents=True)
        calls = json.dumps([{'id': 'c1', 'function': {'name': 'terminal', 'arguments': json.dumps({'command': command})}}])
        with sqlite3.connect(d / 'state.db') as c:
            c.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,'
                      ' _compressed_summary INTEGER DEFAULT 0, active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)')
            c.executemany('INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp)'
                          ' VALUES (?,?,?,?,?,?,?)', [('s1', 'assistant', '', None, calls, None, 1.4),
                                                      ('s1', 'tool', 'x' * 400, 'c1', None, 'terminal', 1.5)])
    state('on', 'cce search "how does x work"')
    state('off', 'ls -la')
    _capture_fixture_exposure(home, m)
    r = cx.report(home, 'x1', resamples=300)
    assert r['exposure']['b'] == dict(expect='present', attempts=36, with_marker=36, covered=36, share=1.0, ok=True)
    assert r['exposure']['a'] == dict(expect='absent', attempts=36, with_marker=0, covered=36, share=0.0, ok=True)


# ---- missing evidence never makes an arm look cheaper ----------------------------------------------------------------

def _costs(home, arm, change):
    """Rewrite the cost block of the attempts of `arm`: change(task index, block) -> fields to update, or None."""
    for f in (home / 'tokenscope' / 'eval').glob(f'x1.{arm}.*.json'):
        e = json.loads(f.read_text())
        for i, a in enumerate(e['attempts']):
            a['cost'].update(change(i, int(f.stem[-1])) or {})
        f.write_text(json.dumps(e))


def test_a_failed_call_of_unknown_size_blocks_the_recommendation(tmp_path):
    """The arm's 5 units are what its answered calls used. One failed call that reported nothing may have used far more."""
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _costs(home, 'b', lambda i, b: dict(failed_calls=1, failed_unknown_calls=1, weighted_bounds=[5.0, 1_570_005.0]) if i == b == 0 else None)
    r = cx.report(home, 'x1', resamples=300)
    c = only(r)
    assert c['recommended'] is False and c['cost_ratio']['verdict'] == 'inconclusive' and c['cost_ratio']['unknown_pairs'] == 1
    assert '1 of 36 pairs' in cx.render(r) and 'between 5 and 43,617' in cx.render(r)
    cell = r['arms']['b']['types']['code']  # 35 attempts of 5.00 to 5.11 (180.0 in all) + the one that is only bounded
    assert cell['cost_per_success_bounds'] == [5, 43_617]  # (1,570,005 + 175 + 1.98) / 36 = 43,616.2, rounded outwards


def test_unknown_pairs_give_no_direction_either_way(tmp_path):
    unknown = dict(status='unknown', weighted=None)
    for name, spec in (('saves', {'a': (SAME, 10.0), 'b': (SAME, 5.0)}), ('costs more', {'a': (SAME, 5.0), 'b': (SAME, 10.0)})):
        for arm in 'ab':
            home = tmp_path / name / arm / 'h'
            synth(home, spec, TASKS, TYPES)
            assert only(cx.report(home, 'x1', resamples=300))['cost_ratio']['verdict'] == name
            _costs(home, arm, lambda i, b: unknown if i == b == 0 else None)
            c = only(cx.report(home, 'x1', resamples=300))
            assert c['cost_ratio']['verdict'] == 'inconclusive' and not c['recommended'] and not c['cost_change']['eligible']


def test_arms_recorded_by_different_sources_are_not_recommended(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    for arm, n in (('a', 0), ('b', 1)):
        _costs(home, arm, lambda i, b: dict(calls=1, failed_calls=0, transcript_calls=n))  # noqa: B023
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['recommended'] is False and 'transcripts' in c['recorded_differently'] and 'transcripts' in cx.render(cx.report(home, 'x1', resamples=300))


# ---- every scheduled run counts (#133) -------------------------------------------------------------------------------

def _drop(home, run_id, how):
    p = home / 'tokenscope' / 'eval' / f'{run_id}.json'
    if how == 'missing':
        p.unlink()
    elif how == 'invalid':
        p.write_text(json.dumps({**json.loads(p.read_text()), 'suite_sha256': '2' * 64}))
    else:  # a readable manifest that lost one attempt
        e = json.loads(p.read_text())
        p.write_text(json.dumps({**e, 'attempts': e['attempts'][1:]}))


def _r12(home):
    from test_optimise import snap

    from tokenscope import optimise as op
    return op.r12_compression(snap(experiments=op._experiments(home)))


@pytest.mark.parametrize('how', ['missing', 'invalid'])
@pytest.mark.parametrize('against', ['quality', 'cost'])
def test_dropping_the_run_that_speaks_against_an_arm_gives_no_recommendation(tmp_path, how, against):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (lambda i, b: against != 'quality' or b != 3, 5.0)}, TASKS, TYPES, blocks=4)
    if against == 'cost':
        _costs(home, 'b', lambda i, b: dict(weighted=100.0) if b == 3 else None)
    full = only(cx.report(home, 'x1', resamples=300))
    assert not full['recommended'] and full['unpaired_attempts'] == 0 and _r12(home) == []
    assert (full['verdict'] if against == 'quality' else full['cost_ratio']['verdict']) in ('quality cost detected', 'costs more')
    _drop(home, 'x1.b.b3', how)  # the 36 pairs left all pass, at half the cost
    r = cx.report(home, 'x1', resamples=300)
    c = only(r)
    assert (c['paired_attempts'], c['unpaired_attempts']) == (36, 12) and c['quality_difference'] == 0
    assert c['verdict'] == c['cost_ratio']['verdict'] == 'inconclusive' and not c['cost_change']['eligible']
    assert not c['recommended'] and r['recommendations'] == {'code': None} and _r12(home) == []
    assert '12 of 48 scheduled pairs are missing' in cx.render(r)


def test_a_dropped_run_creates_no_verdict_against_an_arm_either(tmp_path):
    from test_optimise import snap

    from tokenscope import optimise as op
    for name, spec in (('quality', {'a': (SAME, 10.0), 'b': (lambda i, b: False, 5.0)}), ('cost', {'a': (SAME, 5.0), 'b': (SAME, 10.0)})):
        home = tmp_path / name / 'h'
        synth(home, spec, TASKS, TYPES, blocks=4)
        p = home / 'tokenscope' / 'compress' / 'x1.json'
        m = json.loads(p.read_text())
        m['arms'][1]['kind'] = 'batch'
        p.write_text(json.dumps(m))
        assert op._batch_verdicts(snap(experiments=op._experiments(home)))[0] in ('quality cost', 'costs more')
        _drop(home, 'x1.a.b0', 'missing')  # a run of the baseline counts as much as one of the arm
        assert op._batch_verdicts(snap(experiments=op._experiments(home)))[0] == 'inconclusive'


def test_a_run_that_lost_an_attempt_counts_as_incomplete_even_when_both_arms_lost_it(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    assert only(cx.report(home, 'x1', resamples=300))['recommended']
    for arm in 'ab':
        _drop(home, f'x1.{arm}.b0', 'one attempt')
        c = only(cx.report(home, 'x1', resamples=300))
        assert c['unpaired_attempts'] == 1 and not c['recommended']


def test_a_missing_run_of_another_arm_touches_no_pair_and_blocks_nothing(tmp_path):
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0), 'c': (SAME, 4.0)}, TASKS, TYPES)
    before = only(cx.report(home, 'x1', resamples=300))
    _drop(home, 'x1.c.b0', 'missing')
    r = cx.report(home, 'x1', resamples=300)
    assert only(r) == before and before['recommended'] and not only(r, arm='c')['recommended']
    assert r['recommendations']['code'] == {'arm': 'b', 'eligible': ['b']}


FAILED_BLIND = dict(failed_calls=1, failed_unknown_calls=1, weighted_bounds=[5.0, 1_570_005.0])  # one call that reported nothing
NOT_REPORTED = dict(status='unknown', weighted=None)


@pytest.mark.parametrize('unknown', [FAILED_BLIND, NOT_REPORTED], ids=['failed call', 'attempt'])
def test_one_unknown_cost_keeps_every_comparison_and_r12_from_a_verified_saving(tmp_path, unknown):
    """#128, through to R12: the additive change, the paired ratio and the price corners each need every pair exact."""
    home = tmp_path / 'h'
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES)
    _with_tokens(home, lambda arm: (1000, 600, 100, 100) if arm == 'a' else (500, 300, 50, 50))
    c = only(cx.report(home, 'x1', resamples=300))
    assert c['cost_change']['eligible'] and c['cost_ratio']['verdict'] == c['cost_ratio']['price_corners']['robust'] == 'saves'
    (f,) = _r12(home)
    assert f['evidence_level'] == 'experimentally_verified'
    _costs(home, 'b', lambda i, b: unknown if i == b == 0 else None)
    c = only(cx.report(home, 'x1', resamples=300))
    assert not c['cost_change']['eligible'] and c['cost_ratio']['verdict'] == 'inconclusive'
    assert c['cost_ratio']['price_corners']['robust'] == 'unreliable' and not c['recommended'] and _r12(home) == []


def test_plan_counts_every_block_as_a_run_and_says_what_repeats_cannot_do(tmp_path, capsys):
    tasks = [{'id': f't{i}', 'cmd': [PY, '-c', 'pass'], 'llm': False} for i in range(10)]
    p = setup(tmp_path, tasks, blocks=4)
    # two arms, four blocks: each arm runs each task four times (this said 2)
    assert sum(s['arm'] == 'full' for s in cx.schedule(exp_data(blocks=4))) == 4
    out = cli(capsys, 'plan', p)[1]
    assert '4 runs per arm and task' in out and 'at least 72 different tasks' in out
    d = json.loads(cli(capsys, 'plan', p, '--json')[1])
    assert d['min_tasks'] == 72 and d['min_paired_attempts'] == 72
    assert d['cost_power']['detectable_saving_if_run_noise'] == round(cx.paired.detectable_saving(cx.SIGMA_PRIOR / 2, 10), 4)
    assert [cx.min_tasks(m) for m in (0.10, 0.15)] == [36, 23]


def test_cells_show_models_and_prompt_sizes_and_older_manifests_stay_unknown():
    cost = dict(status='known', weighted=1.0, weighted_bounds=[1.0, 1.0], calls=1, failed_calls=0, models=['m1'],
                first_prompt_tokens=100, peak_prompt_tokens=300, compressions=1)
    a = dict(passed=True, started_at=0.0, ended_at=5.0, check_s=1.0, cost=cost)
    b = dict(a, cost=dict(cost, models=['m2'], first_prompt_tokens=None))
    cell = cx._cell([a, b])
    assert cell['models'] == ['m1', 'm2'] and cell['per_attempt']['first_prompt_tokens'] is None
    assert cell['per_attempt']['peak_prompt_tokens'] == 300 and cell['per_attempt']['compressions'] == 1 and cell['per_attempt']['check_s'] == 1
    old = dict(passed=True, started_at=0.0, ended_at=5.0, cost=dict(status='known', weighted=1.0, weighted_bounds=[1.0, 1.0]))
    cell = cx._cell([a, old])
    assert cell['models'] is None and cell['per_attempt']['compressions'] is None and cell['per_attempt']['check_s'] is None


@pytest.mark.parametrize('kind, models, blocked', [
    ('prune', (['big'], ['small']), True), ('summarise', (['big'], ['big', 'cheap']), False), ('prune', (['big'], ['big[1m]']), False),
    ('prune', (['big'], ['unknown']), False), ('other', (['big'], ['small']), False)])
def test_a_saving_on_another_model_is_not_the_arms(tmp_path, kind, models, blocked):
    rep(tmp_path, {'a': (SAME, 10.0), 'b': (SAME, 5.0)})
    home = tmp_path / 'h'
    path = home / 'tokenscope' / 'compress' / 'x1.json'
    m = json.loads(path.read_text(encoding='utf-8'))
    m['arms'][1]['kind'] = kind
    path.write_text(json.dumps(m), encoding='utf-8')
    for f in (home / 'tokenscope' / 'eval').glob('x1.*.json'):
        e = json.loads(f.read_text(encoding='utf-8'))
        for a in e['attempts']:
            a['cost']['models'] = models[e['label'] == 'b']
        f.write_text(json.dumps(e), encoding='utf-8')
    r = cx.report(home, 'x1', resamples=300)
    c = only(r)
    assert (c['other_models'], c['recommended']) == ((36, False) if blocked else (0, True))
    assert ('ran on different models' in cx.render(r)) is blocked and bool(_r12(home)) is not blocked


# ---- declared conditions ---------------------------------------------------------------------------------------------

def smaller(per='average', by=100, **kw):
    return {'arm': 'b', 'measure': 'first_prompt_tokens', 'per': per, 'below_baseline_by': by, **kw}


def has(arm, per, measure='compressions', **bound):
    return dict(arm=arm, measure=measure, per=per, **bound)


def declared(home, change=lambda e, a: None, name='x1', status='complete', **declare):
    """The runs of `synth` under an experiment file with these declarations. `change(eval manifest, attempt)` edits what was recorded;
    before it, arm a starts with 1,000 tokens in 10 calls and arm b with 800 in 6."""
    synth(home, {'a': (SAME, 10.0), 'b': (SAME, 5.0)}, TASKS, TYPES, name=name)
    path = home / 'tokenscope' / 'compress' / f'{name}.json'
    path.write_text(json.dumps({**json.loads(path.read_text(encoding='utf-8')), **declare, 'status': status}), encoding='utf-8')
    for f in (home / 'tokenscope' / 'eval').glob(f'{name}.*.json'):
        e = json.loads(f.read_text(encoding='utf-8'))
        for a in e['attempts']:
            a['cost'].update(first_prompt_tokens=1000 if e['label'] == 'a' else 800, calls=10 if e['label'] == 'a' else 6)
            change(e, a)
        f.write_text(json.dumps(e), encoding='utf-8')
    return cx.report(home, name, resamples=300)


def one(run_id, **cost):
    """A change of the cost block of task t3 in one run."""
    return lambda e, a: a['cost'].update(cost) if (e['run_id'], a['task']) == (run_id, 't3') else None


@pytest.mark.parametrize('condition, change, state, why', [
    (smaller('pair', 1), one('x1.b.b0'), 'met', None),
    (smaller('pair', 1), one('x1.b.b0', first_prompt_tokens=1200), 'failed', '1 of 36 pairs do not meet it, 1 the wrong way round'),
    (smaller('pair', 1), one('x1.b.b0', first_prompt_tokens=1000), 'failed', '1 of 36 pairs do not meet it'),
    (smaller('pair', 1), one('x1.a.b0', first_prompt_tokens=None), 'unknown', 'first prompt unknown for 1 of 36 pairs'),
    (smaller('average', 200), one('x1.b.b0'), 'met', None),
    (smaller('average', 200), one('x1.b.b0', first_prompt_tokens=801), 'failed', 'the gap is too small: 200 tokens on average'),
    (smaller('average', 100), one('x1.b.b0', first_prompt_tokens=None), 'unknown', 'first prompt unknown for 1 of 36 pairs'),
    # calls of the attempt may be missing, so the first one that is there may not have been the first
    (smaller('average', 100), one('x1.b.b0', capture_gap=5.0), 'unknown', 'first prompt unknown for 1 of 36 pairs')])
def test_only_a_condition_that_is_met_leads_to_a_recommendation(tmp_path, condition, change, state, why):
    r = declared(tmp_path / 'h', change, conditions=[condition])
    [c] = r['conditions']
    assert c['state'] == state and (c['why'] or '').startswith(why or '')
    text = cx.render(r)
    assert (r['recommendations']['code'] is not None) is (state == 'met') is only(r)['recommended'] is not text.startswith('no result about the treatment')
    if state != 'met':
        assert why in text[:text.index('tokenscope compress-experiment report')] and 'no recommendation for code' in text


def first(run_id, k, **cost):
    """A change of the cost block of the first k tasks of one run."""
    return lambda e, a: a['cost'].update(cost) if e['run_id'] == run_id and int(a['task'][1:]) < k else None


def ran(e, a, run=None, cost=None, **over):
    """What a run under a declared version command records. `cost` and `over` change task t3 of the run `run`."""
    a.update(agent_version='1.0', fault=False)
    a['cost']['models'] = ['m1']
    if (e['run_id'], a['task']) == (run, 't3'):
        a['cost'].update(cost or {})
        a.update(over)


def compressed(where):
    """One compression in the attempts that `where(arm, task number)` names, none in the others."""
    return lambda e, a: a['cost'].update(compressions=int(where(e['label'], int(a['task'][1:]))))


FEWER = has('b', 'average', 'calls', below_baseline_share=0.3)
FEWER_MOSTLY = has('b', 'pair', 'calls', below_baseline_share=0.3, share=0.8)
MOSTLY = has('b', 'attempt', at_least=1, share=0.8)
NEVER = has('a', 'attempt', at_most=0)
VERSION = {'cmd': ['agent', '--version'], 'expect': '1.0'}


@pytest.mark.parametrize('declare, change, state, why', [
    # calls: 6 against 10 is 40% fewer
    (dict(conditions=[FEWER]), one('x1.b.b0'), 'met', None),
    (dict(conditions=[{**FEWER, 'below_baseline_share': 0.4}]), one('x1.b.b0'), 'met', None),  # exactly on the bound
    (dict(conditions=[FEWER]), lambda e, a: a['cost'].update(calls=8) if e['label'] == 'b' else None, 'failed', 'the gap is too small: 20% on average'),
    (dict(conditions=[FEWER]), one('x1.b.b0', calls=None), 'unknown', 'calls unknown for 1 of 36 pairs'),
    (dict(conditions=[FEWER]), one('x1.b.b0', status='unknown', reason='no ledger rows in the window', calls=0, weighted=None), 'unknown', 'calls unknown for 1'),
    (dict(conditions=[FEWER_MOSTLY]), first('x1.b.b0', 7, calls=9), 'met', None),
    (dict(conditions=[FEWER_MOSTLY]), first('x1.b.b0', 8, calls=9), 'failed', '8 of 36 pairs do not meet it'),
    (dict(conditions=[has('b', 'pair', 'calls', below_baseline_share=0.3)]), one('x1.a.b0', calls=0), 'failed', '1 of 36 pairs'),
    # compressions: at least one in 80% of an arm's attempts, none in the baseline's
    (dict(conditions=[MOSTLY]), compressed(lambda arm, i: i > 1), 'met', None),
    (dict(conditions=[MOSTLY]), compressed(lambda arm, i: i > 2), 'failed', '9 of 36 attempts do not meet it'),
    (dict(conditions=[MOSTLY]), lambda e, a: a['cost'].update(compressions=None if a['task'] == 't0' else 1), 'unknown', 'compressions unknown for 3 of 36 attempts'),
    (dict(conditions=[NEVER]), compressed(lambda arm, i: arm == 'b'), 'met', None),
    (dict(conditions=[NEVER]), compressed(lambda arm, i: arm == 'b' or not i), 'failed', '3 of 36 attempts do not meet it'),
    (dict(conditions=[NEVER]), lambda e, a: None, 'unknown', 'compressions unknown for 36 of 36 attempts'),
    (dict(conditions=[has('b', 'average', 'calls', at_most=6)]), one('x1.b.b0'), 'met', None),
    (dict(conditions=[has('b', 'average', 'calls', at_least=6.5)]), one('x1.b.b0'), 'failed', '6 on average'),
    (dict(conditions=[has('b', 'average', 'calls', at_most=6)]), one('x1.b.b0', calls=None), 'unknown', 'calls unknown for 1 of 36 attempts'),
    # one model and one agent version in every attempt of both arms
    (dict(model='m1'), ran, 'met', None),
    (dict(model='m1[1m]'), ran, 'met', None),
    (dict(model='same'), ran, 'met', None),
    (dict(model='m1'), lambda e, a: ran(e, a, 'x1.a.b0', dict(models=['m1', 'm2'])), 'failed', 'seen m1 in 72, m2 in 1 of 72 attempts'),
    (dict(model='same'), lambda e, a: ran(e, a, 'x1.a.b0', dict(models=['m2'])), 'failed', 'seen m1 in 71, m2 in 1 of 72 attempts'),
    (dict(model='m2'), ran, 'failed', 'seen m1 in 72 of 72 attempts'),
    (dict(model='m1'), lambda e, a: ran(e, a, 'x1.a.b0', dict(models=['unknown'])), 'unknown', 'model unknown for 1 of 72 attempts'),
    (dict(model='same'), lambda e, a: ran(e, a, 'x1.a.b0', dict(models=[])), 'unknown', 'model unknown for 1 of 72 attempts'),
    (dict(agent_version=VERSION), ran, 'met', None),
    (dict(agent_version={**VERSION, 'expect': 'same'}), ran, 'met', None),
    (dict(agent_version={**VERSION, 'expect': '1.1'}), ran, 'failed', 'seen 1.0 in 72 of 72 attempts'),
    (dict(agent_version={**VERSION, 'expect': 'same'}), lambda e, a: ran(e, a, 'x1.b.b2', agent_version='1.1'), 'failed', 'seen 1.0 in 71, 1.1 in 1 of 72'),
    (dict(agent_version=VERSION), lambda e, a: ran(e, a, 'x1.b.b2', agent_version=None), 'unknown', 'agent version unknown for 1 of 72 attempts'),
    (dict(agent_version=VERSION), one('x1.b.b0'), 'unknown', 'agent version unknown for 72 of 72 attempts'),
    (dict(max_fault_share=0.03), ran, 'met', None),
    (dict(max_fault_share=0.03), lambda e, a: ran(e, a) or a.update(fault=(e['label'], a['task']) == ('b', 't0')), 'failed', '3 of 72 attempts'),
    (dict(max_fault_share=0.03), lambda e, a: ran(e, a, 'x1.b.b0', fault=None), 'unknown', 'machine fault or failed work unknown for 1 of 72 attempts'),
    (dict(max_fault_share=0.03), one('x1.b.b0'), 'unknown', 'machine fault or failed work unknown for 72 of 72 attempts')])
def test_every_kind_of_condition_met_failed_and_unknown(tmp_path, declare, change, state, why):
    r = declared(tmp_path / 'h', change, **declare)
    [c] = r['conditions']
    assert c['state'] == state and (c['why'] is None if why is None else c['why'].startswith(why)), c
    assert (r['recommendations']['code'] is not None) is (state == 'met') is only(r)['recommended']
    text = cx.render(r)
    assert text.startswith('no result about the treatment') is (state != 'met') and f'condition {state.upper()}: {c["text"]}' in text


def test_a_fault_has_no_model_to_check_but_its_cost_is_still_unknown(tmp_path):
    silent = dict(models=[], calls=0, status='unknown', reason='no ledger rows in the window', weighted=None)
    r = declared(tmp_path / 'h', lambda e, a: ran(e, a, 'x1.b.b0', silent, fault=True), model='m1', max_fault_share=0.03)
    assert [c['state'] for c in r['conditions']] == ['met', 'met'] and not r['no_result']
    assert r['recommendations']['code'] is None and only(r)['cost_ratio']['unknown_pairs'] == 1


@pytest.mark.parametrize('declare', [
    dict(model=''), dict(model=1), dict(agent_version='1.0'), dict(agent_version={'cmd': ['x']}), dict(agent_version={'cmd': [], 'expect': 'same'}),
    dict(agent_version={'cmd': 'x', 'expect': 'same'}), dict(agent_version={'cmd': ['x'], 'expect': ''}), dict(max_fault_share=1),
    dict(max_fault_share=-0.1), dict(max_fault_share=True)])
def test_bad_model_version_and_fault_declarations_are_refused(tmp_path, capsys, declare):
    code, _, err = cli(capsys, 'plan', setup(tmp_path, **declare))
    assert code == 3 and next(iter(declare)) in err


def test_a_missing_run_leaves_a_condition_unknown(tmp_path):
    declared(tmp_path, conditions=[smaller()])
    (tmp_path / 'tokenscope' / 'eval' / 'x1.b.b1.json').unlink()
    [c] = cx.report(tmp_path, 'x1', resamples=300)['conditions']
    assert (c['state'], c['unknown'], c['scheduled']) == ('unknown', 12, 36)


def test_another_task_type_cannot_meet_the_condition_for_one(tmp_path):
    types = {t: 'chat' if t in ('t10', 't11') else 'code' for t in TASKS}
    r = declared(tmp_path, lambda e, a: a['cost'].update(first_prompt_tokens=990) if e['label'] == 'b' and types[a['task']] == 'chat' else None,
                 conditions=[smaller()], task_types=types)
    assert r['conditions'][0]['state'] == 'met' and r['conditions'][0]['by_task_type']['chat']['state'] == 'failed'
    assert list(r['no_result']) == ['b / chat'] and r['recommendations'] == {'code': {'arm': 'b', 'eligible': ['b']}, 'chat': None}
    assert cx.render(r).startswith('no result about the treatment for b / chat')


def test_an_experiment_without_conditions_reports_as_before(tmp_path):
    r = declared(tmp_path)
    assert not {'conditions', 'no_result'} & set(r) and 'conditions_not_met' not in only(r) and only(r)['recommended']
    assert 'condition' not in cx.render(r)


@pytest.mark.parametrize('conditions', [
    [], {}, ['x'], [smaller(arm='full')], [smaller(arm='nope')], [smaller(measure='weighted')], [smaller(per='task')], [smaller(by=0)],
    [smaller(at_most=1)], [smaller('attempt')], [smaller(share=0.5)], [smaller('pair', share=0)], [smaller('pair', share=1.1)],
    [has('b', 'pair', at_least=1)], [has('b', 'attempt', at_least=-1)], [has('b', 'attempt')], [has('b', 'average', below_baseline_share=1.5)],
    [smaller(by=True)], [smaller(by='1')], [smaller(more=1)], [{'arm': 'b'}], [smaller(per=[])], [smaller(arm=[])]])
def test_bad_conditions_are_refused(tmp_path, capsys, conditions):
    p = setup(tmp_path, arms=[{'label': 'full'}, {'label': 'b'}], conditions=conditions)
    code, _, err = cli(capsys, 'plan', p)
    assert code == 3 and 'condition' in err


def test_plan_prints_the_conditions_and_they_cannot_change_after_the_first_run(tmp_path, capsys):
    arms = [{'label': 'full'}, {'label': 'b'}]
    p = setup(tmp_path, arms=arms, conditions=[smaller(by=7500)])
    code, out, _ = cli(capsys, 'plan', p)
    assert code == 0 and 'first prompt of b at least 7,500 tokens below full, on average over the pairs' in out and 'no arm declares' not in out
    assert len(json.loads(cli(capsys, 'plan', p, '--json')[1])['conditions']) == 1
    setup(tmp_path, arms=arms, blocks=1, conditions=[smaller(by=7500)])
    assert cli(capsys, 'run', p, '--home', tmp_path / 'h')[0] == 0
    setup(tmp_path, arms=arms, blocks=1, conditions=[smaller(by=10)])
    code, _, err = cli(capsys, 'run', p, '--home', tmp_path / 'h')
    assert code == 3 and 'changed since the first run' in err


def test_the_look_after_a_block_stops_only_when_no_arm_can_still_be_recommended(tmp_path, monkeypatch, capsys):
    """The look reads prompt sizes: passes and costs that speak for or against the arm change nothing."""
    sizes, passed = {}, []

    def fake(home, sp, label, run_id, **kw):
        synth(home, {label: (lambda i, b: label in passed, 10.0)}, ['a'], {'a': 'x'}, blocks=1, name='scratch')
        e = json.loads((home / 'tokenscope' / 'eval' / f'scratch.{label}.b0.json').read_text(encoding='utf-8'))
        e.update(run_id=run_id, suite_sha256=cx.ev.suite_hash(cx.ev.load_suite(sp)))
        e['attempts'][0]['cost'].update(first_prompt_tokens=sizes[label], calls=1)
        write(home / 'tokenscope' / 'eval' / f'{run_id}.json', e)
        (home / 'tokenscope' / 'compress' / 'scratch.json').unlink()
    monkeypatch.setattr(cx.ev, 'run_suite', fake)
    arms = [{'label': 'full'}, {'label': 'b'}, {'label': 'c'}]
    p = setup(tmp_path, tasks=[{'id': 'a', 'cmd': ['x']}], arms=arms, conditions=[smaller(), smaller(arm='c')], blocks=3)
    for n, (b, c, ok, stops) in enumerate([(900, 900, (), False), (900, 950, ('full',), False), (950, None, ('b', 'c'), True), (950, 950, ('full', 'b', 'c'), True)]):
        sizes.update(full=1000, b=b, c=c)
        passed[:] = ok
        home = tmp_path / f'h{n}'
        code, _, err = cli(capsys, 'run', p, '--confirm-spend', '--home', home)
        runs = len(list((home / 'tokenscope' / 'eval').glob('e1.*.json')))
        assert (code, runs) == ((4, 3) if stops else (0, 9)), err
        assert not stops or 'the others were not started' in err
        assert cx.load_manifest(home, 'e1')['status'] == ('stopped' if stops else 'complete')
    assert cli(capsys, 'run', p, '--confirm-spend', '--home', home)[0] == 4  # the same command does not go on
    assert len(list((home / 'tokenscope' / 'eval').glob('e1.*.json'))) == 3


def test_an_experiment_whose_conditions_are_not_met_is_no_evidence_against_batching(tmp_path):
    from test_optimise import snap

    from tokenscope import optimise as op
    for by, want in ((100, True), (300, False)):
        home = tmp_path / str(by)
        declared(home, lambda e, a: a.update(passed=e['label'] == 'a'), conditions=[smaller(by=by)],
                 arms=[dict(label='a', kind='other', env={}), dict(label='b', kind='batch', env={})])
        assert (op._batch_verdicts(snap(experiments=op._experiments(home))) is not None) is want


# ---- the look between arm-blocks, and the version before the first run -----------------------------------------------

def look(home, runs, change=lambda e, a: None, **declare):
    """`_stop_if_void` after `runs` arm-blocks: the text it stops with, or None."""
    declared(home, change, **declare)
    try:
        cx._stop_if_void(home, cx.load_manifest(home, 'x1'), runs)
    except cx.Stopped as ex:
        assert cx.load_manifest(home, 'x1')['status'] == 'stopped'
        return str(ex)


def test_a_look_stops_only_for_what_the_remaining_runs_cannot_repair(tmp_path):
    # 3 blocks of arms a, b: 72 attempts, 12 in each arm-block. A gap that never varies and is too small stops it
    assert 'the gap is too small' in look(tmp_path / 'fixed', 2, conditions=[smaller(by=201)])
    near = lambda e, a: a['cost'].update(calls=6 if int(a['task'][1:]) % 3 else 10) if e['label'] == 'b' else None  # noqa: E731
    assert look(tmp_path / 'near', 2, near, conditions=[FEWER]) is None  # 26.7% fewer so far, 30% wanted: a near miss that varies
    assert 'the gap is too small: 0%' in look(tmp_path / 'none', 2, lambda e, a: a['cost'].update(calls=10), conditions=[FEWER])
    # an arm's condition waits until both arms have run the block; the whole experiment is judged after every arm-block
    assert look(tmp_path / 'half', 1, conditions=[smaller(by=201)]) is None
    assert 'model m2' in look(tmp_path / 'model', 1, ran, model='m2')


@pytest.mark.parametrize('misses, stops', [(7, False), (8, True)])
def test_a_look_counts_misses_against_the_whole_experiment(tmp_path, misses, stops):
    """At least 80% of 36 attempts: 7 misses in the first 12 can still be made up for, 8 cannot."""
    assert (look(tmp_path, 2, compressed(lambda arm, i: i >= misses), conditions=[MOSTLY]) is not None) is stops


@pytest.mark.parametrize('faults, stops', [(2, False), (3, True)])
def test_a_look_counts_faults_against_the_whole_experiment(tmp_path, faults, stops):
    """At most 3% of 72 attempts is 2, although 2 are 17% of the first 12."""
    change = lambda e, a: ran(e, a) or a.update(fault=int(a['task'][1:]) < faults)  # noqa: E731
    assert (look(tmp_path, 1, change, max_fault_share=0.03) is not None) is stops


def versioned(tmp_path, expect):
    """An experiment whose version command prints what the file `version` holds, and fails without it."""
    cmd = [PY, '-c', 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).read_text())', str(tmp_path / 'version')]
    return setup(tmp_path, tasks=[{'id': 'a', 'cmd': [PY, '-c', 'pass']}], blocks=1, agent_version={'cmd': cmd, 'expect': expect})


def test_the_agent_version_is_recorded_per_attempt_and_checked_before_quota_is_spent(tmp_path, capsys):
    home, evals = tmp_path / 'h', tmp_path / 'h' / 'tokenscope' / 'eval'
    p = versioned(tmp_path, 'same')
    code, _, err = cli(capsys, 'run', p, '--confirm-spend', '--home', home)
    assert code == 3 and 'version cannot be read' in err and not evals.exists()
    (tmp_path / 'version').write_text('agent 1.0\nsecond line')
    assert cli(capsys, 'run', p, '--confirm-spend', '--home', home)[0] == 0
    [a] = json.loads((evals / 'e1.prune.b0.json').read_text(encoding='utf-8'))['attempts']
    assert a['agent_version'] == 'agent 1.0' and a['fault'] is False
    (evals / 'e1.prune.b0.json').rename(tmp_path / 'gone')  # one run is still due, and the agent was updated
    (tmp_path / 'version').write_text('agent 1.1')
    code, _, err = cli(capsys, 'run', p, '--confirm-spend', '--home', home)
    assert code == 3 and 'version agent 1.1; this experiment started with agent 1.0' in err
    code, _, err = cli(capsys, 'run', versioned(tmp_path, 'agent 2'), '--confirm-spend', '--home', tmp_path / 'other')
    assert code == 3 and 'this experiment declares agent 2' in err and not (tmp_path / 'other' / 'tokenscope' / 'eval').exists()


@pytest.mark.parametrize('ago, waits', [(100, [500]), (601, []), (-3600, [600])], ids=['during the wait', 'after it', 'clock set back'])
def test_a_resumed_run_still_waits_until_the_cache_is_cold(tmp_path, ago, waits):
    """The wait between arm-blocks was skipped when the experiment was stopped during it and started again at once."""
    tasks = [{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}]
    p, home, slept = setup(tmp_path, tasks=tasks, blocks=1, cooldown_s=600), tmp_path / 'h', []

    def stop(seconds):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cx.run_experiment(home, p, False, False, False, False, sleep=stop, log=lambda x: None)
    path = home / 'tokenscope' / 'eval' / 'e1.full.b0.json'
    m = json.loads(path.read_text(encoding='utf-8'))
    m['attempts'][0].update(started_at=time.time() - ago - 1, ended_at=time.time() - ago)
    write(path, m)
    cx.run_experiment(home, p, False, False, False, False, sleep=slept.append, log=lambda x: None)
    assert slept == [pytest.approx(x, abs=30) for x in waits]
    cx.run_experiment(home, p, False, False, False, False, sleep=stop, log=lambda x: None)  # nothing left to run, nothing to wait for


def test_an_arm_block_that_was_cut_off_is_refused_before_the_wait(tmp_path):
    p, home = setup(tmp_path, tasks=[{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}], blocks=1, cooldown_s=600), tmp_path / 'h'
    cx.run_experiment(home, p, False, False, False, False, sleep=lambda s: None, log=lambda x: None)
    (home / 'tokenscope' / 'eval' / 'e1.prune.b0.json').unlink()  # its outcomes are there
    waits = []
    with pytest.raises(FileExistsError, match='e1.prune.b0'):
        cx.run_experiment(home, p, False, False, False, False, sleep=waits.append, log=lambda x: None)
    assert not waits


def flaky(tmp_path, *fails):
    """An experiment whose version command fails on the calls numbered in `fails`."""
    code = ('import pathlib, sys; p = pathlib.Path(sys.argv[1]); n = int(p.read_text()) + 1 if p.exists() else 1; p.write_text(str(n)); '
            f'sys.exit(1) if n in {fails} else print("agent 1.0")')
    return setup(tmp_path, tasks=[{'id': 'a', 'cmd': [PY, '-c', 'pass']}], blocks=1,
                 agent_version={'cmd': [PY, '-c', code, str(tmp_path / 'calls')], 'expect': 'same'})


def test_one_failed_look_at_the_version_does_not_end_an_experiment(tmp_path, capsys, monkeypatch):
    """The attempts are paid for, and one attempt without a version leaves the whole experiment without a result."""
    monkeypatch.setattr(cx.ev, 'VERSION_PAUSE', 0)
    home = tmp_path / 'h'
    code, _, err = cli(capsys, 'run', flaky(tmp_path, 1, 3, 4), '--confirm-spend', '--home', home)
    assert code == 0, err
    assert (tmp_path / 'calls').read_text() == '6'  # 2 before the first run, 3 for the first attempt, 1 for the second
    assert cx.report(home, 'e1', resamples=100)['conditions'][0]['state'] == 'met'


def test_a_version_that_cannot_be_read_stays_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cx.ev, 'VERSION_PAUSE', 0)
    home = tmp_path / 'h'
    code, _, err = cli(capsys, 'run', flaky(tmp_path, 2, 3, 4), '--confirm-spend', '--home', home)
    assert code == 4 and 'agent version unknown for 1 of 1 attempts' in err


@pytest.mark.docs
@pytest.mark.parametrize('arms, good, bad', [
    (('sequential', 'batch'), dict(calls=6), dict(calls=8)), (('off', 'on'), dict(compressions=1), dict(compressions=0))])
def test_the_declarations_in_the_protocols_of_144_and_145_are_enforced(tmp_path, arms, good, bad):
    """Their experiment files come with their tasks; until then the protocol document holds the declarations to put in."""
    text = (Path(__file__).resolve().parent.parent / 'docs' / 'experiment-protocols.md').read_text(encoding='utf-8')
    [d] = [x for x in map(json.loads, re.findall(r'```json\n(.*?)```', text, re.S)) if {c['arm'] for c in x['conditions']} <= set(arms)]
    cx.validate(dict(experiment='x', suite='s.json', baseline=arms[0], arms=[dict(label=a) for a in arms], **d))
    assert set(d) == {'conditions', *cx.WIDE} and d['max_fault_share'] == 0.03 and d['model'] == d['agent_version']['expect'] == 'same'
    d['conditions'] = [{**c, 'arm': 'ab'[arms.index(c['arm'])]} for c in d['conditions']]

    def recommended(name, over, base=dict(calls=10, compressions=0), **attempt):
        def change(e, a):
            ran(e, a, 'x1.b.b0', **attempt)
            a['cost'].update(base if e['label'] == 'a' else over)
        r = declared(tmp_path / name, change, **d)
        assert all(c['state'] == 'met' for c in r['conditions']) is not bool(r['no_result'])
        return r['recommendations']['code'] is not None
    assert recommended('met', good)
    assert not recommended('failed', bad) and not recommended('unknown', dict.fromkeys(good)) and not recommended('version', good, agent_version='2')
    if arms[0] == 'off':  # a baseline that compressed was no baseline
        assert not recommended('baseline', good, dict(calls=10, compressions=1))


# ---- one running copy ------------------------------------------------------------------------------------------------

# an attempt that says it has begun and then lasts until the test lets it end
HOLD = ('import pathlib, sys, time; d = pathlib.Path(sys.argv[1]); (d / "begun").open("a").write("x"); end = time.time() + 20\n'
        'while not (d / "go").exists() and time.time() < end: time.sleep(0.02)')


@pytest.fixture
def running(tmp_path):
    """The experiment e1 in a process of its own, in the middle of its first attempt: (process, home, experiment file)."""
    p = setup(tmp_path, tasks=[{'id': 'a', 'cmd': [PY, '-c', HOLD, str(tmp_path)], 'llm': False}], blocks=1)
    home = tmp_path / 'h'
    first = subprocess.Popen([PY, '-m', 'tokenscope', 'compress-experiment', 'run', str(p), '--home', str(home)], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        until(lambda: (tmp_path / 'begun').exists() or first.poll() is not None)
        assert first.poll() is None, first.stdout.read()
        yield first, home, p
    finally:
        (tmp_path / 'go').touch()  # an attempt outlives a runner that was killed
        first.kill()
        first.communicate()


def until(true, seconds=30):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, 'waited too long'
        time.sleep(0.02)


def test_a_second_copy_of_a_running_experiment_is_refused_and_reports_go_on(tmp_path, capsys, running):
    first, home, p = running
    before = (home / 'tokenscope' / 'compress' / 'e1.json').read_bytes()
    for flags in ([], ['--restart', '--force']):  # a new generation would run beside the old one too
        code, out, err = cli(capsys, 'run', p, '--home', home, *flags)
        assert code == 3 and 'experiment e1 is already running' in err and f'process {first.pid}' in err and 'No attempt was started' in err
        assert out == ''
    assert (tmp_path / 'begun').read_text() == 'x' and (home / 'tokenscope' / 'compress' / 'e1.json').read_bytes() == before
    code, out, _ = cli(capsys, 'list', '--home', home, '--json')
    assert code == 0 and [(e['experiment'], e['status'], e['runs_complete']) for e in json.loads(out)] == [('e1', 'incomplete', 0)]
    code, out, _ = cli(capsys, 'report', 'e1', '--home', home, '--json')
    assert code == 0 and len(json.loads(out)['missing_runs']) == 2
    write(tmp_path / 'other.json', exp_data(experiment='e2', blocks=1))  # only the same experiment is held back
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': [{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}]})
    assert cli(capsys, 'run', tmp_path / 'other.json', '--home', home)[0] == 0
    (tmp_path / 'go').touch()
    said = first.communicate(timeout=30)[0]
    assert first.returncode == 0 and '2/2 arm-blocks complete' in said


def test_an_experiment_whose_process_was_killed_can_be_started_again(tmp_path, capsys, running):
    first, home, p = running
    assert 'already running' in cli(capsys, 'run', p, '--home', home)[2]
    first.kill()  # no handler and no cleanup runs
    first.wait(30)
    (tmp_path / 'go').touch()
    code, _, err = cli(capsys, 'run', p, '--home', home)
    assert code == 0, err


def test_the_place_is_free_again_after_an_error_and_after_ctrl_c(tmp_path):
    p, home = setup(tmp_path, tasks=[{'id': 'a', 'cmd': [PY, '-c', 'pass'], 'llm': False}], blocks=1, cooldown_s=600), tmp_path / 'h'

    def stop(seconds):
        with pytest.raises(cx.ExpError, match='already running'):  # also within one process
            cx.run_experiment(home, p, False, False, False, False, sleep=lambda s: None, log=lambda x: None)
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cx.run_experiment(home, p, False, False, False, False, sleep=stop, log=lambda x: None)
    cx.run_experiment(home, p, False, False, False, False, sleep=lambda s: None, log=lambda x: None)


def test_a_place_that_cannot_be_locked_says_so_and_starts_nothing(tmp_path, capsys, monkeypatch):
    """Not "already running": some network folders have no locks."""
    def no_locks(fd):
        raise OSError(errno.ENOLCK, 'No locks available')
    monkeypatch.setattr(outcomes, '_try_lock', no_locks)
    code, _, err = cli(capsys, 'run', setup(tmp_path), '--home', tmp_path / 'h')
    assert code == 3 and 'No locks available' in err and 'already running' not in err and not (tmp_path / 'h' / 'tokenscope' / 'eval').exists()
