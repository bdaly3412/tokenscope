"""What a report prints, against the rows it was made from: small shares, missing usage, quiet windows, partial days."""
import json
import time

import pytest

from test_v2 import call
from tokenscope import breakdown, dashboard_data, measure, summary
from tokenscope.cli import main

DAY = 86400


def said(capsys, *args):
    capsys.readouterr()
    assert main([str(a) for a in args]) == 0
    return capsys.readouterr().out


# --- a share is 0% or 100% only when it is ------------------------------------------------------------------------

@pytest.mark.parametrize('share, places, text', [
    (None, 0, 'unknown'), (0, 0, '0%'), (1, 0, '100%'), (0.001, 0, '<1%'), (0.996, 0, '>99%'), (0.61, 0, '61%'),
    (0.0001, 1, '<0.1%'), (0.9999, 1, '>99.9%'), (0.25, 1, '25.0%'), (0.0, 1, '0.0%'), (-0.0001, 0, '0%'), (-0.005, 1, '-0.5%')])
def test_share_text(share, places, text):
    assert measure.share_text(share, places) == text


def test_a_model_that_was_used_never_reads_0_percent(tmp_path, capsys):
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    for i in range(3):
        call(db, i, 's', now - 100 + i, now - 99 + i, 100_000, model='big', read=100)
    call(db, 9, 't', now - 60, now - 59, 100, out=0, model='tiny')
    today = said(capsys, 'today', '--home', tmp_path)
    assert 'big >99%, tiny <1%' in today and 'big 100%' not in today and '0%,' not in today
    models = said(capsys, 'models', '--home', tmp_path)
    assert '(<0.1%)' in models and '(>99.9%)' in models and 'cache-read <1%' in models
    d = json.loads(said(capsys, 'today', '--home', tmp_path, '--json'))
    assert [m for m, _ in d['by_model']] == ['big', 'tiny'] and all(0 < v < 100 for _, v in d['by_model'])
    page = dashboard_data.overview(tmp_path, days=1, now=now)['today']['by_model']
    assert all(0 < v < 100 for _, v in page) and sum(v for _, v in page) == 100


def test_the_only_model_still_reads_100_percent():
    assert summary._shares({'m': 0.1 + 0.2}, 3) == [('m', 100)] and summary._shares({}, 3) == []
    d = breakdown.models_report([], {})
    assert d['models'] == [] and 'models' in breakdown.render_models(d)


# --- calls that reported a part of their usage ---------------------------------------------------------------------

def partly(tmp_path):
    """One whole call, one without its cache split and one without its output, in two projects."""
    import sqlite3
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    call(db, 1, 'a', now - 100, now - 99, 1000, out=100, model='m')
    call(db, 2, 'a', now - 90, now - 89, 1000, out=100, model='m')
    call(db, 3, 'b', now - 80, now - 79, 50_000, out=100, model='m')
    with sqlite3.connect(db) as c:
        c.execute('UPDATE requests SET cache_write_tokens = NULL WHERE started_at = ?', (now - 90,))
        c.execute('UPDATE requests SET output_tokens = NULL WHERE started_at = ?', (now - 80,))
        assert c.execute('SELECT count(*) FROM requests WHERE cache_write_tokens IS NULL OR output_tokens IS NULL').fetchone() == (2,)
    with sqlite3.connect(tmp_path / 'state.db') as c:
        c.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        c.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [(s, 'm', f'/w/{s}', f'/w/{s}', None) for s in 'ab'])
    return tmp_path


def test_every_report_gives_the_same_least_for_the_same_calls(tmp_path, capsys):
    home = partly(tmp_path)
    for name in ('models', 'today', 'week'):
        assert 'at least 53,000 weighted units' in said(capsys, name, '--home', home), name
    windows = said(capsys, 'windows', '--home', home, '--limit-5h', 100_000)
    assert '5h used at least 53,000 (2 calls with unknown usage) limit 100000 pct at least 53.0%' in windows
    projects = said(capsys, 'projects', '--home', home)
    a, b = (next(x for x in projects.splitlines() if x.startswith(p + ' ')) for p in 'ab')
    assert 'between 3,000 and 3,250' in a and 'at least 50,000' in b


