import datetime
import hashlib
import json
import time

import pytest

from tokenscope import compress, experiment as ex
from tokenscope.cli import main
from test_v2 import call
from tokenscope.core import record

T = 1_800_000_000.0  # fixed synthetic clock
DAY = 86400


def row(profile, sid, t, p, r, w, out=0, kind='main', aux=None, model='m', end=None):
    return dict(profile=profile, kind=kind, session_id=sid, started_at=t, ended_at=end or t + 1, model=model, aux_task=aux,
                input_tokens=p, cached_input_tokens=r, cache_write_tokens=w, output_tokens=out)


def sessions(profile, n, t0, shape, tag):
    """n two-call sessions, 10 minutes apart from t0; shape = (P, R, W) of each call."""
    rows = []
    for i in range(n):
        for k in range(2):
            rows.append(row(profile, f'{tag}{i}', t0 + i * 600 + k * 10, *shape))
    return rows


EXP = dict(name='e', lever='idle_compact_after_seconds', expected=None, profiles=['p'], started_at=T + 10 * DAY,
           created_at=T, stopped_at=T + 11 * DAY, config_at_start={'p': {'idle_compact_after_seconds': 3600}})


def build(before_shape, after_shape, n_before=30, n_after=30, control=((1000, 0, 1000), (1000, 0, 1000))):
    s = EXP['started_at']
    rows = sessions('p', n_before, s - DAY + 60, before_shape, 'b') + sessions('p', n_after, s + 60, after_shape, 'a')
    rows += sessions('c', 30, s - DAY + 60, control[0], 'cb') + sessions('c', 30, s + 60, control[1], 'ca')
    return rows


def in_projects(rows, of=lambda sid: '/w/alpha'):
    """What state.db says of the sessions of `rows`: the folder `of` gives each, None when it recorded none."""
    return {r['session_id']: dict(model=None, cwd=of(r['session_id']), root=None, parent=None, started=None) for r in rows if r['session_id']}


def rep(rows, tmp_path, exp=EXP, of=lambda sid: '/w/alpha', **kw):
    return ex.report(exp, rows, in_projects(rows, of), {}, tmp_path, now=T + 12 * DAY, **kw)


def test_normalisation_hand_computed(tmp_path):
    rows = build((1000, 0, 1000), (1000, 800, 0))
    r = rep(rows, tmp_path)
    # before call: 1000 write * 1.25 = 1250; after call: 200 uncached + 800 * 0.1 = 280
    assert r['before']['wu_per_call'] == 1250 and r['after']['wu_per_call'] == 280
    assert r['before']['cache_write_share'] == 1 and r['after']['cache_read_share'] == round(80 / 280, 4)
    assert r['after']['calls'] == 60 and r['after']['sessions'] == 30 and r['after']['calls_per_session'] == 2
    assert r['after']['prompt_mean'] == r['after']['prompt_median'] == 1000
    v = r['vs_same_length']
    assert v['verdict'] == 'improved' and v['diff'] == -970 and v['rel'] == round(-970 / 1250, 4)
    assert v['interval_rel'] == (round(-970 / 1250, 4),) * 2  # constant sessions: every resample agrees
    assert r['neutral_control']['verdict'] == 'no detectable change' and r['neutral_control']['rel'] == 0
    assert 'association, not proof' in r['note'] and r['confounders']


def test_volume_does_not_change_per_call_metrics(tmp_path):
    r = rep(build((1000, 0, 1000), (1000, 0, 1000), n_after=60), tmp_path)
    assert r['after']['calls'] == 2 * r['before']['calls'] and r['after']['weighted'] == 2 * r['before']['weighted']
    assert r['after']['wu_per_call'] == r['before']['wu_per_call'] and r['vs_same_length']['verdict'] == 'no detectable change'


def test_worse_and_below_threshold(tmp_path):
    assert rep(build((1000, 800, 0), (1000, 0, 1000)), tmp_path)['verdict'] == 'worse'
    # 1250 -> 1200 per call: -4%, interval excludes 0 but below the 10% pre-declared threshold
    v = rep(build((1000, 0, 1000), (1000, 0, 960)), tmp_path)['vs_same_length']
    assert v['verdict'] == 'no detectable change' and 'threshold' in v['note']


