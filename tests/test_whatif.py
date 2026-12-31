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


def test_session_reset_math_and_unsorted_input():
    calls = [dict(mk(0, 0, 1000, 0, 1000)), mk(1, 10, 10000, 9000, 500), mk(2, 20, 10500, 10000, 0)]
    sim = wi._session(calls, [], cap=5000, summary=500)
    # call 1 exceeds the cap: reset to base 1000 + summary 500 = 1500; uncached 500, system prefix (1000) stays cached, 500 extra output
    c1, extra = sim[1]
    assert (c1['input_tokens'], c1['cached_input_tokens'], c1['cache_write_tokens'], extra) == (1500, 1000, 0, 500)
    c2, extra2 = sim[2]  # offset 8500 carries on: 10500 - 8500 = 2000, uncached 500, rest read
    assert (c2['input_tokens'], c2['cached_input_tokens'], extra2) == (2000, 1500, 0)
    d = run(list(reversed(BASE)), RES)  # rows out of time order give the same result, None timestamps do not crash
    assert d == run(BASE, RES)
    run([dict(BASE[0], started_at=None)] + BASE[1:], [dict(RES[0], chars=None, ts=None)])


def test_refetch_must_be_in_unit_interval(capsys):
    for bad in ('-0.1', '1.5', 'nan', 'x'):
        with pytest.raises(SystemExit):
            main(['whatif', '--refetch', bad])
        capsys.readouterr()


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


def test_one_m_counts_only_the_calls_that_ran_on_the_variant():
    # a session that changed model: state.db names one for all of it, the ledger names each call
    rows = [dict(mk(0, 0, 30_000, 0, 30_000), model='a[1m]'), dict(mk(1, 10, 30_500, 30_000, 500), model='b')]
    for said in ('b', 'a[1m]'):
        assert run(rows, meta={'s': dict(model=said)})['one_m_below_160k']['total'] == 37_500, said
    plain = [dict(rows[0], model='claude-x-5-6'), rows[1]]  # an API answers without the suffix
    assert run(plain, meta={'s': dict(model='anthropic/claude-x-5.6[1m]')})['one_m_below_160k']['total'] == 37_500


def test_one_m_is_unknown_where_transcripts_do_not_name_the_variant():
    d = run([dict(r, event_id=f'cc-{i}') for i, r in enumerate(BASE)])
    assert d['one_m_below_160k'] == {'by_profile': {'p': None}, 'total': None}
    assert 'unknown where Claude Code transcripts do not name the variant' in wi.render(d)
    # what passed 160K is no candidate, whatever it ran on
    assert run([dict(mk(0, 0, 200_000, 0, 200_000), event_id='cc-1')])['one_m_below_160k']['total'] == 0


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
    # base = smallest cache_read+cache_write of the first calls = 1000, and no prompt can lose more of it than that
    b = d['base_prompt']['p']
    assert b['sessions'] == 1 and b['median_base'] == 1000
    # call 0 wrote the 1000 (1.25 each), calls 1 and 2 read them (0.1 each)
    assert b['delta'] == {'5000': -1450, '10000': -1450, '15000': -1450}
    out = wi.render(d)
    assert '(g) smaller base prompt' in out and '(h) 1M-variant' in out


def test_a_smaller_base_prompt_saves_what_each_call_paid_for_it():
    # ten sessions of one call: each writes its 30K prompt, none reads it. "Upper bound: 0%" was printed for this
    d = run([mk(i, i * 100, 30_000, 0, 30_000, sid=f's{i}') for i in range(10)])
    assert d['base_prompt']['p']['delta']['15000'] == -10 * 15_000 * 1.25
    # nothing cached: every call pays the full price of the base, and its size does not show
    d = run([mk(i, i * 100, 30_000, 0, 0) for i in range(10)])
    b = d['base_prompt']['p']
    assert b['delta']['15000'] == -10 * 15_000 and b['median_base'] is None
    assert next(x for x in wi.render(d).splitlines() if x.startswith('p  ')).split()[2] == 'unknown'


def test_clip_saves_uncached_input_where_no_write_is_reported():
    # Codex reports 0 writes: a new result arrives as uncached input. 10K result, clipped to 2K, first seen by call 1
    rows = [mk(0, 0, 1000, 0, 0), mk(1, 10, 11_000, 1000, 0), mk(2, 20, 11_100, 11_000, 0)]
    # call 1: uncached 10000->2000 (-8000 at 1.0), call 2: read -8000 at 0.1
    assert pol(run(rows, RES, refetch=0), 'clip results to 2K')['total'] == -8000 - 800
