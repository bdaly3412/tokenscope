"""#131, the reports outside `optimise`: a counter that was not reported is never read as 0, and hiding one never creates or
strengthens what a report concludes (docs/measurement.md). Expected numbers are worked out by hand from the rows."""
import random
import time
from pathlib import Path

import pytest
from test_context_alert import SID, T0, call, env  # noqa: F401  (env is a fixture)
from test_measurement_integrity import Ledger, usage

from tokenscope import (alert, anomalies, attrib, breakdown, budgets, cachesim, compress, dashboard_data, gate, profile, sdk,
                        sources, statusline, summary, webdash)
from tokenscope.diagnose import diagnose
from tokenscope.measure import COUNTERS

DAY, NOW, NOWHERE = 86400, 1_800_000_000.0, Path('no-such-home')


def row(sid, t, i=1000, read=0, write=0, out=0, **kw):
    return dict(dict(event_id=f'{sid}-{t}-{i}', profile='p', session_id=sid, started_at=t, ended_at=t + 1, input_tokens=i,
                     output_tokens=out, cached_input_tokens=read, cache_write_tokens=write, reasoning_tokens=None, kind='main',
                     aux_task=None, outcome='success', model='m', provider='r'), **kw)


def meta_of(**roots):
    """Sessions and the project each belongs to; None is the home folder."""
    return {s: dict(root=root, cwd=None, parent=None, profile='p', model=None) for s, root in roots.items()}


# ---- what was found, one test each ----------------------------------------------------------------------------------

def sdk_home(tmp_path, *events):
    for n, e in enumerate(events):
        sdk.record(dict(dict(agent='x', event_id=str(n), outcome='success', started_at=time.time() - 60), **e), tmp_path)
    return tmp_path


def test_statusline_does_not_show_zero_when_no_call_reported_usage(tmp_path):
    home = sdk_home(tmp_path, {}, {})
    assert statusline.tokens_24h(home) == statusline.tokens_24h(home) == (None, 2, False)  # computed, then cached
    assert statusline.render({}, home, True) == '24h ? tok'


def test_statusline_marks_a_call_that_reported_only_its_input(tmp_path):
    assert statusline.tokens_24h(sdk_home(tmp_path, dict(input_tokens=1000))) == (1000, 1, False)


def test_statusline_counts_failed_attempts_like_every_total(tmp_path):
    home = sdk_home(tmp_path, dict(input_tokens=1000, output_tokens=0), dict(outcome='failure', input_tokens=50, output_tokens=0),
                    dict(outcome='failure'))
    assert statusline.tokens_24h(home) == (1050, 1, False)


def test_headline_cache_share_is_over_calls_that_reported_both():
    """900 of 1,000 read; a second call of 1,000 did not say. That is not 900 of 2,000."""
    rows = [row('s', NOW, read=900), row('s', NOW + 1, read=None)]
    assert webdash.headline(breakdown.models_report(rows, {}))['cache_read_share'] == 0.9
    rows = [row('s', NOW, read=900), row('s', NOW + 1, i=None, read=900)]
    assert webdash.headline(breakdown.models_report(rows, {}))['cache_read_share'] == 0.9


def test_contradictory_counters_say_nothing_about_the_cache():
    rows = [row('s', NOW, read=500), row('s', NOW + 1, i=100, read=5000)]
    assert breakdown.models_report(rows, {})['models'][0]['cache_read_share'] == 0.5
    assert anomalies._share_bounds(rows, False)[breakdown._day(NOW, False).isoformat()] == (0.0, 1.0)
    u = profile.usage_split(rows)
    assert u['cache_read_share_of_input_pct'] == 50.0 and u['input_tokens'] == 1100 and u['cache_unreported_calls'] == 1


def test_a_large_session_does_not_rank_last_because_its_cache_split_is_missing():
    """1,000,000 prompt tokens cost at least 100,000 whatever the split was; the other session used 1,000."""
    rows, meta = [row('small', NOW), row('big', NOW, i=1_000_000, read=None, write=None, model='b')], meta_of(small='/a', big='/b')
    assert breakdown.sessions_report(rows, meta, top=1)['sessions'][0]['session'] == sources.sid8('big')
    assert breakdown.sessions_report(rows, meta, top=1, profile_calls=True)['sessions'][0]['session'] == sources.sid8('big')
    assert breakdown.models_report(rows, meta)['models'][0]['model'] == 'b'
    assert attrib.projects_report(rows, meta, top=1)['projects'][0]['project'] == 'b'