def test_too_little_data(tmp_path):
    r = rep(build((1000, 0, 1000), (1000, 800, 0), n_before=5, n_after=5), tmp_path)
    assert r['verdict'] == 'too little data' and r['vs_same_length']['diff'] is None
    assert rep([], tmp_path, control='c')['verdict'] == 'too little data'


def test_bootstrap_deterministic_and_resamples_sessions():
    a, b = [(1.0, 1), (4.0, 2), (3.0, 1), (20.0, 2)], [(5.0, 1), (12.0, 2), (7.0, 1), (40.0, 2)]  # (wu, calls) per session
    first = ex.bootstrap(a, b)
    assert first == ex.bootstrap(a, b) and first != ex.bootstrap(a, b, seed=1)
    diff, lo, hi = first
    assert diff == 64 / 6 - 28 / 6 and lo < diff < hi and ex.bootstrap([], b) is None  # ratio of sums, not mean of ratios


def test_neutral_control_shows_drift(tmp_path):
    r = rep(build((1000, 0, 1000), (1000, 0, 1000), control=((1000, 0, 1000), (1000, 0, 800))), tmp_path)
    assert r['neutral_control']['profile'] == 'c' and r['neutral_control']['rel'] == round(-50 / 1250, 4)


def test_compression_idle_gap_and_over_cap_metrics():
    rows = [row('p', 's', T, 150_000, 150_000, 0), row('p', 's', T + 5, 170_000, 150_000, 20_000),
            row('p', 's', T + 10, 3000, 0, 0, kind='auxiliary', aux='compression'),
            row('p', 's', T + 20, 40_000, 0, 40_000), row('p', 's', T + 30, 41_000, 40_000, 1000),
            row('p', 's', T + 7200, 60_000, 0, 60_000)]
    ev = compress.events(rows)
    assert len(ev) == 1 and (ev[0]['before'], ev[0]['after'], ev[0]['cw_after'], ev[0]['rebuild']) == (170_000, 40_000, 41_000, True)
    m = ex.window_metrics(rows, {}, {}, T - 1, T + 9000)
    assert m['compression_events'] == 1 and m['compression_cache_write_after_median'] == 41_000 and m['compression_rebuild_share'] == 1
    assert m['idle_rebuilds'] == 1 and m['idle_rebuild_tokens'] == 60_000 and m['sessions_over_cap'] == 1


def test_compress_audit_table():
    def pair(p, sid, before, after_r):
        return [row(p, sid, T, before, before, 0), row(p, sid, T + 1, 1, 0, 0, kind='auxiliary', aux='compression'),
                row(p, sid, T + 2, 50_000, after_r, 50_000 - after_r)]
    rows = pair('p', 'a', 100_000, 0) + pair('p', 'b', 120_000, 50_000) + pair('p', 'c', 140_000, 50_000)
    rows.append(row('q', 'z', T, 10, 0, 10, kind='auxiliary', aux='compression'))  # no main call around it
    d = compress.audit(rows)['profiles']
    assert d['p'] == dict(n=3, n_with_after=3, n_unobserved=0, median_before=120_000, median_after=50_000,
                          median_cache_write_after=0, rebuild_share=round(1 / 3, 3), rebuild_share_bounds=[0.333, 0.333])
    assert d['q']['n'] == 1 and d['q']['n_with_after'] == 0 and d['q']['rebuild_share'] is None
    assert 'p ' in compress.render(compress.audit(rows)) and 'a' not in d  # profiles only, no session ids


CONFIG = 'compression:\n  threshold_tokens: 160000\n  target_ratio: 0.20  # tail\n  idle_compact_after_seconds: 0\n  # protect_last_n: 99\n'


def tree_hash(root):
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob('*')) if p.is_file() and not p.name.endswith(('-shm', '-wal'))}  # SQLite sidecars appear on any read


def test_config_snapshot_values_only(tmp_path):
    (tmp_path / 'config.yaml').write_text(CONFIG)
    snap = ex.config_snapshot(tmp_path)
    assert snap == dict(threshold_tokens=160000, proactive_prune_tokens=None, idle_compact_after_seconds=0, target_ratio=0.2,
                        protect_last_n=None)
    assert ex.config_snapshot(tmp_path / 'missing') == dict.fromkeys(ex.LEVER_KEYS)


