import pytest

from tokenscope import whatif as wi
from tokenscope.cli import main
from test_v2 import make_home

T = 1_000_000.0


def mk(i, t, p, r, w, out=0, sid='s'):
    return dict(profile='p', kind='main', session_id=sid, started_at=T + t, ended_at=T + t + 1, model='m', input_tokens=p,
                cached_input_tokens=r, cache_write_tokens=w, output_tokens=out)


def pol(d, name):
    return next(p for p in d['policies'] if p['policy'] == name)


def run(rows, results=(), meta=None, **kw):
    return wi.whatif(rows, list(results), meta or {}, 14, **kw)


BASE = [mk(0, 0, 1000, 0, 1000), mk(1, 10, 11000, 1000, 10000), mk(2, 20, 11100, 11000, 100)]
RES = [dict(session='s', tool='terminal', chars=40_000, ts=T + 5)]  # 10K tokens, first seen by call 1


def test_baseline_and_clip_hand_computed():
    d = run(BASE, RES)
    assert d['baseline']['total'] == 15075  # 1250 + 12600 + 1225
    # call 1: write 10000->2000 (-10000 units), call 2: read 11000->3000 (-800); refetch 8000*0.1*1.35 = 1080
    assert pol(d, 'clip results to 2K')['total'] == round(-10000 - 800 + 1080)
    assert pol(d, 'clip results to 2K')['by_profile'] == {'p': -9720}
    assert pol(d, 'clip terminal only to 2K')['total'] == -9720
    assert run(BASE, [dict(RES[0], tool='read_file')])['policies'][7]['total'] == 0  # terminal-only ignores read_file


def test_mask_hand_computed(monkeypatch):
    monkeypatch.setattr(wi, 'MASKS', (1,))
    # result first seen at call 1; masked from call 2: 10000-50 tokens leave the read (call 2: 1225 -> 230)
    assert pol(run(BASE, RES, refetch=0), 'mask results older than 1 turns')['total'] == -995


def test_compress_cap_and_pessimistic_base(monkeypatch):
    monkeypatch.setattr(wi, 'CAPS', (5000,))
    rows = [mk(0, 0, 1000, 0, 1000), mk(1, 10, 3000, 1000, 2000), mk(2, 20, 6000, 3000, 3000), mk(3, 30, 6100, 6000, 100)]
    # call 2 resets to base 1000 + 500 summary: read 1000, write 500, +500 output (2500): 4050 -> 3225; call 3: 725 -> 275
    assert pol(run(rows, summary=500), 'compress at 5K')['total'] == -825 - 450
    # base rewritten too: call 2 = 1875 + 2500 = 4375 (+325)
    assert pol(run(rows, summary=500, rewrite_base=True), 'compress at 5K')['total'] == 325 - 450


def test_idle_rebuild_handoff_only_after_long_gap():
    rows = [mk(0, 0, 1000, 0, 1000), mk(1, 10, 60000, 1000, 59000), mk(2, 10 + 7200, 60500, 0, 60500)]
    # rebuild 75625 -> base 1000 + 4000 summary written (6250) + 4000 output (20000)
    assert pol(run(rows), 'hand off after >1h idle rebuild')['total'] == 26250 - 75625
    quick = rows[:2] + [mk(2, 20, 60500, 60000, 500)]
    assert pol(run(quick), 'hand off after >1h idle rebuild')['total'] == 0


def test_one_m_sessions_under_160k():
    rows = BASE + [mk(0, 0, 200_000, 0, 200_000, sid='big')]
    meta = {'s': dict(model='claude-x[1m]'), 'big': dict(model='claude-x[1m]')}
    d = run(rows, meta=meta)
    assert d['one_m_below_160k']['total'] == 15075  # the 200K session is excluded


def test_cli_json_and_text(tmp_path, capsys):
    home = make_home(tmp_path)
    assert main(['whatif', '--home', str(home), '--json']) == 0
    import json
    d = json.loads(capsys.readouterr().out)
    assert 'SIMULATION' in d['label'] and len(d['policies']) == 16
    assert main(['whatif', '--home', str(home), '--days', '1']) == 0
    out = capsys.readouterr().out
    assert 'SIMULATION' in out and 'assumptions:' in out and len(out.splitlines()) <= 40


def test_smaller_base_prompt_hand_computed():
    d = run(BASE)
    # base = smallest cache_read+cache_write of the first calls = 1000; reads per call 0 / 1000 / 11000
    b = d['base_prompt']['p']
    assert b['sessions'] == 1 and b['median_base'] == 1000
    # 5K: call1 min(5000,1000)=1000, call2 5000 -> 6000 * 0.1; 10K: 1000 + 10000; 15K: 1000 + 11000 (read-capped)
    assert b['delta'] == {'5000': -600, '10000': -1100, '15000': -1200}
    out = wi.render(d)
    assert '(g) smaller base prompt' in out and '(h) 1M-variant' in out