def test_text_of_models_and_trend_says_at_least_for_a_partial_sum():
    rows = [row('s', NOW, out=7), row('s', NOW + 1, i=None, out=None)]
    text = breakdown.render_models(breakdown.models_report(rows, {}))
    assert 'in at least 1,000 ' in text and 'out at least 7 ' in text
    text = breakdown.render_trend(breakdown.trend_report(rows, {}, 1, NOW + 60, covered_from=0))
    assert 'in at least 1,000 ' in text and 'out at least 7 ' in text


def test_most_usage_is_not_said_of_the_home_folder_while_other_calls_are_unreported(monkeypatch):
    rows, meta = [row('h', NOW)] + [row(f's{i}', NOW + i) for i in range(1, 4)], meta_of(h=None, s1='/w', s2='/w', s3='/w')

    def kinds(rows):
        monkeypatch.setattr(sources, 'load_attempts', lambda *a, **k: rows)
        monkeypatch.setattr(sources, 'load_tool_results', lambda *a, **k: [])
        monkeypatch.setattr(sources, 'load_sessions', lambda *a, **k: meta)
        return [r['kind'] for r in dashboard_data.recommendations(NOWHERE, now=NOW + 60, context=False)['recommendations']]

    assert kinds(rows) == []  # a quarter of all use
    assert kinds([rows[0]] + [dict(r, output_tokens=None) for r in rows[1:]]) == []
    assert kinds([rows[0]] + [dict(r, session_id=None) for r in rows[1:]]) == []  # they belong to no project, but were used
    assert kinds([rows[0]]) == ['home_folder']


def test_first_action_draws_nothing_from_a_share_of_known_usage_or_from_unreported_cache_writes():
    d = dict(waste=[], by_model=[('opus', 80)])
    assert 'opus is 80%' in summary.first_action(d)
    assert 'opus' not in summary.first_action(dict(d, share_basis='known usage'))
    text = summary.first_action(dict(waste=[], by_model=[], waste_unknown_calls=3))
    assert 'nothing to change' not in text and '3 calls did not report cache writes' in text
    rows = [row('s', NOW, model='a'), row('s', NOW + 1, i=9000, model='b')]
    assert 'b is 90%' in profile.build(rows, {}, [])['first_fix']
    hidden = [rows[0], dict(rows[1], output_tokens=None)]
    assert 'a is 100%' not in profile.build(hidden, {}, [])['first_fix']


def test_profile_totals_carry_the_interval_every_other_total_does():
    d = profile.build([row('s', NOW), row('s', NOW + 1, read=None, write=None)], {}, [])
    assert d['weighted'] == 1000 and d['weighted_bounds'] == [1100, 2250]
    assert 'between 1,100 and 2,250' in profile.render(d)
    s = profile.build([row('s', NOW), row('s', NOW + 1, out=None)], {}, [], session='s')
    assert s['totals']['weighted_bounds'] == [2000, None] and 'at least 2,000' in profile.render_session(s)


def test_diagnose_names_what_its_shares_are_of(tmp_path):
    led = Ledger(tmp_path)
    led.ok('s', time.time() - 60, usage(1000))
    led.write()
    assert diagnose(led.path)['weighted_units']['share_basis'] == 'total'
    led.ok('s', time.time() - 30, None)
    led.write()
    assert diagnose(led.path)['weighted_units']['share_basis'] == 'known usage'


def test_compress_audit_says_what_the_unobserved_compressions_could_make_of_its_share():
    def one(sid, read):
        return [row(sid, NOW), row(sid, NOW + 1, kind='auxiliary', aux_task='compression'), row(sid, NOW + 2, read=read)]
    audit = lambda *reads: compress.audit([r for n, x in enumerate(reads) for r in one(f's{n}', x)])
    assert audit(0, 900)['profiles']['p']['rebuild_share_bounds'] == [0.5, 0.5]
    d = audit(0, None)
    assert d['profiles']['p']['rebuild_share_bounds'] == [0.5, 1.0] and 'between 50% and 100%' in compress.render(d)


def test_alert_does_not_warn_from_an_older_reading_when_the_newest_call_reported_no_size(env):  # noqa: F811
    env['add'](155_000, T0)
    env['add'](None, T0 + 5)  # for example after a compression: the current size is not known
    assert alert.last_main(env['db'], SID) is None and call(env) is None


