import io
import json
import sys

from tokenscope import profile
from tokenscope.cli import main
from tokenscope.sources import sid8

T0 = 1_000_000.0


def row(sid, i, start, prompt, read, write, out=100, kind='main', profile_='coder', known=True, dur=5):
    return dict(event_id=f'{sid}-{i}', kind=kind, session_id=sid, profile=profile_, model='m', started_at=start,
                ended_at=start + dur, input_tokens=prompt if known else None, output_tokens=out if known else None,
                cached_input_tokens=read if known else None, cache_write_tokens=write if known else None)


def result(sid, tool, chars, ts, later=3, path=None):
    return dict(session=sid, tool=tool, chars=chars, ts=ts, later_calls=later, bounded=False, path=path)


def fixture():
    """Session 'a': 5 calls, growing, one idle rebuild (call 4), one unknown-usage call; session 'b' small."""
    rows = [row('a', 0, T0, 10_000, 0, 10_000), row('a', 1, T0 + 20, 20_000, 10_000, 10_000),
            row('a', 2, T0 + 40, 0, 0, 0, known=False), row('a', 3, T0 + 60, 140_000, 0, 139_000, dur=5),
            row('a', 4, T0 + 1000, 150_000, 0, 149_000),  # 935 s idle gap, full rewrite
            row('b', 0, T0 + 5, 5_000, 4_000, 800, profile_='default')]
    results = [result('a', 'read_file', 8_000, T0 + 7, path='src/x.py'), result('a', 'read_file', 8_000, T0 + 27, path='src/x.py'),
               result('a', 'mcp__docs__search', 100_000, T0 + 47), result('b', 'terminal', 400, T0 + 6)]
    return rows, results


def test_build_aggregate_sections_unknown_not_zero():
    rows, results = fixture()
    d = profile.build(rows, {}, results, days=7)
    assert d['schema'] == 'tokenscope.profile.v1' and d['calls'] == 6 and d['sessions'] == 2
    u = d['usage']
    assert u['unknown_usage_calls'] == 1 and u['known_calls'] == 5
    assert u['parts']['cache_read']['tokens'] == 14_000 and u['parts']['cache_write']['tokens'] == 10_000 + 10_000 + 139_000 + 149_000 + 800
    assert u['parts']['output']['tokens'] == 500  # the unknown call adds nothing, not even 0 to a share
    assert abs(sum(p['share_pct'] for p in u['parts'].values()) - 100) < 0.5
    assert d['consumers']['tools'][0]['tool'] == 'mcp:docs'
    kinds = {f['kind'] for f in d['waste']['findings']}
    assert {'repeated_file_reads', 'idle_gap_cache_rebuilds'} <= kinds and any(k.startswith('results_over') for k in kinds)
    [s] = d['inefficient_sessions']
    assert s['session'] == sid8('a') and s['idle_rebuilds'] == 1 and 'context > 120K' in s['flags'] and s['unknown_usage_calls'] == 1
    assert '"a"' not in json.dumps(d)  # raw session ids are never emitted
    assert d['outcomes'] == dict(available=False, hint=profile.OUTCOME_HINT) and d['first_fix']
    json.dumps(d)


def test_all_unknown_is_unknown():
    d = profile.build([row('a', 0, T0, 0, 0, 0, known=False)], {}, [])
    assert d['weighted'] is None and d['usage']['parts']['output']['tokens'] is None and d['usage']['unknown_usage_calls'] == 1
    assert d['consumers']['available'] is False
    assert 'unknown' in profile.render(d)


def test_extra_result_sources_are_just_more_list_items():
    rows, results = fixture()
    extra = [result('a', 'Read', 4_000_000, T0 + 30)]  # e.g. a Claude Code transcript source
    d = profile.build(rows, {}, results + extra)
    assert d['consumers']['tools'][0]['tool'] == 'Read'


def test_render_order_and_ascii_fallback(monkeypatch):
    rows, results = fixture()
    d = profile.build(rows, {}, results)
    utf = io.TextIOWrapper(io.BytesIO(), encoding='utf-8')
    monkeypatch.setattr(sys, 'stdout', utf)
    text = profile.render(d)
    heads = ['WHERE THE CONTEXT WENT', 'TOP CONTEXT CONSUMERS', 'REPEATED FILE READS', 'EXPENSIVE TOOL OUTPUTS',
             'IDLE CACHE REBUILDS', 'INEFFICIENT SESSIONS', 'EFFICIENCY VS OUTCOMES', 'FIRST FIX']
    at = [text.index(h) for h in heads]
    assert at == sorted(at) and 'weighted units: proxy, not billing' in text and '▓' in text
    assert 'tokenscope outcome run --id ID -- pytest' in text
    monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(io.BytesIO(), encoding='ascii'))
    plain = profile.render(d)
    assert plain.isascii() and '#' in plain


def test_session_mode_timeline():
    rows, results = fixture()
    d = profile.build(rows, {}, results, days=7, session='a')
    assert d['mode'] == 'session' and d['session'] == sid8('a')
    tl = d['timeline']
    assert [t['index'] for t in tl] == [1, 2, 3, 4, 5] and tl[2]['usage_known'] is False and tl[2]['prompt_tokens'] is None
    assert tl[4]['rebuild'] == 'idle' and tl[4]['gap_s'] == 935 and tl[3]['rebuild'] == 'busy'  # a rewrite without an idle gap is not an idle rebuild
    assert tl[1]['tools'] == [dict(tool='read_file', calls=1, est_tokens=2000)]  # lands on the next call
    assert tl[3]['tools'][0]['tool'] == 'mcp:docs'
    assert d['totals']['idle_rebuilds'] == 1 and d['totals']['unknown_usage_calls'] == 1
    assert {f['kind'] for f in d['waste']['findings']} >= {'repeated_file_reads', 'idle_gap_cache_rebuilds'}
    text = profile.render_session(d)
    assert 'REBUILD after idle' in text and 'unknown' in text and 'FINDINGS IN THIS SESSION' in text


def test_resolve_session():
    rows, _ = fixture()
    assert profile.resolve_session(rows, 'a') == ('a', None)
    assert profile.resolve_session(rows, sid8('b')[:5]) == ('b', None)
    assert profile.resolve_session(rows, 'zz')[0] is None


def test_cli_exit_3_without_ledger(tmp_path, capsys):
    assert main(['profile', '--home', str(tmp_path)]) == 3
    assert 'no ledger' in capsys.readouterr().err
