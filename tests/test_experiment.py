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


def rep(rows, tmp_path, exp=EXP, **kw):
    return ex.report(exp, rows, {}, {}, tmp_path, now=T + 12 * DAY, **kw)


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
    a, b = [1.0, 2.0, 3.0, 10.0], [5.0, 6.0, 7.0, 20.0]
    first = ex.bootstrap(a, b)
    assert first == ex.bootstrap(a, b) and first != ex.bootstrap(a, b, seed=1)
    diff, lo, hi = first
    assert diff == 9.5 - 4.0 and lo < diff < hi and ex.bootstrap([], b) is None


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
    assert d['p'] == dict(n=3, n_with_after=3, median_before=120_000, median_after=50_000,
                          median_cache_write_after=0, rebuild_share=round(1 / 3, 3))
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
    assert 'not set in config.yaml at start' in ex.config_warnings(exp, tmp_path)[0]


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
    (out / 'experiments.json').write_text('{broken')  # unreadable store: still a clean section, no exception
    assert 'No running experiments' in '\n'.join(mod.extra_sections(home, out, None, 7, now))
    (home / 'tokenscope' / 'ledger.sqlite3').write_bytes(b'junk')  # unreadable ledger: soft failure or empty, never raises
    mod.extra_sections(home, out, None, 7, now)