def test_a_suggested_budget_is_not_below_what_an_unmeasured_day_surely_used(tmp_path):
    """Nine days of 1,000. A tenth used 500,000 and lost only its output count: a limit of 1,200 was already broken."""
    led, now = Ledger(tmp_path), time.time()
    for k in range(11):
        led.ok('s', now - k * DAY - 600, usage(1000))
    led.ok('s', now - 500, dict(prompt_tokens=500_000, input_tokens=500_000, cache_read_tokens=0, cache_write_tokens=0))
    led.write()
    limits, detail = budgets.suggest(tmp_path, None, now, 10, 95, 1.2)
    assert limits['max_weighted_day'] >= 501_000
    d = next(d for d in detail if d['key'] == 'max_weighted_day')
    assert d['excluded_unknown'] == 1 and d['percentile_value'] == 501_000


def simulated(rows, answers):
    turns = [dict(profile='p', session=f's{i}', ts=NOW + 10 * i - 1, end=None, text='same question here', tools=False, first=True,
                  answer=cachesim.words(a)) for i, a in enumerate(answers)]
    d = cachesim.simulate(turns, rows, {}, {'m': 1.0}, [1.0])
    assert cachesim.render(d)
    return d, d['thresholds'][0]


def test_cache_sim_does_not_price_a_wrong_hit_at_part_of_its_cost():
    """Turn 1 is a right hit (1,000 saved), turn 2 a wrong one that made two calls (1,000 + 50,000). Hiding the large call
    turned a loss of 50,000 into a net of 0, and hiding both into a saving."""
    rows = [row('s0', NOW), row('s1', NOW + 10), row('s2', NOW + 20), row('s2', NOW + 21, i=50_000)]
    answers = ['one two three', 'one two three', 'nothing alike']
    d, b = simulated(rows, answers)
    assert b['net_saving_units'] == -50_000 and b['net_saving_bounds'] == [-50_000, -50_000]
    for hide in ((3,), (2, 3)):
        d, b = simulated([dict(r, output_tokens=None) if i in hide else r for i, r in enumerate(rows)], answers)
        assert b['net_saving_units'] is None and b['net_pct_of_all_units'] is None and b['net_saving_bounds'] == [None, -50_000]
        assert d['turns_unknown_cost'] == 1 and all(x['net_saving_units'] is None for x in b['by_answer_agree'])


# ---- the property: hiding counters only widens intervals and withdraws conclusions ------------------------------------

HIDE = dict(write=('cache_write_tokens',), split=('cached_input_tokens', 'cache_write_tokens'), output=('output_tokens',),
            input=('input_tokens',), all=COUNTERS)
NAMES = ('session', 'project', 'tree', 'day', 'model', 'kind', 'rule', 'threshold', 'answer_agree')


