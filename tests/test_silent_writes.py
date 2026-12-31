"""A provider that never reports cache writes (#213). Codex sends 0 with every answer: that 0 is "not reported", so no
surface may read it as "no rebuild", and a break is judged from what was read (docs/cache-bust.md)."""
import json
import time

import pytest

from tokenscope import (attrib, breakdown, budgets, cachebust, composition, compress, core, dashboard_data, diagnose, experiment, gate, mcpserver,
                        measure, optimise, profile, sources, whatif)
from tokenscope.cli import main

NOW = time.time()
IDLE = 'hand off after >1h idle rebuild'


def usage(prompt, read, write=0):
    return dict(prompt_tokens=prompt, input_tokens=prompt - read - (write or 0), cache_read_tokens=read, cache_write_tokens=write, output_tokens=10)


# three hours idle before the second call, which then reads 2K of the 90K that was cached: a rebuild nobody reported
CALLS = [('s1', -5 * 3600, usage(100_000, 90_000)), ('s1', -2 * 3600, usage(101_000, 2_000)), ('s1', -2 * 3600 + 60, usage(102_000, 100_000))]
# the same provider and model, once with a cache write: its 0 is then a real 0
REPORTS = [('s2', -4 * 3600, usage(20_000, 5_000, 1_000))]


def ledger(tmp_path, calls=CALLS, model='gpt'):
    db = tmp_path / 'hermes' / 'tokenscope' / 'ledger.sqlite3'
    db.parent.mkdir(parents=True)
    for n, (sid, at, used) in enumerate(calls):
        assert core.record(db, 'post_api_request', dict(api_request_id=f'r{n}', session_id=sid, started_at=NOW + at, ended_at=NOW + at + 1,
                                                        provider='openai', model=model, usage=used))
    return db


def home_of(db):
    return db.parents[1]


def test_a_group_is_silent_only_if_it_read_and_never_wrote():
    row = lambda read, write, model='m', **kw: dict(cached_input_tokens=read, cache_write_tokens=write, model=model, provider='p', profile='x', **kw)
    key = ('x', 'p', 'm')
    assert measure.silent_writers([row(9, 0), row(0, 0)]) == {key}
    assert measure.silent_writers([row(9, 0), row(9, 0, 'other'), row(0, 1, 'other')]) == {key}
    assert measure.silent_writers([row(9, 0), row(0, 5)]) == set()
    assert measure.silent_writers([row(0, 0), row(None, 0)]) == set()  # nothing was read either: no cache seen, 0 stands
    assert measure.cache_write(row(9, 0), {key}) is None and measure.cache_write(row(9, 0, 'other'), {key}) == 0


def test_cachebust_judges_a_silent_provider_by_what_was_read(tmp_path):
    db = ledger(tmp_path)
    d = cachebust.report(db)
    assert (d['busts'], d['busts_unknown'], d['pairs_from_reads_only'], d['consecutive_pairs']) == (1, 0, 2, 2)
    bust, = d['top']
    assert (bust['cause'], bust['lost_read_tokens'], bust['cache_write_tokens']) == ('idle_ttl', 88_000, None)
    assert d['by_cause']['idle_ttl'] == dict(calls=1, write_tokens=None)  # not "0 written again"
    assert d['by_cause']['tool_set'] == dict(calls=0, write_tokens=0)
    text = cachebust.render(d)
    assert 'cache busts: 1 in 2 call pairs' in text and 'no cache writes reported in 2, judged by what was read' in text
    assert 'lost~88,000 write unknown' in text


def test_cachebust_keeps_its_rule_where_writes_are_reported(tmp_path):
    d = cachebust.report(ledger(tmp_path, CALLS + REPORTS))
    assert (d['busts'], d['pairs_from_reads_only'], d['not_a_bust']['below_threshold']) == (0, 0, 2)
    assert 'judged by what was read' not in cachebust.render(d)


@pytest.mark.parametrize('second, lost', [
    (usage(50_000, 49_500), 0),        # a shorter prompt cannot read more than itself
    (usage(50_000, 10_000), 40_000),   # nor lose more than it could have held
    (usage(101_000, 89_000), 0),       # under min_lost
    (dict(prompt_tokens=101_000, output_tokens=10, cache_write_tokens=0), None)])  # reads not reported: cannot tell
def test_what_reads_alone_can_and_cannot_show(tmp_path, second, lost):
    d = cachebust.report(ledger(tmp_path, [CALLS[0], ('s1', -3600, second)]))
    assert (d['busts'], d['busts_unknown']) == ((None, 1) if lost is None else (int(lost > 0), 0))
    assert [b['lost_read_tokens'] for b in d['top']] == ([lost] if lost else [])


