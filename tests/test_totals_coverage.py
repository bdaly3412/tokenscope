"""Totals, counts and coverage (docs/measurement.md, "Who is counted"): rows go through the real writer, reports come
from the CLI, and every expected number is worked out by hand from the synthetic population.
"""
import json
import re
import sqlite3
import time

import pytest

from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope.cli import main


def text(capsys, *args, code=0):
    assert main([str(a) for a in args]) == code
    return capsys.readouterr().out


def noon(days_ago):
    """Local noon `days_ago` days back: well inside a local or UTC calendar day."""
    t = time.localtime(time.time() - days_ago * DAY)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))


# ---- 1. optimise: unknown is not zero -------------------------------------------------------------------------------

def test_optimise_does_not_report_zero_when_no_call_reported_usage(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    for i in range(5):
        led.ok('s', t + i, None)
    led.write()
    d = cli(capsys, 'optimise', '--home', home, '--json')
    o = d['observed']
    assert (o['calls'], o['input_tokens'], o['output_tokens'], o['weighted_units']) == (5, None, None, None)
    assert o['unknown_usage_calls'] == 5 and o['cache_read_share_of_input'] is None
    assert d['usage_context']['weighted_units'] is None and d['usage_context']['active_days'] == 1
    assert d['coverage']['tool_result_input_tokens'] is None
    out = text(capsys, 'optimise', '--home', home)
    assert 'unknown input tokens' in out and 'unknown weighted units' in out


def test_optimise_cache_read_share_uses_only_calls_that_reported_it(tmp_path, capsys):
    """One call read 800 of 1,000. A second reported no cache counters: that is not 800 of 2,000."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000, read=800))
    led.ok('s', t + 1, dict(prompt_tokens=1000, input_tokens=1000, output_tokens=0))
    led.write()
    o = cli(capsys, 'optimise', '--home', home, '--json')['observed']
    assert o['cache_read_share_of_input'] == 0.8 and o['unweighed_calls'] == 1


def test_optimise_and_its_data_line_count_the_same_calls_of_unknown_usage(tmp_path, capsys):
    """#236: "14 of 56 calls have missing or contradictory usage" and, further down, "0 calls with unknown usage"."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000, read=800))
    led.ok('s', t + 1, dict(prompt_tokens=1000, input_tokens=1000, output_tokens=0))  # no cache counters
    led.ok('s', t + 2, usage(1000, read=800))
    led.ok('s', t + 3, None)
    led.write()
    with sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3') as db:
        db.execute('UPDATE requests SET cached_input_tokens = 2000 WHERE started_at = ?', (t + 2,))  # more than the input
        a, *names = [c[1] for c in db.execute('PRAGMA table_info(requests)')]
        assert a == 'event_id'
        db.execute(f"INSERT INTO requests SELECT 'failed', {', '.join(names)} FROM requests WHERE started_at = ?", (t + 3,))
        db.execute("UPDATE requests SET outcome = 'failed' WHERE event_id = 'failed'")
    d = cli(capsys, 'optimise', '--home', home, '--json')
    c = d['coverage']
    assert (c['calls'], c['unknown_usage_calls'], c['unknown_usage_calls_left_out'], c['unknown_token_calls']) == (4, 3, 1, 1)
    assert d['data_trust']['unknown_usage_calls'] == 4 and d['observed']['unknown_usage_calls'] == d['observed']['unweighed_calls'] == 3
    out = text(capsys, 'optimise', '--home', home)
    assert '4 of 5 calls have missing or contradictory usage' in out
    assert '4 calls with missing or contradictory usage (1 of them among the attempts left out)' in out and 'unknown usage' not in out
    assert re.search(r'at least [\d,]+ weighted units .*, at least [\d,]+ per active day', out)
    assert 'at least 3,000 input tokens' in out  # the counters that are known are still summed, and one call has none


# ---- 2. reports about answers name what they leave out --------------------------------------------------------------

def one_answer_nine_failures(tmp_path):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000))
    for i in range(9):
        led.fail('s', t + 1 + i)
    led.write()
    return home