def world():
    """Three weeks, two projects and the home folder, two models and routes, idle rebuilds, compressions, failed attempts."""
    rng, rows, meta = random.Random(131), [], {}
    for n in range(42):
        sid, t = f's{n}', NOW - (n // 2) * DAY - 7200 - 3600 * (n % 2)
        meta.update(meta_of(**{sid: (None, '/a', '/b')[n % 3]}))
        for i in range(5):
            size = rng.randrange(1000, 60_000)
            read = rng.randrange(size)
            rows.append(row(sid, t + i * 700, size, read, rng.randrange(size - read), rng.randrange(900), model='mn'[n % 2],
                            provider='rq'[n % 2]))
        rows.append(row(sid, t + 750, 100, kind='auxiliary', aux_task='compression'))
        rows.append(row(sid, t + 740, 5000, outcome='failed'))
    return sorted(rows, key=lambda r: r['started_at']), meta


def documents(rows, meta, monkeypatch):
    """Every report of totals, comparisons and gates that has no property test of its own, over the same rows."""
    for name, value in dict(load_attempts=rows, load_requests=rows, load_sessions=meta, load_tool_results=[], load_config={}, unreadable=[],
                            profile_starts={'p': NOW - 40 * DAY}, latest_main=None).items():
        monkeypatch.setattr(sources, name, lambda *a, _v=value, **k: _v)
        if hasattr(summary, name):
            monkeypatch.setattr(summary, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(sources, 'load_tool_results', lambda *a, read=None, **k: read.add('p') or [] if read is not None else [])
    limits = dict(max_weighted_5h=60_000, max_weighted_day=250_000, max_weighted_week=1_500_000, max_cache_rebuilds_per_day=1,
                  max_waste_tokens_per_day=10_000, routes=dict(r=dict(max_weighted_week=700_000), q=dict(max_weighted_week=9_000_000)))
    turns = [dict(profile='p', session=s, ts=NOW - 60 * DAY + n, end=None, text='the same question', tools=False, first=True,
                  answer=cachesim.words('yes it is' if n % 3 else f'other {n}')) for n, s in enumerate(sorted(meta))]
    docs = dict(
        models=breakdown.models_report(rows, meta), sessions=breakdown.sessions_report(rows, meta, top=99),
        trend=breakdown.trend_report(rows, meta, 14, NOW, covered_from={'p': NOW - 40 * DAY}),
        projects=attrib.projects_report(rows, meta), windows=attrib.windows_report(rows, NOW, dict(week=1e6)),
        waste=attrib.waste_report(rows, []), week=summary.build(NOWHERE, days=7, now=NOW), profile=profile.build(rows, meta, []),
        check=gate.evaluate(NOWHERE, None, limits, NOW), audit=compress.audit(rows),
        cache_sim=cachesim.simulate(turns, rows, meta, dict(m=1.0, n=1.0), [1.0]),
        recommendations=dashboard_data.recommendations(NOWHERE, now=NOW, context=False))
    docs['headline'] = webdash.headline(docs['models'])
    for text in (breakdown.render_models(docs['models']), breakdown.render_sessions(docs['sessions']), breakdown.render_trend(docs['trend']),
                 summary.render(docs['week'], 'week'), profile.render(docs['profile']), compress.render(docs['audit']),
                 cachesim.render(docs['cache_sim'])):
        assert text and 'None' not in text
    return docs


def stronger(old, new, path=''):
    """Paths at which `new`, from the same rows with counters hidden, says more than `old` did."""
    key = path.rsplit('.', 1)[-1]
    if key.endswith('_bounds'):
        if old is None or new is None:
            return
        (a, b), (c, d) = old, new
        if (c is not None and (a is None or c > a)) or (d is not None and (b is None or d < b)):
            yield f'{path}: {old} -> {new}'
    elif key in ('change_pct', 'net_saving_units', 'net_pct_of_all_units', 'net_pct_of_eligible_units', 'optimistic_pct_of_all_units',
                 'optimistic_pct_of_eligible_units', 'pct_of_peak'):
        if new not in (None, 'unknown') and new != old:
            yield f'{path}: {old} -> {new}'
    elif key == 'status':
        if new not in (old, 'unknown'):
            yield f'{path}: {old} -> {new}'
    elif isinstance(new, dict) and isinstance(old, dict):
        for k in new.keys() & old.keys():
            yield from stronger(old[k], new[k], f'{path}.{k}')
    elif isinstance(new, list) and isinstance(old, list) and new and isinstance(new[0], dict):
        name = next((k for k in NAMES if k in new[0]), None)
        same = lambda x: (x.get(name), x.get('route')) if name else None
        before = {same(x): x for x in old if isinstance(x, dict)}
        for x in new:
            if name and same(x) in before:
                yield from stronger(before[same(x)], x, f'{path}[{same(x)[0]}]')
            elif key in ('findings', 'recommendations', 'waste'):
                yield f'{path}: new {same(x)}'


@pytest.mark.parametrize('mode', sorted(HIDE))
def test_hiding_counters_never_strengthens_a_report(mode, monkeypatch):
    rows, meta = world()
    whole = documents(rows, meta, monkeypatch)
    assert {r['status'] for r in whole['check']} == {'ok', 'breach'} and whole['trend']['change_pct'] is not None
    assert {f['kind'] for f in whole['waste']['findings']} == {'idle_gap_cache_rebuilds'}
    assert 0 < whole['audit']['profiles']['p']['rebuild_share'] < 1
    for fraction in (0.02, 0.4, 1.0):
        for seed in range(3):
            rng = random.Random(f'{mode} {fraction} {seed}')
            hidden = [dict(r, **dict.fromkeys(HIDE[mode])) if rng.random() < fraction else r for r in rows]
            docs = documents(hidden, meta, monkeypatch)
            assert [x for name in docs for x in stronger(whole[name], docs[name], name)] == [], (fraction, seed)