def test_composition_and_cachebust_share_one_rule(tmp_path, monkeypatch):
    calls = [dict(event_id=str(n), request_id=str(n), model='gpt', started_at=NOW + at, ended_at=NOW + at + 1, input_tokens=u['prompt_tokens'],
                  cached_input_tokens=u['cache_read_tokens'], cache_write_tokens=0) for n, (_, at, u) in enumerate(CALLS)]
    ctx = dict(calls=calls, silent=measure.silent_writers(calls), changes=(), compactions=())
    got = composition._pair(ctx, *calls[:2], cachebust.TTL_S)
    assert (got['cause'], got['lost_tokens'], got['cache_write_tokens']) == ('idle_ttl', 88_000, None)
    db = ledger(tmp_path)
    monkeypatch.setattr(cachebust, 'lost_prefix', lambda *a, **k: None)
    assert composition._pair(ctx, *calls[:2], cachebust.TTL_S) is None and cachebust.report(db)['busts'] is None


SURFACES = dict(
    waste=lambda h, rows: attrib.waste_report(rows, [])['idle_gap_rebuilds'],
    dashboard_waste=lambda h, rows: dashboard_data.waste(h, now=NOW)['idle_gap_rebuilds'],
    sessions=lambda h, rows: next(s for s in breakdown.sessions_report(rows, {})['sessions'] if s['calls'] == 3)['cache_rebuilds'],
    sessions_tree=lambda h, rows: next(s for s in breakdown.sessions_report(rows, {}, tree=True)['sessions'] if s['calls'] == 3)['cache_rebuilds'],
    diagnose=lambda h, rows: diagnose.diagnose(h / 'tokenscope' / 'ledger.sqlite3')['cache_rebuilds']['by_idle_gap']['>1h']['calls'],
    profile=lambda h, rows: next(s for s in profile._sessions(rows, {}, {}) if s['calls'] == 3)['cache_rebuilds'],
    profile_idle=lambda h, rows: next(s for s in profile._sessions(rows, {}, {}) if s['calls'] == 3)['idle_rebuilds'],
    profile_session=lambda h, rows: profile.build(rows, {}, [], session='s1')['totals']['cache_rebuilds'],
    experiment=lambda h, rows: experiment.window_metrics(rows, {}, {}, NOW - 86400, NOW)['idle_rebuilds'],
    whatif=lambda h, rows: next(p for p in whatif.whatif(rows, [], {}, 7)['policies'] if p['policy'] == IDLE)['total'],
    whatif_profile=lambda h, rows: next(p for p in whatif.whatif(rows, [], {}, 7)['policies'] if p['policy'] == IDLE)['by_profile']['default'],
    optimise_pressure=lambda h, rows: optimise.pressure(optimise.Snapshot.of(rows=rows, now=NOW), ['s1'])['cache_write_share_of_input'],
)


@pytest.mark.parametrize('surface', SURFACES)
def test_a_provider_that_never_reports_writes_reads_unknown_not_zero(tmp_path, surface):
    for calls, expected in ((CALLS, None), (CALLS + REPORTS, 0)):
        home = home_of(ledger(tmp_path / str(len(calls)), calls))
        assert SURFACES[surface](home, sources.load_attempts(home)) == expected, f'{surface}, {len(calls)} calls'


def test_the_calls_that_could_be_a_rebuild_are_counted(tmp_path):
    home = home_of(ledger(tmp_path))
    rows = sources.load_attempts(home)
    assert attrib.waste_report(rows, [])['unknown_cache_write_calls'] == 2
    assert breakdown.sessions_report(rows, {})['sessions'][0]['cache_write_unknown_calls'] == 3
    assert diagnose.diagnose(home / 'tokenscope' / 'ledger.sqlite3')['cache_rebuilds']['unknown_write_calls'] == 2
    s = profile.build(rows, {}, [], session='s1')['totals']
    assert (s['rebuild_unknown_calls'], s['cache_write_unknown_calls']) == (2, 3)