def test_calls_without_a_cache_split_are_not_unknown_where_a_limit_is_known(tmp_path, capsys):
    import sqlite3
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    call(db, 1, 'a', now - 100, now - 99, 1000, out=100, model='m')
    with sqlite3.connect(db) as c:
        c.execute('UPDATE requests SET cache_write_tokens = NULL')
    assert 'between 1,500 and 1,750 weighted units' in said(capsys, 'today', '--home', tmp_path)
    text = said(capsys, 'windows', '--home', tmp_path, '--limit-5h', 1000)
    assert 'used between 1,500 and 1,750 (1 calls with unknown usage) limit 1000 pct at least 150.0%' in text


# --- a window without calls, and calls that are left out ------------------------------------------------------------

def test_no_calls_is_0_units_in_models_as_in_today(tmp_path, capsys):
    now = time.time()
    call(tmp_path / 'tokenscope' / 'ledger.sqlite3', 1, 's', now - 5 * DAY, now - 5 * DAY + 1, 1000, model='m')
    for name in (['models', '--days', 1], ['today']):
        assert '0 calls, 0 weighted units' in said(capsys, *name, '--home', tmp_path), name
    d = json.loads(said(capsys, 'models', '--days', 1, '--home', tmp_path, '--json'))
    assert (d['calls'], d['weighted'], d['weighted_bounds']) == (0, 0, [0, 0])
    w = json.loads(said(capsys, 'whatif', '--days', 1, '--home', tmp_path, '--json'))
    assert w['baseline']['total'] == 0 and {p['total'] for p in w['policies'] if p['policy'].startswith('compress')} == {0}


def one_m(rows, meta):
    from tokenscope import whatif
    d = whatif.whatif(rows, [], meta, 14)
    return d['one_m_below_160k'], whatif.render(d)


def test_whatif_does_not_say_0_units_for_1m_sessions_it_left_out():
    from test_whatif import mk
    big, small = {'s': dict(model='m[1m]')}, {'s': dict(model='m')}
    blind = dict(mk(1, 10, 1000, 0, 0), output_tokens=None)
    found, text = one_m([mk(0, 0, 1000, 0, 0), blind], big)
    assert found == {'by_profile': {'p': None}, 'total': None}
    assert '1M-variant sessions with no call of 160K or more in this period: unknown' in text
    # neither a session on the standard model nor one that passed 160K can be a candidate
    assert one_m([mk(0, 0, 1000, 0, 0), blind], small)[0]['total'] == 0
    assert one_m([mk(0, 0, 200_000, 0, 0), blind], big)[0]['total'] == 0


def test_whatif_says_which_attempts_it_leaves_out(tmp_path, capsys):
    import sqlite3
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    for i in range(3):
        call(db, i, 's', now - 100 + i, now - 99 + i, 1000, model='m')
    with sqlite3.connect(db) as c:
        c.execute("UPDATE requests SET outcome = 'failed' WHERE started_at = ?", (now - 98,))
    assert 'answered calls only: 1 failed attempts left out' in said(capsys, 'whatif', '--home', tmp_path)
    d = json.loads(said(capsys, 'whatif', '--home', tmp_path, '--json'))
    assert (d['failed_calls_left_out'], d['other_attempts_left_out']) == (1, 0) and d['baseline']['total'] == 2100


