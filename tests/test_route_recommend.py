import json
import subprocess
import sys
import time

import pytest

from tokenscope.cli import main
from tokenscope import outcomes, routing
from test_v2 import call

MULT = '{"big": 2, "small": 0.5}'
BASE = ['--multipliers', MULT]


def build(tmp_path, n_small_pass=40, n_small=40, days_ago=3600):
    """Ledger of big-model main traffic plus small-model tasks with recorded outcomes."""
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    t, n = time.time() - days_ago, 0
    for j in range(12):
        call(db, n, f'b{j}', t, t + 1, 1000, out=100, model='big')
        n += 1
        t += 10
    for j in range(n_small):
        call(db, n, f'sm{j}', t, t + 1, 500, out=50, model='small')
        n += 1
        t += 10
    store = home / 'tokenscope'
    store.mkdir(parents=True, exist_ok=True)
    with open(store / 'outcomes.jsonl', 'w', encoding='utf-8') as f:
        for j in range(n_small):
            f.write(json.dumps(dict(id=f'sm{j}', passed=j < n_small_pass, session_id=f'sm{j}', kind='test')) + '\n')
    return home


def rows_synth(n_main=20, n_aux=20):
    out = []
    for i in range(n_main):
        out.append(dict(profile='p', event_id=f'm{i}', kind='main', session_id=f's{i % 4}', started_at=1e6 + i, model='big',
                        input_tokens=1000, cached_input_tokens=0, cache_write_tokens=0, output_tokens=100, aux_task=None))
    for i in range(n_aux):
        out.append(dict(profile='p', event_id=f'a{i}', kind='auxiliary', session_id=f's{i % 4}', started_at=1e6 + 100 + i, model='big',
                        input_tokens=3000, cached_input_tokens=0, cache_write_tokens=0, output_tokens=10, aux_task='title'))
    return out


class A:  # minimal args namespace
    def __init__(self, **kw):
        self.__dict__.update(dict(quality_target=0.7, to=None, days=14, holdout_days=None, max_candidates=200, top=10,
                                  token_ratio='0.75,1.25', no_switch_penalty=False, profile=None), **kw)


def tasks_for(model_rows, passed, total):
    return [outcomes._task(f't{i}', i < passed, f't{i}') for i in range(total)]


def run_rec(rows, tasks, args=None, mult=None, now=1e6 + 1000):
    from tokenscope import route_recommend as rr
    mult = mult or {'big': 2.0, 'small': 0.5}
    srows = [dict(profile='p', event_id=f'o{i}', kind='main', session_id=f't{i}', started_at=1e6 + i, model='small', input_tokens=500,
                  cached_input_tokens=0, cache_write_tokens=0, output_tokens=50, aux_task=None) for i in range(len(tasks))]
    return rr.recommend(rows, {}, mult, tasks, rows + srows, args or A(days=1), now)


def test_no_admissible_target_gives_no_recommendation_with_reason():
    d = run_rec(rows_synth(), tasks_for(None, 1, 3))
    assert not d['recommended'] and d['policy'] is None and d['admissible_targets'] == []
    assert any('small: 3 recorded tasks, lower bound' in r for r in d['reasons'])
    assert d['inadmissible_targets'][0]['tasks'] == 3


def test_admissible_target_recommends_aux_to_target():
    d = run_rec(rows_synth(n_main=0), tasks_for(None, 40, 40))
    assert d['recommended'] and d['sample'] == 'IN-SAMPLE'
    (rule,) = d['policy']['rules']
    assert rule['when'] == dict(kind='auxiliary') and rule['route_to'] == 'small'
    assert d['in_sample']['change_pct'][2] < 0
    routing.parse_policy(d['policy'])  # accepted by the simulator's own schema


def test_greedy_adds_second_rule_only_when_it_helps():
    rows = rows_synth()
    for r in rows:
        r['profile'] = 'p' if r['kind'] == 'auxiliary' else 'q'  # no single rule covers both kinds of traffic
    d = run_rec(rows, tasks_for(None, 40, 40))
    assert len(d['policy']['rules']) == 2 and d['recommended']
    one = d['candidates'][0]['simulated_units'][1]
    assert d['in_sample']['simulated_units'][1] < one
    only_aux = run_rec(rows_synth(n_main=0), tasks_for(None, 40, 40))
    assert len(only_aux['policy']['rules']) == 1


def test_robustness_failure_is_not_recommended():
    d = run_rec(rows_synth(n_main=0), tasks_for(None, 40, 40), A(days=1, token_ratio='0.75,1.6'), mult={'big': 1.0, 'small': 0.7})
    assert d['in_sample']['change_pct'][1] < 0 < d['in_sample']['change_pct'][2]  # point saves, high end does not
    assert d['policy'] is not None and not d['recommended'] and any('no robust saving' in r for r in d['reasons'])
    from tokenscope import route_recommend as rr
    assert 'NOT RECOMMENDED' in rr.render(d)