def test_waste_loads_the_columns_that_tell_who_reports(tmp_path, capsys):
    home = home_of(ledger(tmp_path))
    assert main(['waste', '--home', str(home), '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert (d['idle_gap_rebuilds'], d['unknown_cache_write_calls']) == (None, 2)
    assert main(['profile', '--home', str(home), '--json']) == 0
    assert json.loads(capsys.readouterr().out)['waste']['idle_gap_rebuilds'] is None


def test_a_budget_on_rebuilds_is_not_met_by_silence(tmp_path):
    limits = {'max_cache_rebuilds_per_day': 5}
    for calls, status in ((CALLS, 'unknown'), (CALLS + REPORTS, 'ok')):
        home = home_of(ledger(tmp_path / status, [('s0', -30 * 3600, usage(100_000, 90_000)), *calls]))
        rule, = gate.evaluate(home, None, limits, NOW)
        assert rule['status'] == status, rule
        values, _, unknown = budgets.observe(home, None, NOW, 1)['max_cache_rebuilds_per_day']
        assert (values, unknown) == (([], 1) if status == 'unknown' else ([0], 0))


def test_the_cache_tool_does_not_say_that_no_rebuild_was_found(tmp_path):
    for calls, said in ((CALLS, 'Idle-gap rebuilds: unknown. 2 calls did not report cache writes'), (CALLS + REPORTS, 'No idle-gap rebuilds found.')):
        text, d = mcpserver.cache_efficiency(home_of(ledger(tmp_path / str(len(calls)), calls)), dict(days=7, agent='all'), NOW)
        assert said in text and d['idle_rebuilds'] is None


def test_optimise_does_not_count_silence_as_no_writes(tmp_path):
    for calls, silent in ((CALLS, True), (CALLS + REPORTS, False)):
        rows = sources.load_attempts(home_of(ledger(tmp_path / str(len(calls)), calls)))
        s = optimise.Snapshot.of(rows=rows, now=NOW, meta={sid: dict(cwd='/w/app', root=None, parent=None) for sid in ('s1', 's2')})
        mine = s.by_session['s1']
        assert optimise._r03_session(mine, s.caps, s.limits['soon'], s.silent)[0]['cache_write_tokens'] == (None if silent else 0)
        table, = optimise.project_table(s)[0].values()
        # the most this project may have written: everything it did not read, unless its 0 is a real one
        assert table['most_write'] == (303_000 - 192_000 if silent else 1_000)


def test_optimise_counts_silent_calls_beside_the_rebuilds_it_found():
    def row(sid, n, model, read, write):
        return dict(event_id=f'{sid}-{n}', kind='main', session_id=sid, profile='p', provider='x', model=model, started_at=NOW - 86400 + 3600 * n,
                    ended_at=NOW - 86400 + 3600 * n + 5, input_tokens=100_000, output_tokens=10, cached_input_tokens=read, cache_write_tokens=write,
                    outcome='success')
    rows = [row('a', n, 'claude', 0, 90_000) for n in range(12)] + [row('b', n, 'gpt', 50_000, 0) for n in range(4)]
    found, = optimise.r04_cache_rebuilds(optimise.Snapshot.of(rows=rows, now=NOW))
    assert (found['observation']['rebuilds'], found['observation']['unknown_write_calls']) == (11, 3)


def test_writes_per_verified_success_are_not_0_for_a_silent_provider():
    from tests.test_optimise_workload import combine, drift
    parts = drift()
    for r in parts[0][0]:
        r['cached_input_tokens'] = 5_000
    found, = optimise.r16_workload(combine(*parts))
    assert found['observation']['later']['cache_write_per_success'] == dict(value=None, ci95=None, n=0)


def test_a_day_and_a_session_of_the_dashboard_say_that_rebuilds_are_not_reported(tmp_path):
    for calls, silent in ((CALLS, True), (CALLS + REPORTS, False)):
        home = home_of(ledger(tmp_path / str(len(calls)), calls))
        rows = sources.load_attempts(home)
        days = [b['cache'] for b in breakdown.trend_report(rows, {}, 3, NOW, covered_from=0, detail=True)['buckets']]
        busy = [c for c in days if c['read_units']]
        assert {c['rebuilds'] for c in busy} == {c['rebuilt_tokens'] for c in busy} == {c['rebuilt_units'] for c in busy} == ({None} if silent else {0})
        assert sum(c['rebuild_unknown_calls'] for c in days) == (3 if silent else 0) and not any(c['unknown_calls'] for c in days)
        assert days[0]['rebuilds'] == 0  # a day without calls had none
        session = next(s for s in breakdown.sessions_report(rows, {}, profile_calls=True)['sessions'] if s['calls'] == 3)
        assert {p['write'] for p in session['points']} == ({None} if silent else {0})


def test_what_a_silent_provider_wrote_after_a_compression_is_unknown():
    row = lambda at, kind='main', read=50_000, write=0, model='gpt': dict(profile='p', session_id='s', provider='x', model=model, kind=kind, started_at=at,
        ended_at=at, aux_task='compression' if kind != 'main' else None, outcome='success', input_tokens=60_000, cached_input_tokens=read, cache_write_tokens=write)
    rows = [row(1), row(2, 'auxiliary', 0), row(3, read=0), row(4)]
    assert [(e['cw_after'], e['rebuild']) for e in compress.events(rows)] == [(None, True)]  # the reads still show the rebuild
    assert compress.events(rows + [row(0, write=1)])[0]['cw_after'] == 0


def test_one_policy_of_whatif_does_not_blank_another(tmp_path):
    """Tool output that was not read hides clip and mask, a silent provider the idle hand-off: neither hides the other."""
    rows = sources.load_attempts(home_of(ledger(tmp_path)))
    known = lambda read: {p['policy'] for p in whatif.whatif(rows, [], {}, 7, read=read)['policies'] if p['total'] is not None}
    every = {p['policy'] for p in whatif.whatif(rows, [], {}, 7)['policies']}
    assert known(None) == every - {IDLE}
    assert known(dict(hermes=set(), agents={})) == {p for p in every if p.startswith('compress')}
    rows = sources.load_attempts(home_of(ledger(tmp_path / 'b', CALLS + REPORTS)))
    assert known(dict(hermes=set(), agents={})) == {p for p in every if p.startswith('compress')} | {IDLE}


@pytest.mark.parametrize('gap, write, count, unknown', [
    (3, None, 0, 0), (300, None, 0, 0),       # no idle gap, so no idle rebuild whatever was written
    (301, None, None, 1), (7200, None, None, 1), (7200, 40_000, 1, 0), (3, 40_000, 0, 0),
    (None, None, 0, 0), (None, 40_000, 0, 0)])  # no end recorded: the gap is at most the second between the two starts
def test_an_unknown_write_after_a_short_gap_is_no_idle_rebuild(gap, write, count, unknown):
    row = lambda start, end, wrote: dict(kind='main', outcome='success', session_id='s', profile='p', provider='x', model='m', started_at=start,
                                         ended_at=end, cached_input_tokens=0, cache_write_tokens=wrote)
    d = attrib.waste_report([row(100, None if gap is None else 101, 5), row(101 + (gap or 0), 9000, write)], [])
    assert (d['idle_gap_rebuilds'], d['idle_gap_rebuilds_unknown'], d['unknown_cache_write_calls']) == (count, unknown, int(write is None))


@pytest.mark.parametrize('write, count, unknown', [(None, None, 1), (40_000, None, 1), (5, 0, 0)])
def test_a_long_time_between_two_starts_leaves_an_unknown_gap_unknown(write, count, unknown):
    row = lambda start, wrote: dict(kind='main', outcome='success', session_id='s', profile='p', provider='x', model='m', started_at=start,
                                    ended_at=None, cached_input_tokens=0, cache_write_tokens=wrote)
    d = attrib.waste_report([row(100, 5), row(401, write)], [])
    assert (d['idle_gap_rebuilds'], d['idle_gap_rebuilds_unknown']) == (count, unknown)


def test_short_gaps_say_nothing_about_the_call_after_an_idle_one(tmp_path):
    """The third call came a minute after the second: that it is no idle rebuild does not make the second one a 0."""
    d = attrib.waste_report(sources.load_attempts(home_of(ledger(tmp_path))), [])
    assert (d['idle_gap_rebuilds'], d['idle_gap_rebuilds_unknown'], d['unknown_cache_write_calls']) == (None, 1, 2)


def test_a_waste_limit_is_open_only_while_a_call_may_be_an_idle_rebuild(tmp_path):
    """`check` and `budgets suggest` ask the same question as `waste`: was there a call after an idle gap whose write is unknown?"""
    row = lambda start, sid='s', write=0, kind='main': dict(kind=kind, outcome='success', session_id=sid, profile='p', provider='x', model='m',
                                                          started_at=start, ended_at=start + 1, cached_input_tokens=9000, cache_write_tokens=write)
    blind = lambda *rows: gate.waste_tokens(rows, [], measure.silent_writers(rows))[1]
    assert blind(row(0), row(10), row(20)) == 0 and blind(row(0), row(10), row(9000)) == 1
    assert blind(row(0), row(10, None)) == 1 and blind(row(0), row(9000, kind='auxiliary')) == 0
    assert blind(row(0), row(10), row(9000), row(0, 'other', 5)) == 0  # the group does report: its 0 is real
    assert blind(row(0, None), row(10, None, None)) == 2  # no session: nothing says how long before them the last call was