def test_cache_sim_names_the_calls_whose_messages_it_did_not_read(tmp_path, capsys):
    now = time.time()
    call(tmp_path / 'tokenscope' / 'agents' / 'codex' / 'tokenscope' / 'ledger.sqlite3', 1, 's', now - 100, now - 99, 1000, model='m')
    d = json.loads(said(capsys, 'cache-sim', '--home', tmp_path, '--json'))
    assert d['turns'] == 0 and d['calls_not_read'] == {'agent:codex': 1}
    assert "not read: 1 main calls of agent:codex. Only messages in Hermes' state.db are read" in said(capsys, 'cache-sim', '--home', tmp_path)


def test_a_change_that_rounds_to_nothing_has_no_minus_sign():
    from tokenscope import counterfactual, route_recommend, whatif
    d = whatif.whatif([], [], {}, 14)
    d['baseline'] = dict(by_profile={'p': 1_000_000}, total=1_000_000)
    d['policies'] = [dict(policy='compress at 60K', by_profile={'p': -9}, total=-9)]
    d['one_m_below_160k'] = dict(by_profile={'p': 9}, total=9)
    d['base_prompt'] = {'p': dict(sessions=1, median_base=1, delta={str(x): -9 for x in whatif.BASE_CUTS})}
    text = whatif.render(d)
    assert '-0.0' not in text and '(<0.1% of total' in text
    assert route_recommend._cell(-0.04) == '+0.0%' and counterfactual._p(0.9999) == '>99.9%'


# --- a day that is not over ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('hour', [0.5, 6, 23.9])
def test_steady_use_is_no_change_in_trend_whatever_the_time_of_day(hour):
    """Today is part of the last 7 days and is not over: the 7 days before are read to the same time of day."""
    from test_whatif import mk
    now = 20_000 * DAY + hour * 3600
    rows = [dict(mk(i, t - 1_000_000.0, 1000, 0, 0), reasoning_tokens=0) for i, t in enumerate(range(19_980 * DAY + 900, int(now), 1800))]
    d = breakdown.trend_report(rows, {}, 14, now, covered_from=0)
    assert d['change_pct'] == 0 and d['change_pct_bounds'] == [0, 0]
    assert 'last 7d vs previous 7d to the same time of day +0%' in breakdown.render_trend(d)
    assert sum(b['calls'] for b in d['buckets']) == sum(r['started_at'] >= 19_987 * DAY for r in rows)  # the days shown stay whole


@pytest.mark.parametrize('median, words', [(0, 'baseline is zero (median 0,'), (1000, 'baseline is too small to compare with (median 1,000,')])
def test_anomalies_does_not_call_a_baseline_of_1000_tokens_about_zero(median, words):
    from tokenscope import anomalies
    m = anomalies._metric(90_000, (90_000, 90_000), [(median, median)] * 29, 3.5, 7, floor=anomalies.FLOORS['peak_prompt_tokens'], log=True)
    assert m['state'] == 'new_activity' and words in anomalies._line('session a', 'peak_prompt_tokens', m)


def test_no_winner_is_named_between_two_level_models_or_projects(tmp_path, capsys):
    import sqlite3
    db, now = tmp_path / 'tokenscope' / 'ledger.sqlite3', time.time()
    for i in range(20):
        call(db, i, 'ab'[i % 2], now - 1000 + i, now - 999 + i, 20_000, model='xy'[i % 2])
    with sqlite3.connect(tmp_path / 'state.db') as c:
        c.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        c.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [(s, m, f'/w/{s}', f'/w/{s}', None) for s, m in ('ax', 'by')])
    first = lambda *shares: summary.first_action(dict(waste=[], by_model=list(shares)))
    assert first(('x', 50), ('y', 50)).startswith('x and y are level at 50% of weighted use each')
    assert first(('x', 52), ('y', 48)).startswith('x is 52% of weighted use')
    optimise = said(capsys, 'optimise', '--home', tmp_path)
    assert 'largest project a' not in optimise and 'largest project: none, several are level at 50.0%' in optimise
    call(db, 99, 'a', now - 10, now - 9, 20_000, model='x')
    assert 'largest project a: 52.4%' in said(capsys, 'optimise', '--home', tmp_path)