def test_holdout_labels_and_empty_side_refusal():
    from tokenscope.counterfactual import InputError
    rows = rows_synth()
    for i, r in enumerate(rows):
        r['started_at'] = 1e6 + (i % 20) * 40  # spread across the window
    d = run_rec(rows, tasks_for(None, 40, 40), A(days=1, holdout_days=0.4 / 86400 * 400), now=1e6 + 800)
    assert d['sample'].startswith('OUT-OF-SAMPLE') and d['out_of_sample'] and d['in_sample']
    with pytest.raises(InputError):
        run_rec(rows_synth(), tasks_for(None, 40, 40), A(days=1, holdout_days=1), now=1e6 + 1000)  # holdout >= window
    with pytest.raises(InputError):  # holdout window with no calls
        run_rec(rows_synth(), tasks_for(None, 40, 40), A(days=1, holdout_days=1 / 86400 * 10), now=1e6 + 900)


def test_hindsight_keys_never_appear_in_candidates():
    from tokenscope import route_recommend as rr
    cs = rr.candidates(rows_synth(), ['small'], 200)
    keys = {k for c in cs for k in c['when']}
    assert keys <= {'kind', 'aux_task', 'profile', 'input_tokens_lt', 'call_index_lt'}
    assert not any(routing.HINDSIGHT.search(k) for k in keys)
    assert len(rr.candidates(rows_synth(), ['small'], 3)) == 3
    assert cs == rr.candidates(rows_synth(), ['small'], 200)


def test_deterministic():
    a = json.dumps(run_rec(rows_synth(), tasks_for(None, 40, 40)), sort_keys=True)
    assert a == json.dumps(run_rec(rows_synth(), tasks_for(None, 40, 40)), sort_keys=True)


def test_cli_required_target_json_write_and_simulate(tmp_path, capsys):
    home = build(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(['route', 'recommend', '--home', str(home), *BASE])
    assert e.value.code == 2
    capsys.readouterr()
    out = tmp_path / 'policy.json'
    args = ['route', 'recommend', '--home', str(home), '--quality-target', '0.7', *BASE, '--write', str(out), '--json']
    assert main(args) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['schema'] == 'tokenscope.route.recommend.v1'
    assert {'label', 'policy', 'recommended', 'candidates', 'inadmissible_targets', 'caveats', 'sample'} <= set(d)
    assert d['recommended'] and out.is_file()
    assert main(['route', 'simulate', str(out), '--home', str(home), *BASE]) == 0
    capsys.readouterr()
    assert main(args) == 3 and 'exists' in capsys.readouterr().err
    assert main([*args, '--force']) == 0


def test_write_refuses_overwrite_and_force_passes_simulate(tmp_path, capsys, monkeypatch):
    from tokenscope import route_recommend as rr
    home = build(tmp_path)
    monkeypatch.setattr(rr, 'recommend', lambda *a: dict(
        policy=dict(name='recommended', rules=[dict(id='r', when=dict(kind='main'), route_to='small')], default=None), recommended=True,
        label='', quality_target=0.7, sample='IN-SAMPLE', holdout_days=None, in_sample={}, out_of_sample=None, reasons=[], candidates=[],
        admissible_targets=[], inadmissible_targets=[], caveats=[]))
    out = tmp_path / 'p.json'
    out.write_text('old', encoding='utf-8')
    args = ['route', 'recommend', '--home', str(home), '--quality-target', '0.7', *BASE, '--write', str(out), '--json']
    assert main(args) == 3 and out.read_text(encoding='utf-8') == 'old' and 'exists' in capsys.readouterr().err
    assert main([*args, '--force']) == 0
    capsys.readouterr()
    assert main(['route', 'simulate', str(out), '--home', str(home), *BASE]) == 0
    assert not list(tmp_path.glob('.route-policy-*'))


def test_target_without_multiplier_exits_3(tmp_path, capsys):
    home = build(tmp_path)
    assert main(['route', 'recommend', '--home', str(home), '--quality-target', '0.7', '--to', 'nope', *BASE]) == 3
    assert 'no multiplier' in capsys.readouterr().err


def test_help_renders():
    run = subprocess.run([sys.executable, '-m', 'tokenscope', 'route', 'recommend', '--help'], capture_output=True, text=True, timeout=10)
    assert run.returncode == 0 and run.stderr == '' and '--quality-target' in run.stdout