def test_profile_names_the_failed_attempts_it_leaves_out(tmp_path, capsys):
    home = one_answer_nine_failures(tmp_path)
    d = cli(capsys, 'profile', '--home', home, '--json')
    assert (d['calls'], d['weighted'], d['failed_calls_left_out']) == (1, 1000, 9)
    assert '9 failed' in text(capsys, 'profile', '--home', home)
    s = cli(capsys, 'profile', '--home', home, '--session', 's', '--json')
    assert s['failed_calls_left_out'] == 9


def test_profile_of_only_failed_attempts_does_not_say_there_were_no_calls(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    for i in range(3):
        led.fail('s', t + i)
    led.write()
    assert cli(capsys, 'profile', '--home', home, '--json')['failed_calls_left_out'] == 3
    assert '3 failed' in text(capsys, 'profile', '--home', home)


def test_every_report_about_answers_names_failed_attempts(tmp_path, capsys):
    home = one_answer_nine_failures(tmp_path)
    assert cli(capsys, 'optimise', '--home', home, '--json')['coverage']['failed_calls_left_out'] == 9
    assert '9 failed' in text(capsys, 'optimise', '--home', home)
    assert cli(capsys, 'waste', '--home', home, '--json')['failed_calls_left_out'] == 9
    assert '9 failed' in text(capsys, 'waste', '--home', home)
    assert cli(capsys, 'anomalies', '--home', home, '--json')['failed_calls_left_out'] == 9
    assert '9 failed' in text(capsys, 'anomalies', '--home', home)
    db = home / 'tokenscope' / 'ledger.sqlite3'
    assert cli(capsys, '--db', db, 'cachebust', '--json')['failed_calls_left_out'] == 9
    assert '9 failed' in text(capsys, '--db', db, 'cachebust')
    b = cli(capsys, 'budgets', 'suggest', '--home', home, '--json', code=3)
    assert b['failed_calls_left_out'] == 9


# ---- 3. coverage is per profile ------------------------------------------------------------------------------------

def a_long_b_new(tmp_path, a_days=20, b_days=7):
    """`a` used 1,000 a day for 20 days; `b`, just as steady, was first recorded 7 days ago. Nothing grew."""
    home = tmp_path / 'h'
    a, b = Ledger(home), Ledger(home, 'b')
    for k in range(a_days):
        a.ok(f'a{k}', noon(k) if k else time.time() - 60, usage(1000))
    for k in range(b_days):
        b.ok(f'b{k}', noon(k) if k else time.time() - 60, usage(1000))
    a.write(), b.write()
    return home


def test_trend_gives_no_change_when_a_profile_is_new(tmp_path, capsys):
    home = a_long_b_new(tmp_path)
    d = cli(capsys, 'trend', '--home', home, '--days', 14, '--json')
    assert d['change_pct'] is None and d['change_pct_bounds'] is None
    assert d['uncovered_profiles'] == ['b'] and d['silent_profiles'] == []
    old = d['buckets'][0]
    assert old['unrecorded_profiles'] == ['b'] and old['weighted'] == 1000 and old['weighted_bounds'] == [1000, None]
    out = text(capsys, 'trend', '--home', home, '--days', 14)
    assert 'b not recorded' in out


def test_week_and_today_name_the_new_profile(tmp_path, capsys):
    home = a_long_b_new(tmp_path, b_days=1)
    for cmd in ('today', 'week'):
        d = cli(capsys, cmd, '--home', home, '--json')
        assert d['change_pct'] is None and d['change_pct_bounds'] is None, cmd
        assert d['uncovered_profiles'] == ['b'] and d['prev_covered'] is False
        assert '(b not recorded)' in text(capsys, cmd, '--home', home)


def test_a_profile_that_stopped_is_named_beside_the_change(tmp_path, capsys):
    home = tmp_path / 'h'
    a, b = Ledger(home), Ledger(home, 'b')
    for k in range(20):
        a.ok(f'a{k}', noon(k) if k else time.time() - 60, usage(1000))
    for k in range(7, 20):  # before noon, noon(7) is still inside the last 7 days
        b.ok(f'b{k}', min(noon(k), time.time() - 7 * DAY - 60), usage(1000))
    a.write(), b.write()
    d = cli(capsys, 'trend', '--home', home, '--days', 14, '--json')
    assert d['uncovered_profiles'] == [] and d['silent_profiles'] == ['b'] and d['change_pct'] == -50
    assert 'no calls from b' in text(capsys, 'trend', '--home', home, '--days', 14)
    w = cli(capsys, 'week', '--home', home, '--json')
    assert w['silent_profiles'] == ['b'] and 'no calls from b' in text(capsys, 'week', '--home', home)


def test_anomalies_do_not_flag_the_start_of_a_profile(tmp_path, capsys):
    """`a` uses 10,000 a day; `b` starts 5 days ago with 100,000 a day. The jump is b starting to be recorded."""
    home = tmp_path / 'h'
    a, b = Ledger(home), Ledger(home, 'b')
    for k in range(1, 30):
        a.ok(f'a{k}', noon(k), usage(10_000))
    for k in range(1, 6):
        b.ok(f'b{k}', noon(k), usage(100_000))
    a.write(), b.write()
    d = cli(capsys, 'anomalies', '--home', home, '--json')
    last = d['days'][-1]
    assert last['uncovered_profiles'] == ['b'] and not last['metrics']['weighted_units']['flagged']
    assert not [x for x in d['alerts'] if x['scope'] == 'day']
    assert 'b not recorded' in text(capsys, 'anomalies', '--home', home)


def test_optimise_baseline_needs_every_profile_recorded(tmp_path, capsys):
    home = a_long_b_new(tmp_path)
    u = cli(capsys, 'optimise', '--home', home, '--json')['usage_context']
    assert u['baseline']['change_ratio'] is None and u['baseline']['uncovered_profiles'] == ['b']


def test_check_says_how_long_a_new_profile_was_recorded(tmp_path, capsys):
    home = a_long_b_new(tmp_path, b_days=1)
    rule = cli(capsys, 'check', '--home', home, '--max-week', 10**9, '--json')['rules'][0]
    assert rule['partly_recorded_profiles'] == ['b'] and rule['covered_hours'] < 1
    assert 'b' in rule['reason']


def test_budgets_do_not_fill_a_new_profile_with_zero(tmp_path, capsys, monkeypatch):
    # run at noon: late in the day yesterday's noon is 35 hours back, which is 7 covered 5-hour windows, enough to suggest
    at = noon(0)
    monkeypatch.setattr(time, 'time', lambda: at)
    home = a_long_b_new(tmp_path, b_days=2)
    d = cli(capsys, 'budgets', 'suggest', '--home', home, '--days', 14, '--json', code=3)
    day = next(r for r in d['rules'] if r['key'] == 'max_weighted_day')
    assert day['periods_used'] <= 1 and day['not_recorded_profiles'] == ['b']


def test_report_marks_days_before_a_profile_was_recorded(tmp_path, capsys):
    home = a_long_b_new(tmp_path)
    page = text(capsys, 'report', '--home', home, '--stdout')
    assert 'partial: b not recorded' in page


# ---- 4. diagnose: no prompt size is not "under the threshold" -------------------------------------------------------

def test_diagnose_missing_prompt_sizes_are_not_zero_breaches(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 3600
    led = Ledger(home)
    for i in range(3):
        led.ok('s', t + i * 600, None)
    led.write()
    d = cli(capsys, '--db', led.path, 'diagnose')
    c = d['context']
    assert c['calls_over'] == {'150k': None, '200k': None, '300k': None} and c['unknown_context_calls'] == 3
    assert c['flagged_sessions'] is None and c['flagged_sessions_unknown'] == 1
    s = c['top_sessions'][0]
    assert s['calls_over_150k'] is None and s['flag_no_compression_over_cap'] is None
    r = d['cache_rebuilds']
    assert r['unknown_write_calls'] == 2 and r['by_idle_gap']['5-60min'] == {'calls': None, 'write_tokens': None}


def test_diagnose_counts_what_is_known_and_says_how_much_is_not(tmp_path, capsys):
    """One 210,000 prompt and one unknown: at least 1 over 150K and 200K, 0 over 300K, and 1 that did not say."""
    home, t = tmp_path / 'h', time.time() - 3600
    led = Ledger(home)
    led.ok('s', t, usage(210_000))
    led.ok('s', t + 10, None)
    led.ok('u', t + 20, usage(1000))
    led.write()
    c = cli(capsys, '--db', led.path, 'diagnose')['context']
    assert c['calls_over'] == {'150k': 1, '200k': 1, '300k': 0} and c['unknown_context_calls'] == 1
    assert c['flagged_sessions'] == 1 and c['flagged_sessions_unknown'] == 0


# ---- 5. unknown cache counters are never priced as uncached --------------------------------------------------------

def test_no_total_prices_unknown_cache_counters_as_uncached(tmp_path, capsys):
    """100,000 prompt tokens, no cache counters: between 10,000 and 125,000, never a point of 100,000."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, dict(prompt_tokens=100_000, input_tokens=100_000, output_tokens=0))
    led.write()
    assert cli(capsys, '--db', led.path, 'diagnose')['weighted_units']['total'] is None
    assert cli(capsys, 'today', '--home', home, '--json')['weighted'] is None
    assert cli(capsys, 'windows', '--home', home, '--json')['routes']['p']['5h']['used'] is None
    assert cli(capsys, 'projects', '--home', home, '--json')['total']['weighted'] is None
    assert cli(capsys, 'sessions', '--home', home, '--json')['sessions'][0]['weighted'] is None
    assert json.loads(text(capsys, 'export', '--home', home, '--format', 'jsonl').splitlines()[0])['weighted'] is None


# ---- 6. unknown cache writes are not "no rebuild" ------------------------------------------------------------------

def idle_pairs_without_cache_writes(tmp_path):
    home, t = tmp_path / 'h', time.time() - 4 * 3600
    led = Ledger(home)
    for i in range(3):
        led.ok('s', t + i * 1200, dict(prompt_tokens=50_000, input_tokens=50_000, output_tokens=1))
    led.write()
    return home, led


def test_waste_does_not_say_there_were_no_rebuilds(tmp_path, capsys):
    home, _ = idle_pairs_without_cache_writes(tmp_path)
    d = cli(capsys, 'waste', '--home', home, '--json')
    assert d['idle_gap_rebuilds'] is None and d['idle_gap_rebuilds_unknown'] == 2


def test_profile_does_not_say_there_were_no_rebuilds(tmp_path, capsys):
    home, _ = idle_pairs_without_cache_writes(tmp_path)
    s = cli(capsys, 'profile', '--home', home, '--session', 's', '--json')
    assert s['totals']['cache_rebuilds'] is None and s['totals']['idle_rebuilds'] is None
    assert s['totals']['cache_write_unknown_calls'] == 3  # every main call, as in the per-session list
    u = cli(capsys, 'profile', '--home', home, '--json')['usage']
    assert u['parts']['cache_read']['tokens'] is None and u['parts']['uncached']['tokens'] is None
    assert u['parts']['cache_unreported']['tokens'] == 150_000
    assert 'IDLE CACHE REBUILDS: unknown' in text(capsys, 'profile', '--home', home)


def test_cachebust_does_not_say_there_were_no_busts(tmp_path, capsys):
    _, led = idle_pairs_without_cache_writes(tmp_path)
    d = cli(capsys, '--db', led.path, 'cachebust', '--json')
    assert d['busts'] is None and d['busts_unknown'] == 2
    assert all(v == {'calls': None, 'write_tokens': None} for v in d['by_cause'].values())
    assert 'cache busts: unknown' in text(capsys, '--db', led.path, 'cachebust')


def test_window_peak_share_is_not_stated_when_some_calls_are_unknown(tmp_path, capsys):
    """Both the current window and the peak are lower bounds: their ratio bounds nothing."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000))
    led.ok('s', t + 1, None)
    led.write()
    w = cli(capsys, 'windows', '--home', home, '--json')['routes']['p']['5h']
    assert w['used'] == 1000 and w['lower_bound'] is True and w['pct_of_peak'] == 'unknown'


# ---- 7. baseline comparison -----------------------------------------------------------------------------------------

def test_baseline_diff_is_not_a_drop_when_the_missing_usage_is_in_another_profile(tmp_path):
    from tokenscope import summary

    home = tmp_path / 'h'
    a, b = Ledger(home), Ledger(home, 'b')
    for led in (a, b):
        led.ok('old', noon(9), usage(1))  # both were recorded before the baseline period
    a.ok('s', noon(3), usage(100)), b.ok('s', noon(3), usage(900))
    a.ok('s', noon(1), usage(100))
    for i in range(20):
        b.ok('s', noon(1) + i, None)
    a.write(), b.write()
    base = summary.digest_metrics(home, None, 2, noon(1))  # local days 3 and 2 ago
    cur = summary.digest_metrics(home, None, 2, noon(0) if time.localtime().tm_hour >= 12 else time.time())
    d = summary.diff_metrics(base, cur)
    assert d['change_pct'] is None and d['unknown_usage_profiles'] == ['b'] and d['current_unknown_usage_calls'] == 20


@pytest.mark.parametrize('unknown, answered', [(1, 0), (1, 1)])  # profile b: wholly or partly unknown
def test_baseline_diff_shows_no_figure_that_leaves_out_part_of_the_workload(tmp_path, unknown, answered):
    from tokenscope import summary

    home = tmp_path / 'h'
    a, b = Ledger(home), Ledger(home, 'b')
    for led in (a, b):
        led.ok('old', noon(9), usage(1))
        led.ok('s', noon(3), usage(1000))
    a.ok('s', noon(1), usage(100))
    for i in range(unknown):
        b.ok('s', noon(1) + i, None)
    for i in range(answered):
        b.ok('s', noon(1) + 60 + i, usage(10))
    a.write(), b.write()
    base = summary.digest_metrics(home, None, 2, noon(1))
    cur = summary.digest_metrics(home, None, 2, noon(0) if time.localtime().tm_hour >= 12 else time.time())
    d = summary.diff_metrics(base, cur)
    assert d['baseline_per_day'] == 1000 and None not in d['baseline_daily_range']
    assert d['current_per_day'] is None and d['change_pct'] is None and d['current_daily_range'] == [None, None]
    assert d['unknown_usage_profiles' if not answered else 'partly_unknown_profiles'] == ['b']
    # the same the other way round: an incomplete baseline is no whole either
    d = summary.diff_metrics(cur, base)
    assert d['baseline_per_day'] is None and d['baseline_daily_range'] == [None, None] and d['current_per_day'] == 1000


def test_baseline_diff_shows_no_figure_for_a_side_with_an_unreadable_ledger():
    from tokenscope import summary

    doc = dict(days=2, daily_min=1, daily_max=2, profiles={'a': dict(weighted=100, calls=1, unknown_usage_calls=0)})
    d = summary.diff_metrics(doc, {**doc, 'unreadable_ledgers': ['b']})
    assert d['baseline_per_day'] == 50 and d['current_per_day'] is None and d['current_daily_range'] == [None, None]


def test_baseline_diff_names_new_and_silent_profiles(tmp_path):
    from tokenscope import summary

    home = tmp_path / 'h'
    a, b, c = Ledger(home), Ledger(home, 'b'), Ledger(home, 'c')
    a.ok('old', noon(9), usage(1)), b.ok('old', noon(9), usage(1))
    a.ok('s', noon(3), usage(1000)), b.ok('s', noon(3), usage(1000))
    a.ok('s', noon(1), usage(1000))
    a.write(), b.write()
    base = summary.digest_metrics(home, None, 2, noon(1))
    d = summary.diff_metrics(base, summary.digest_metrics(home, None, 2, time.time()))
    assert d['silent_profiles'] == ['b'] and d['uncovered_profiles'] == [] and d['change_pct'] == -50
    c.ok('s', noon(1), usage(1000))
    c.write()
    d = summary.diff_metrics(base, summary.digest_metrics(home, None, 2, time.time()))
    assert d['uncovered_profiles'] == ['c'] and d['change_pct'] is None


def test_baseline_diff_with_a_partly_covered_first_day_gives_no_change(tmp_path):
    from tokenscope import summary

    home = tmp_path / 'h'
    a = Ledger(home)
    a.ok('s', noon(3), usage(1000))  # the ledger starts in the middle of the first baseline day
    a.ok('s', noon(2), usage(1000)), a.ok('s', noon(1), usage(1000))
    a.write()
    base = summary.digest_metrics(home, None, 2, noon(1))
    d = summary.diff_metrics(base, summary.digest_metrics(home, None, 2, time.time()))
    assert d['uncovered_profiles'] == ['default'] and d['change_pct'] is None


# ---- 8. outcomes outside the known set are still attempts -----------------------------------------------------------

def test_an_unknown_outcome_reaches_totals_and_is_left_out_of_answers(tmp_path, capsys):
    import sqlite3
    from contextlib import closing

    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(1000)), led.ok('s', t + 5, usage(500))
    led.write()
    with closing(sqlite3.connect(led.path)) as db, db:
        db.execute("UPDATE requests SET outcome = 'weird' WHERE input_tokens = 500")
    assert cli(capsys, 'models', '--home', home, '--json')['weighted'] == 1500
    assert cli(capsys, 'today', '--home', home, '--json')['weighted'] == 1500
    assert cli(capsys, 'projects', '--home', home, '--json')['total']['calls'] == 2
    assert cli(capsys, '--db', led.path, 'diagnose')['weighted_units']['total'] == 1500
    p = cli(capsys, 'profile', '--home', home, '--json')
    assert (p['calls'], p['failed_calls_left_out'], p['other_attempts_left_out']) == (1, 0, 1)
    lat = cli(capsys, 'latency', '--home', home, '--json')['total']
    assert (lat['calls'], lat['other_attempts']) == (1, 1)
    o = cli(capsys, 'optimise', '--home', home, '--json')['coverage']
    assert (o['failed_calls_recorded'], o['other_attempts_left_out']) == (0, 1)
    from tokenscope import webdash

    assert webdash.source_list(home)[0]['calls'] == 2


# ---- membership never depends on reported usage ---------------------------------------------------------------------

def test_optimise_counts_tied_tasks_whose_calls_reported_no_usage(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s1', t, None), led.ok('s2', t + 1, None)
    led.write()
    store = home / 'tokenscope' / 'outcomes.jsonl'
    store.write_text(''.join(json.dumps(dict(schema='tokenscope.outcome.v1', id=f't{i}', session_id=f's{i}', passed=i == 1,
                                             recorded_at=t)) + '\n' for i in (1, 2)), encoding='utf-8')
    d = cli(capsys, 'optimise', '--home', home, '--json')
    assert d['coverage']['outcomes']['joined'] == 2
    v = d['usage_context']['verified']
    assert v['joined_tasks'] == 2 and v['weighted_per_verified_success'] is None


def test_optimise_counts_a_call_shared_by_two_tasks_once(tmp_path, capsys):
    """15 sessions of 1,000 units, two tasks each (one accepted): 15,000 units / 15 accepted = 1,000, not 2,000. One
    more task has no calls and is named, and two are tied only by time."""
    home, t = tmp_path / 'h', time.time() - 6000
    led = Ledger(home)
    for i in range(15):
        led.ok(f's{i}', t + i * 100, usage(1000))
    led.ok('late', t + 3000, usage(500))
    led.write()
    tasks = [dict(id=f't{i}', session_id=f's{i // 2}', passed=bool(i % 2)) for i in range(30)]
    tasks += [dict(id='lost', session_id='nowhere', passed=False),
              dict(id='w1', started_at=t + 2999, ended_at=t + 3001, passed=False),
              dict(id='w2', started_at=t + 2999, ended_at=t + 3001, passed=False)]
    (home / 'tokenscope' / 'outcomes.jsonl').write_text(
        ''.join(json.dumps(dict(x, schema='tokenscope.outcome.v1', recorded_at=t)) + '\n' for x in tasks), encoding='utf-8')
    v = cli(capsys, 'optimise', '--home', home, '--json')['usage_context']['verified']
    assert (v['joined_tasks'], v['unjoined_tasks'], v['inferred_tasks']) == (32, 1, 2)
    assert v['weighted_per_verified_success'] == round((15 * 1000 + 500) / 15, 1)