def test_lifecycle_cli_never_writes_hermes_data(tmp_path, capsys):
    home, store = tmp_path / 'hermes', tmp_path / 'out' / 'experiments.json'
    (home / 'profiles' / 'coder').mkdir(parents=True)
    (home / 'config.yaml').write_text(CONFIG)
    now = time.time()
    call(home / 'tokenscope' / 'ledger.sqlite3', 1, 'secret-session-a', now - 100, now - 99, 1000, write=1000)
    call(home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3', 2, 'secret-session-b', now - 90, now - 89, 500, write=500)
    before = tree_hash(home)
    cli = lambda *a: main(['experiment', '--store', str(store), '--home', str(home), *a])
    assert cli('start', 'e1', '--lever', 'idle_compact_after_seconds=3600', '--from', datetime.datetime.fromtimestamp(now - 200).isoformat(), '--note', 'x') == 0
    assert 'recorded e1' in capsys.readouterr().out
    saved = json.loads(store.read_text())['experiments'][0]
    assert saved['profiles'] == ['default'] and saved['config_at_start']['default']['idle_compact_after_seconds'] == 0
    with pytest.raises(SystemExit):
        cli('start', 'e1', '--lever', 'x', '--from', 'now')  # duplicate name
    capsys.readouterr()
    assert cli('list') == 0 and 'running' in capsys.readouterr().out
    assert cli('report', 'e1') == 0
    text = capsys.readouterr().out
    assert 'too little data' in text and 'association, not proof' in text and len(text.splitlines()) <= 40
    assert 'idle_compact_after_seconds=0 at start, expected 3600' in text
    assert cli('report', 'e1', '--json') == 0
    out = capsys.readouterr().out
    assert 'secret-session' not in out and json.loads(out)['neutral_control']['profile'] == 'coder'
    assert cli('stop', 'e1') == 0 and json.loads(store.read_text())['experiments'][0]['stopped_at']
    assert not list(store.parent.glob('*.tmp'))
    assert tree_hash(home) == before  # config.yaml, ledgers, everything under Hermes home untouched
    with pytest.raises(SystemExit):
        cli('report', 'nope')


def test_config_warnings_changed_midway(tmp_path):
    (tmp_path / 'config.yaml').write_text(CONFIG.replace('idle_compact_after_seconds: 0', 'idle_compact_after_seconds: 900'))
    exp = dict(EXP, profiles=['default'], config_at_start={'default': {'idle_compact_after_seconds': 3600}})
    assert ex.config_warnings(exp, tmp_path) == ['default: idle_compact_after_seconds changed since start (3600 -> 900)']
    exp['config_at_start'] = {'default': {'idle_compact_after_seconds': None}}
    assert 'not set (default) in config.yaml at start' in ex.config_warnings(exp, tmp_path)[0]


def test_compress_audit_cli_and_sid8_only(tmp_path, capsys):
    home = tmp_path / 'hermes'
    now = time.time()
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 'raw-session-id', now - 30, now - 29, 100_000, read=100_000)
    assert record(db, 'post_auxiliary_call', {'api_request_id': 'r2', 'session_id': 'raw-session-id', 'started_at': now - 20,
                                              'ended_at': now - 19, 'aux_task': 'compression', 'provider': 'p',
                                              'usage': {'input_tokens': 500, 'output_tokens': 5, 'prompt_tokens': 500}})
    call(db, 3, 'raw-session-id', now - 10, now - 9, 40_000, write=40_000)
    assert main(['compress-audit', '--home', str(home), '--days', '1']) == 0
    out = capsys.readouterr().out
    assert 'default' in out and 'raw-session-id' not in out and '100,000' in out and '100%' in out


