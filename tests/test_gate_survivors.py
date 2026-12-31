"""`check`: what turns a rule into ok, breach or unknown at its edges, and what it says. Each test failed against a planted
fault that the other tests let through."""
import json
import sqlite3
from contextlib import closing

import pytest
from test_gate import NOW, by_rule, call, check, make_home, nousage

from tokenscope import gate


def rules(home, only=None, now=NOW, behind=(), **limits):
    return {(r['rule'], r['route']): r for r in gate.evaluate(home, only, dict(limits), now, behind=behind)}


def tool_result(home, chars, ts=NOW - 100):
    """One tool result of `chars` characters with an assistant turn after it that never mentions it."""
    with closing(sqlite3.connect(home / 'state.db')) as c, c:
        c.execute('INSERT INTO messages (session_id, role, content, tool_call_id, tool_name, timestamp) VALUES (?,?,?,?,?,?)',
                  ('s1', 'tool', 'x' * chars, 'c1', 'terminal', ts))
        c.execute('INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)', ('s1', 'assistant', 'done', ts + 1))


def test_an_oversized_tool_result_counts_once_against_the_waste_budget(tmp_path):
    home = make_home(tmp_path)
    tool_result(home, 90_000)  # 22,500 tokens; the heuristic about results nothing refers to does not count it again
    for limit, status in ((22_500, 'ok'), (22_499, 'breach')):
        rule, = rules(home, max_waste_tokens_per_day=limit).values()
        assert (rule['observed'], rule['status']) == (22_500, status)


def test_a_call_dated_later_than_now_is_in_no_budget_window(tmp_path):
    home = make_home(tmp_path)
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 7, 'later', NOW + 3600, 50_000, write=40_000)
    got = rules(home, max_weighted_day=10**9, max_cache_rebuilds_per_day=1)
    assert (got['cache_rebuilds_per_day', None]['observed'], got['cache_rebuilds_per_day', None]['status']) == (1, 'ok')


def test_rebuilds_at_the_limit_are_not_ok_while_a_call_may_be_one_more(tmp_path, capsys):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 0, 's', NOW - 8 * 86400, 100)
    call(db, 1, 's', NOW - 200, 50_000, write=40_000)
    nousage(db, 2, 's', NOW - 100)
    code, data, _ = check(capsys, home, '--max-rebuilds-per-day', '1', '--strict')
    r = data['rules'][0]
    assert (code, r['status'], r['observed']) == (4, 'unknown', None) and '1 of 2 calls' in r['reason']


def test_a_note_says_how_many_calls_were_left_out_of_the_observed_total(tmp_path):
    home = make_home(tmp_path)
    nousage(home / 'tokenscope' / 'ledger.sqlite3', 7, 's1', NOW - 100)
    got = rules(home, max_weighted_day=1, max_cache_rebuilds_per_day=0)
    assert '(1 rows with unknown usage not counted)' in got['weighted_day', None]['reason']
    assert '(1 calls without cache_write_tokens not counted)' in got['cache_rebuilds_per_day', None]['reason']
    clean = rules(make_home(tmp_path / 'b'), max_weighted_day=1, max_cache_rebuilds_per_day=0)
    assert not any('not counted' in r['reason'] for r in clean.values())


def test_a_route_without_calls_is_named(tmp_path):
    home = make_home(tmp_path)
    got = rules(home, routes={'ghost': {'max_weighted_day': 5}}, max_weighted_day=10**9)
    assert got['weighted_day', 'ghost']['reason'] == 'no ledger rows for route ghost in the last 7 days'
    empty = rules(tmp_path / 'none', max_weighted_day=5, max_cache_rebuilds_per_day=1, max_waste_tokens_per_day=1)
    assert {r['reason'] for r in empty.values()} == {'no ledger rows in the last 7 days'}


def undate(home, session):
    with closing(sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3')) as c, c:
        c.execute('UPDATE requests SET started_at = ? WHERE session_id = ?', (NOW + 9 * 86400, session))


def test_a_call_without_a_usable_start_time_only_doubts_its_own_route(tmp_path):
    home = make_home(tmp_path)
    call(home / 'tokenscope' / 'ledger.sqlite3', 8, 'u', NOW, 1_000_000, provider='other')
    undate(home, 'u')
    got = rules(home, routes={'p': {'max_weighted_day': 500_000}, 'other': {'max_weighted_day': 500_000}})
    assert got['weighted_day', 'p']['status'] == 'ok' and got['weighted_day', 'other']['status'] == 'unknown'


def test_a_call_that_names_no_provider_belongs_to_the_route_unknown(tmp_path):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 0, 's', NOW - 8 * 86400, 100, provider=None)
    call(db, 1, 's', NOW - 100, 1000, provider=None)
    call(db, 8, 'u', NOW, 1_000_000, provider=None)
    undate(home, 'u')
    rule, = rules(home, routes={'unknown': {'max_weighted_day': 500_000}}).values()
    assert rule['status'] == 'unknown' and rule['observed'] == 1050 and '1 call without a usable start time' in rule['reason']


@pytest.mark.parametrize('limit', [1, 10**9])
def test_the_newest_usage_missing_takes_every_answer_but_a_breach_and_its_bounds(tmp_path, limit):
    home = make_home(tmp_path)
    nousage(home / 'tokenscope' / 'ledger.sqlite3', 7, 's1', NOW - 100)
    rule, = rules(home, behind=[{'label': 'Codex'}], max_weighted_day=limit).values()
    if limit == 1:
        assert rule['status'] == 'breach' and rule['state'] == 'breach'
    else:
        assert (rule['status'], rule['state']) == ('unknown', 'measurement_unavailable')
        assert 'the newest usage of Codex is missing' in rule['reason']
        assert 'observed_max' not in rule or rule['observed_max'] is None
        assert rule.get('headroom_per_unknown_call') is None


def test_an_unreadable_ledger_leaves_no_upper_bound(tmp_path):
    home = make_home(tmp_path)
    bad = home / 'profiles' / 'bad' / 'tokenscope'
    bad.mkdir(parents=True)
    (bad / 'ledger.sqlite3').write_bytes(b'not a database' * 100)
    rule, = rules(home, max_weighted_day=10**9).values()
    assert (rule['status'], rule['observed_max']) == ('unknown', None)


def test_context_is_judged_on_a_reading_exactly_as_old_as_allowed(tmp_path):
    call(tmp_path / 'tokenscope' / 'ledger.sqlite3', 1, 's', NOW - 2 * 3600, 5000)
    for hours, status in ((2, 'ok'), (1.99, 'unknown')):
        rule = gate.context_rule(tmp_path, None, 50, NOW, hours)
        assert rule['status'] == status


def test_text_output_names_the_route(tmp_path, capsys):
    home = make_home(tmp_path)
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps({'routes': {'p': {'max_weighted_week': 10**9}}}))
    from tokenscope.cli import main
    assert main(['check', '--home', str(home)]) == 0
    assert 'weighted_week [p]' in capsys.readouterr().out


def test_hermes_and_agent_tool_output_that_was_not_read_are_each_named(tmp_path, capsys):
    home = make_home(tmp_path)
    call(home / 'profiles' / 'b' / 'tokenscope' / 'ledger.sqlite3', 8, 'k', NOW - 100, 500)
    rule, = rules(home, max_waste_tokens_per_day=10**9).values()
    assert rule['reason'].startswith('no readable state.db with the tool results of b')
    assert 'was not all read' not in rule['reason'] and 'images' not in rule['reason']
    assert by_rule({'rules': [rule]})['waste_tokens_per_day', None]['observed'] is None