def test_digest_sections_and_fail_soft(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('digest_script', Path(__file__).resolve().parents[1] / 'scripts' / 'tokenscope_digest.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home, out, now = tmp_path / 'hermes', tmp_path / 'out', time.time()
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 'sid', now - 30, now - 29, 100_000, read=100_000)
    assert record(db, 'post_auxiliary_call', {'api_request_id': 'r2', 'session_id': 'sid', 'started_at': now - 20, 'ended_at': now - 19,
                                              'aux_task': 'compression', 'provider': 'p',
                                              'usage': {'input_tokens': 5, 'output_tokens': 5, 'prompt_tokens': 5}})
    call(db, 3, 'sid', now - 10, now - 9, 40_000, write=40_000)
    text = '\n'.join(mod.extra_sections(home, out, None, 7, now))
    assert 'No running experiments' in text and 'count 1;' in text and 'before 100,000 / after 40,000' in text
    assert 'cache_write over the next two calls 40,000' in text and 'rebuild 100%' in text
    ex.start(out / 'experiments.json', 'e1', 'idle_compact_after_seconds', 'now', None, None, home, now - 3600)
    assert '- e1 (idle_compact_after_seconds)' in '\n'.join(mod.extra_sections(home, out, None, 7, now)) and 'sid' not in text
    (out / 'experiments.json').write_text('{broken')  # corrupt store: reported, never overwritten, no exception
    assert 'unavailable (ValueError' in '\n'.join(mod.extra_sections(home, out, None, 7, now))
    (home / 'tokenscope' / 'ledger.sqlite3').write_bytes(b'junk')  # unreadable ledger: soft failure or empty, never raises
    mod.extra_sections(home, out, None, 7, now)


def test_improved_downgraded_by_control_and_model_mix(tmp_path):
    assert rep(build((1000, 0, 1000), (1000, 800, 0)), tmp_path)['verdict'] == 'improved per call (quality not checked)'
    moved = rep(build((1000, 0, 1000), (1000, 800, 0), control=((1000, 0, 1000), (1000, 800, 0))), tmp_path)
    assert moved['verdict'] == 'inconclusive (control moved similarly)'
    assert moved['vs_14d_baseline']['verdict'].startswith('inconclusive')
    rows = build((1000, 0, 1000), (1000, 800, 0))
    for r in rows:  # after window: a different model for the experiment profile only
        if r['profile'] == 'p' and r['started_at'] >= EXP['started_at']:
            r['model'] = 'other'
    shifted = rep(rows, tmp_path)
    assert shifted['verdict'] == 'inconclusive (model mix shifted)' and shifted['model_mix_flag']


def test_a_model_that_drops_to_seventh_place_keeps_its_share(tmp_path):
    """#221: each period kept six models, so one that went from 16% to 10% of the calls read as a shift of 16 points."""
    shares = dict(b=(14, 14, 14, 14, 14, 14, 16), a=(15, 15, 15, 15, 15, 15, 10))
    rows = build((1000, 0, 1000), (1000, 800, 0), n_before=50, n_after=50)
    left = {side: iter([f'm{i}' for i, n in enumerate(shares[side]) for _ in range(n)]) for side in shares}
    for r in rows:
        if r['profile'] == 'p':
            r['model'] = next(left[r['session_id'][0]])
    r = rep(rows, tmp_path)
    assert r['model_mix_shift_points'] == 6 and r['model_mix_flag'] is False and len(r['after']['model_mix']) == 7


COST = dict(improved=((1000, 0, 1000), (1000, 800, 0)), worse=((1000, 800, 0), (1000, 0, 1000)), same=((1000, 0, 1000), (1000, 0, 1000)))


@pytest.mark.parametrize('cost', COST)
def test_other_projects_after_the_change_leave_no_answer(tmp_path, cost):
    """#212: other work can make calls cheaper or dearer, or hide a change. The same calls in one project keep their answer."""
    rows = build(*COST[cost])
    alike, other = rep(rows, tmp_path), rep(rows, tmp_path, of=lambda sid: '/w/beta' if sid[0] == 'a' else '/w/alpha')
    assert alike['verdict'].startswith(dict(same='no detectable change').get(cost, cost)) and alike['project_mix_flag'] is False
    assert alike['project_mix_shift_points'] == 0 and 'project mix shifted 0 points' in alike['confounders']
    for v in (other, other['vs_same_length'], other['vs_14d_baseline']):
        assert v['verdict'] == ex.SHIFTED
    assert (other['project_mix_flag'], other['project_mix_shift_points']) == (True, 100)
    assert 'project mix shifted 100 points (>15: flagged)' in other['confounders'] and 'other work' in other['vs_same_length']['note']
    assert any('different projects' in x for x in other['next']) and not any('revert' in x or 'run longer' in x for x in other['next'])
    assert '/w/' not in json.dumps(other) and 'beta' not in json.dumps(other)
    assert other['neutral_control']['verdict'] == 'no detectable change'  # its projects are the same


def on_models(rows, moved=30, profile='p', side='a'):
    """`rows`, with the first `moved` sessions of one side on another model."""
    for r in rows:
        if r['profile'] == profile and r['session_id'].lstrip('c')[0] == side and int(r['session_id'].lstrip('cab')) < moved:
            r['model'] = 'other'
    return rows


@pytest.mark.parametrize('cost', COST)
def test_other_models_after_the_change_leave_no_answer(tmp_path, cost):
    """#220: as for other projects. A model that nobody meant to change can make calls dearer or cheaper, or hide a change."""
    r = rep(on_models(build(*COST[cost])), tmp_path)
    assert r['verdict'] == r['vs_same_length']['verdict'] == r['vs_14d_baseline']['verdict'] == ex.OTHER_MODELS and r['model_mix_flag']
    assert any('different models' in x for x in r['next']) and not any('revert' in x or 'run longer' in x for x in r['next'])
    alone = rep([x for x in on_models(build(*COST[cost])) if x['profile'] == 'p' and x['session_id'][0] == 'a'], tmp_path)
    assert alone['verdict'] == 'too little data'  # a period without calls used no other model


@pytest.mark.parametrize('moved, want', [(4, 'worse'), (5, ex.OTHER_MODELS)])  # of 30 sessions: 13.3 and 16.7 points
def test_worse_has_the_model_threshold_of_improved(tmp_path, moved, want):
    for side in 'ab':
        assert rep(on_models(build(*COST['worse']), moved, side=side), tmp_path)['verdict'] == want


def test_a_control_on_other_models_shows_no_direction(tmp_path):
    rows = on_models(build(*COST['worse'], control=COST['worse']), profile='c')
    r = rep(rows, tmp_path)
    assert r['neutral_control']['verdict'] == ex.OTHER_MODELS and r['verdict'] == 'worse'


@pytest.mark.parametrize('lever, tests', [
    ('model-choice', True), ('default', True), ('smart_model_routing', True), ('route_to', True),
    ('idle_compact_after_seconds', False), ('stable-prompt-prefix', False), ('remodelled-prompt', False)])
def test_a_model_under_test_keeps_what_speaks_against_it(tmp_path, lever, tests):
    """The shift is then the change itself. A saving is still not claimed: that needs both models on the same tasks."""
    assert ex._tests_model(lever) is tests
    of = {cost: rep(on_models(build(*COST[cost])), tmp_path, dict(EXP, lever=lever)) for cost in COST}
    assert of['worse']['verdict'] == ('worse' if tests else ex.OTHER_MODELS)
    assert of['same']['verdict'] == ('no detectable change' if tests else ex.OTHER_MODELS)
    assert of['improved']['verdict'] == ex.OTHER_MODELS and any('tokenscope eval' in x for x in of['improved']['next']) is tests


def test_the_model_lever_that_a_finding_suggests_is_known_as_one(tmp_path):
    from tokenscope import findings
    ex.start(tmp_path / 'x.json', 'e', 'model.default', 'now', None, None, tmp_path)
    assert ex._tests_model(ex.find(tmp_path / 'x.json', 'e')['lever'])
    assert [k for k, v in findings.LEVER.items() if ex._tests_model(v)] == ['R05'] and not any(map(ex._tests_model, ex.LEVER_KEYS))


@pytest.mark.parametrize('moved, flagged', [(4, False), (5, True)])  # of 30 sessions: 13.3 and 16.7 points
def test_a_project_mix_has_the_threshold_of_the_model_mix(tmp_path, moved, flagged):
    for side in 'ab':
        r = rep(build(*COST['improved']), tmp_path, of=lambda sid, side=side: '/w/beta' if sid[0] == side and int(sid[1:]) < moved else '/w/alpha')
        assert r['project_mix_flag'] is flagged and (r['verdict'] == ex.SHIFTED) is flagged


@pytest.mark.parametrize('unknown', ['a', 'b', 'ab'])
def test_projects_that_are_not_recorded_limit_improved_and_nothing_else(tmp_path, unknown):
    of = lambda sid: None if sid[0] in unknown else '/w/alpha'
    r = rep(build(*COST['improved']), tmp_path, of=of)
    assert r['vs_same_length']['verdict'] == 'improved (projects not known)'
    assert r['verdict'] == 'improved per call (projects not known; quality not checked)'
    assert r['project_mix_flag'] is None and r['project_mix_shift_points'] is None and 'not recorded' in r['vs_same_length']['note']
    assert rep(build(*COST['worse']), tmp_path, of=of)['verdict'] == 'worse'
    assert rep(build(*COST['same']), tmp_path, of=of)['verdict'] == 'no detectable change'


def test_a_shift_that_the_unrecorded_projects_cannot_undo_is_a_shift(tmp_path):
    """A fifth of each side is not recorded, and the rest moved from alpha to beta."""
    r = rep(build(*COST['improved']), tmp_path, of=lambda sid: None if int(sid.strip('abc')) < 6 else f'/w/{sid[0]}')
    assert r['verdict'] == ex.SHIFTED and r['project_mix_flag']


def test_without_calls_on_one_side_no_project_shift_is_claimed(tmp_path):
    r = rep(build(*COST['improved'], n_before=0), tmp_path)
    assert r['verdict'] == 'too little data' and r['project_mix_flag'] is None and not any('project mix shifted' in x for x in r['confounders'])


def test_compare_threshold_boundary_and_rebuild_guard():
    def m(per, rebuild=None):  # rebuild: the share of 10 compressions
        seen = (0, 0, 0, 0) if rebuild is None else (round(10 * rebuild), round(10 - 10 * rebuild), 0, 10)
        return dict(_per_session=per, active_days=5, _rebuild=seen, model_mix={'m': 100.0}, _sessions=len(per), _units=[(w, w, w, w, n, n) for w, n in per],
                    answered_calls=len(per), unbounded_failed_calls=0, outcome_unknown_calls=0, calls_without_session=0, transcript_calls=0,
                    calls_not_in_ledger=0, _rows=len(per), _profiles={'p'})
    base = [(1000.0, 1)] * 30
    assert ex.compare(m(base), m([(900.0, 1)] * 30))['verdict'] == 'improved'  # exactly -10%
    v = ex.compare(m(base), m([(910.0, 1)] * 30))
    assert v['verdict'] == 'no detectable change' and 'threshold' in v['note']  # -9%
    assert ex.compare(m(base, 0.1), m([(500.0, 1)] * 30, 0.5))['note'] == 'compression-after-rebuild share rose'
    assert ex.compare(m(base), m([(1200.0, 1)] * 30))['verdict'] == 'worse'
    assert ex.compare(m(base[:9]), m(base))['verdict'] == 'too little data'


def test_corrupt_store_never_overwritten_and_backup(tmp_path):
    store = tmp_path / 'experiments.json'
    store.write_text('{broken')
    with pytest.raises(ValueError):
        ex.load(store)
    with pytest.raises(ValueError):
        ex.start(store, 'e', 'threshold_tokens', 'now', None, None, tmp_path)
    with pytest.raises(ValueError):
        ex.stop(store, 'e')
    assert store.read_text() == '{broken'
    store.write_text('[1]')
    with pytest.raises(ValueError):
        ex.load(store)
    with pytest.raises(SystemExit):
        main(['experiment', '--store', str(store), '--home', str(tmp_path), 'start', 'x', '--lever', 'threshold_tokens', '--from', 'now'])
    assert store.read_text() == '[1]' and ex.load(tmp_path / 'none.json') == []
    good = tmp_path / 'good.json'
    ex.save(good, [])
    ex.save(good, [dict(EXP)])
    assert json.loads((tmp_path / 'good.json.bak').read_text()) == {'experiments': []}


@pytest.mark.parametrize('text, want', [
    ('compression:\n  threshold_tokens: "160000"\n', 160000),
    ('compression:\n  threshold_tokens: 160_000\n', 160000),
    ("compression:\n  threshold_tokens: '1_6'\n", 16),
    ('other:\n  threshold_tokens: 5\ncompression:\n  threshold_tokens: 7\n', 7),  # wrong section skipped, right one used
    ('other:\n  threshold_tokens: 5\n', None),  # only under a non-compression section
    ('compression:\n  # threshold_tokens: 5\n', None),
    ('compression:\n  threshold_tokens: abc\n', None),
    ('compression:\n  nested:\n    threshold_tokens: 9\n', 9),
    ('compression:\n  x: 1\nthreshold_tokens: 8\n', None),  # dedented out of compression
])
def test_config_snapshot_edge_cases(tmp_path, text, want):
    (tmp_path / 'config.yaml').write_text(text)
    assert ex.config_snapshot(tmp_path)['threshold_tokens'] == want


def test_config_unreadable_vs_not_set_and_profile_paths(tmp_path):
    assert ex.config_snapshot(tmp_path)['threshold_tokens'] is None  # no file: not set (default)
    (tmp_path / 'config.yaml').write_bytes(b'\xff\xfe\x00bad')
    assert ex.config_snapshot(tmp_path)['threshold_tokens'] == ex.UNREADABLE
    home = tmp_path / 'h'
    (home / 'profiles' / 'coder').mkdir(parents=True)
    (home / 'config.yaml').write_text('compression:\n  target_ratio: 0.2\n')
    (home / 'profiles' / 'coder' / 'config.yaml').write_text('compression:\n  target_ratio: 0.5\n')
    from tokenscope import sources
    dirs = dict(sources.profile_dirs(home))
    assert ex.config_snapshot(dirs['default'])['target_ratio'] == 0.2 and ex.config_snapshot(dirs['coder'])['target_ratio'] == 0.5
    e = dict(EXP, profiles=['default'], lever='target_ratio', config_at_start={'default': dict.fromkeys(ex.LEVER_KEYS)})
    assert 'not set (default)' in ex.config_warnings(e, home)[0]
    e['config_at_start'] = {'default': dict.fromkeys(ex.LEVER_KEYS, ex.UNREADABLE)}
    assert 'unreadable' in ex.config_warnings(e, home)[0]


def test_digest_loads_the_whole_ledger_once_for_an_experiment(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    from tokenscope import sources
    now = 1_900_000_000.0
    e = dict(EXP, started_at=now - 20 * DAY, stopped_at=None)
    spec = importlib.util.spec_from_file_location('digest_script2', Path(__file__).resolve().parents[1] / 'scripts' / 'tokenscope_digest.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ex.save(tmp_path / 'experiments.json', [e])
    calls = []
    real = sources.load_requests
    monkeypatch.setattr(sources, 'load_requests', lambda *a, **k: calls.append((a, k)) or real(*a, **k))
    text = '\n'.join(mod.extra_sections(tmp_path / 'home', tmp_path, None, 7, now))
    assert len(calls) == 1 and calls[0][0][2] is None and calls[0][1] == {'attempts': True}  # failed calls too, as in the CLI
    assert 'association, not proof' in text and 'no control with data' in text and '- e (idle_compact_after_seconds)' in text


def test_render_wording():
    rows = build((1000, 0, 1000), (1000, 800, 0))
    text = ex.render(ex.report(EXP, rows, {}, {}, '.', now=T + 12 * DAY))
    assert 'control profile change: c' in text and 'normal drift' not in text and 'association, not proof' in text


def test_digest_ledger_load_failure_is_soft(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    from tokenscope import sources
    spec = importlib.util.spec_from_file_location('digest_script2', Path(__file__).resolve().parents[1] / 'scripts' / 'tokenscope_digest.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def boom(*a):
        raise RuntimeError('C:/secret/path')
    monkeypatch.setattr(sources, 'load_requests', boom)
    text = '\n'.join(mod.extra_sections(tmp_path, tmp_path / 'out', None, 7, time.time()))
    assert '## Experiments' in text and '## Compression events' in text and text.count('unavailable') == 2 and 'secret' not in text


def test_config_snapshot_hyphenated_sibling_closes_compression(tmp_path):
    (tmp_path / 'config.yaml').write_text('compression:\n  enabled: true\nmodel-2:\n  threshold_tokens: 5\n')
    assert ex.config_snapshot(tmp_path)['threshold_tokens'] is None


def test_improved_with_insufficient_control_is_flagged(tmp_path):
    rows = [r for r in build((1000, 0, 1000), (1000, 800, 0)) if r['profile'] != 'c']
    s = EXP['started_at']
    rows += sessions('c', 2, s - DAY + 60, (1000, 0, 1000), 'cb') + sessions('c', 2, s + 60, (1000, 0, 1000), 'ca')  # thin control
    r = rep(rows, tmp_path)
    assert r['verdict'] == 'improved per call (control not checked; quality not checked)'
    assert r['vs_same_length']['verdict'] == 'improved (control not checked)' and 'control insufficient; not checked' in r['vs_same_length']['note']


def test_config_snapshot_ignores_comment_lines_with_colon(tmp_path):
    from tokenscope import experiment
    (tmp_path / 'config.yaml').write_text('compression:\n# note: x\n  threshold_tokens: 5\n', encoding='utf-8')
    assert experiment.config_snapshot(tmp_path)['threshold_tokens'] == 5
