import json
import sqlite3
import time
from contextlib import closing

import pytest

from tokenscope import core, gate, history
from tokenscope.cli import main
from tokenscope.core import record

NOW = time.time()


def call(db, n, sid, start, inp, write=0, **extra):
    usage = {'input_tokens': inp - write, 'cache_read_tokens': 0, 'cache_write_tokens': write, 'output_tokens': 10,
             'prompt_tokens': inp}
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start,
                                           'ended_at': start + 1, 'usage': usage, 'provider': extra.pop('provider', 'p'),
                                           **extra})


def state_db(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / 'state.db')) as c, c:
        c.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id, role, content, tool_call_id, tool_calls, '
                  'tool_name, timestamp)')


def make_home(tmp_path, rows=True, covered=True, now=None):
    now = NOW if now is None else now
    home = tmp_path / 'hermes'
    (home / 'tokenscope').mkdir(parents=True)
    if rows:
        state_db(home)
        db = home / 'tokenscope' / 'ledger.sqlite3'
        call(db, 1, 's1', now - 600, 41_000, write=40_000)  # one rebuild, big context
        call(db, 2, 's1', now - 500, 80_000)
        call(db, 3, 's2', now - 400, 100, provider='other')
        if covered:  # recorded for longer than any window
            call(db, 0, 's0', now - 8 * 86400, 100)
    return home


def check(capsys, home, *args):
    code = main(['check', '--home', str(home), '--json', *args])
    cap = capsys.readouterr()
    return code, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def by_rule(data):
    return {(r['rule'], r['route']): r for r in data['rules']}


def test_ok_and_breach_exit_codes(tmp_path, capsys):
    home = make_home(tmp_path)
    code, data, _ = check(capsys, home, '--max-5h', '100000000', '--max-day', '100000000', '--max-week', '100000000',
                          '--max-context-pct', '100', '--max-rebuilds-per-day', '5', '--max-waste-per-day', '100000')
    assert code == 0 and data['counts'] == {'ok': 6, 'breach': 0, 'unknown': 0} and data['exit_code'] == 0
    code, data, _ = check(capsys, home, '--max-5h', '1', '--max-rebuilds-per-day', '0')
    rules = by_rule(data)
    assert code == 1 and rules['weighted_5h', None]['status'] == 'breach' and rules['weighted_5h', None]['observed'] > 1
    assert rules['cache_rebuilds_per_day', None]['observed'] == 1 and rules['cache_rebuilds_per_day', None]['status'] == 'breach'
    assert '>' in rules['weighted_5h', None]['reason']


def test_unknown_is_reported_and_strict_exits_4(tmp_path, capsys):
    home = make_home(tmp_path, rows=False)  # no ledger at all
    code, data, _ = check(capsys, home, '--max-5h', '10', '--max-context-pct', '50')
    assert code == 0 and data['counts']['unknown'] == 2 and all(r['observed'] is None for r in data['rules'])
    code, data, _ = check(capsys, home, '--max-5h', '10', '--strict')
    assert code == 4 and data['strict'] is True
    home = make_home(tmp_path / 'b')
    code, data, _ = check(capsys, home, '--max-day', '100000000', '--strict')
    assert code == 0  # strict only matters for unknown
    # a breach wins over unknown
    code, _, _ = check(capsys, make_home(tmp_path / 'c'), '--max-5h', '1', '--strict')
    assert code == 1


@pytest.mark.parametrize('at', [None, NOW + 3 * 86400], ids=['undated', 'dated later than now'])
def test_ok_allows_for_calls_that_may_belong_to_the_window(tmp_path, capsys, at):
    home = make_home(tmp_path)
    used = check(capsys, home, '--max-day', '9e9')[1]['rules'][0]['observed_max']
    call(home / 'tokenscope' / 'ledger.sqlite3', 9, 's9', NOW, 100_000, provider='other')
    with closing(sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3')) as c, c:
        c.execute("UPDATE requests SET started_at = ? WHERE session_id = 's9'", (at,))
    most = used + 100_000 + 50
    for limit, status, exits in ((most, 'ok', 0), (most - 1, 'unknown', 4), (1, 'breach', 1)):
        code, d, _ = check(capsys, home, '--strict', '--max-day', str(limit))
        [rule] = d['rules']
        assert (code, rule['status'], rule['observed_max']) == (exits, status, most), limit
        assert ('1 call without a usable start time may belong to this window' in rule['reason']) == (status == 'unknown')


def test_route_budgets_and_unknown_route(tmp_path, capsys):
    home = make_home(tmp_path)
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps(
        {'routes': {'other': {'max_weighted_week': 1_000_000}, 'p': {'max_weighted_5h': 1}, 'ghost': {'max_weighted_day': 5}}}))
    code, data, _ = check(capsys, home, '--strict')
    rules = by_rule(data)
    assert code == 1
    assert rules['weighted_week', 'other']['status'] == 'ok' and rules['weighted_5h', 'p']['status'] == 'breach'
    assert rules['weighted_day', 'ghost']['status'] == 'unknown'


def test_flags_override_file_and_file_alone_works(tmp_path, capsys):
    home = make_home(tmp_path)
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps({'max_weighted_5h': 1, 'max_context_pct': 100}))
    code, data, _ = check(capsys, home)
    assert code == 1 and by_rule(data)['weighted_5h', None]['limit'] == 1
    code, data, _ = check(capsys, home, '--max-5h', '100000000')
    assert code == 0 and by_rule(data)['weighted_5h', None]['limit'] == 100000000
    assert by_rule(data)['context_pct', None]['limit'] == 100


@pytest.mark.parametrize('content', ['{', '[]', '{"max_weighted_5h": -1}', '{"max_weighted_5h": "9"}',
                                     '{"max_weighted_5h": true}', '{"max_weighted_5h": 1e999}', '{"typo": 1}',
                                     '{"routes": []}', '{"routes": {"p": {}}}', '{"routes": {"p": {"max_context_pct": 1}}}',
                                     '{"routes": {"p": {"max_weighted_5h": -2}}}'])
def test_invalid_budgets_json_exits_3(tmp_path, capsys, content):
    home = make_home(tmp_path)
    (home / 'tokenscope' / 'budgets.json').write_text(content)
    code, data, err = check(capsys, home, '--max-day', '5')
    assert code == 3 and data is None and 'config error' in err


def test_budgets_that_evaluate_no_rule_exit_3(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(gate, 'evaluate', lambda *a, **k: [])
    code, data, err = check(capsys, make_home(tmp_path), '--max-day', '5')
    assert code == 3 and data is None and 'no rule to evaluate' in err


def test_bad_flag_and_no_budgets_exit_3_and_file_untouched(tmp_path, capsys):
    home = make_home(tmp_path)
    assert check(capsys, home, '--max-5h', 'abc')[0] == 3
    assert check(capsys, home, '--max-5h', '-1')[0] == 3
    code, _, err = check(capsys, home)
    assert code == 3 and 'no budgets' in err
    assert not (home / 'tokenscope' / 'budgets.json').exists()


def test_quiet_day_is_zero_not_unknown_and_missing_cache_field_is_unknown(tmp_path, capsys):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOW - 3 * 86400, 100, write=40_000)  # only an old row
    code, data, _ = check(capsys, home, '--max-rebuilds-per-day', '1', '--max-day', '10')
    rules = by_rule(data)
    assert code == 0 and rules['cache_rebuilds_per_day', None]['observed'] == 0 and rules['weighted_day', None]['observed'] == 0
    call(db, 2, 's', NOW - 60, 100)
    with sqlite3.connect(db) as c:
        c.execute('UPDATE requests SET cache_write_tokens = NULL WHERE started_at > ?', (NOW - 100,))
    code, data, _ = check(capsys, home, '--max-rebuilds-per-day', '1', '--strict')
    assert code == 4 and by_rule(data)['cache_rebuilds_per_day', None]['status'] == 'unknown'


def test_text_output_and_pilot_check_unharmed(tmp_path, capsys):
    home = make_home(tmp_path)
    assert main(['check', '--home', str(home), '--max-5h', '1']) == 1
    out = capsys.readouterr().out
    assert 'BREACH' in out and 'proxy, not billing' in out and 'exit 1' in out
    with pytest.raises(SystemExit):  # pilot-check still parses its own required args
        main(['pilot-check'])


def nousage(db, n, sid, start):
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start,
                                           'ended_at': start + 1, 'provider': 'p'})


def test_flag_limits_stay_integers(tmp_path, capsys):
    rule = by_rule(check(capsys, make_home(tmp_path), '--max-day', '5')[1])['weighted_day', None]
    assert rule['limit'] == 5 and isinstance(rule['limit'], int) and 'limit 5' in rule['reason']
    assert by_rule(check(capsys, make_home(tmp_path / 'b'), '--max-day', '5.5')[1])['weighted_day', None]['limit'] == 5.5


def test_unknown_usage_rows_are_not_zero(tmp_path, capsys):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    nousage(db, 1, 's', NOW - 60)
    code, data, _ = check(capsys, home, '--max-day', '10', '--strict')
    r = by_rule(data)['weighted_day', None]
    assert code == 4 and r['status'] == 'unknown' and r['observed'] is None
    call(db, 2, 's', NOW - 100, 100)
    r = by_rule(check(capsys, home, '--max-day', '100000')[1])['weighted_day', None]
    assert r['status'] == 'unknown' and r['observed'] == 150 and r['observed_max'] is None
    assert '1 calls reported no usage' in r['reason'] and r['headroom_per_unknown_call'] == 99_850


def test_partial_cache_field_is_unknown_unless_known_rows_breach(tmp_path, capsys):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOW - 200, 100, write=40_000)
    nousage(db, 2, 's', NOW - 100)
    r = by_rule(check(capsys, home, '--max-rebuilds-per-day', '5')[1])['cache_rebuilds_per_day', None]
    assert r['status'] == 'unknown' and '1 of 2 calls' in r['reason']
    r = by_rule(check(capsys, home, '--max-rebuilds-per-day', '0')[1])['cache_rebuilds_per_day', None]
    assert r['status'] == 'breach' and r['observed'] == 1


def test_stale_context_is_unknown(tmp_path, capsys):
    home = tmp_path / 'hermes'
    call(home / 'tokenscope' / 'ledger.sqlite3', 1, 's', NOW - 2 * 86400, 5000)
    r = by_rule(check(capsys, home, '--max-context-pct', '50')[1])['context_pct', None]
    assert r['status'] == 'unknown' and 'older than 6h' in r['reason']
    r = by_rule(check(capsys, home, '--max-context-pct', '50', '--context-max-age-hours', '100')[1])['context_pct', None]
    assert r['status'] == 'ok'


def test_check_profile_limits_the_rows(tmp_path, capsys):
    home = make_home(tmp_path)
    call(home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3', 9, 'k', NOW - 100, 500)
    r = by_rule(check(capsys, home, '--max-day', '1000000', '--profile', 'coder')[1])['weighted_day', None]
    assert r['observed'] == 500 + 10 * 5
    assert by_rule(check(capsys, home, '--max-day', '1000000')[1])['weighted_day', None]['observed'] > r['observed']


# --- strict needs proof (#129) -----------------------------------------------------------------------------------

def test_strict_does_not_pass_a_window_it_barely_recorded(tmp_path, capsys):
    # 10 minutes of history, timed from now: NOW is set at collection, and covered_hours follows the real clock
    home = make_home(tmp_path, covered=False, now=time.time())
    code, data, _ = check(capsys, home, '--max-week', '100000000', '--strict')
    r = by_rule(data)['weighted_week', None]
    assert code == 4 and (r['status'], r['state'], r['covered_hours']) == ('unknown', 'insufficient_coverage', 0.2)
    assert 'of 168 hours' in r['reason'] and r['observed'] > 0 and r['observed_max'] is None
    assert check(capsys, home, '--max-week', '100000000')[0] == 0  # reported, but only strict fails on it
    code, data, _ = check(capsys, home, '--max-week', '1', '--strict')  # the missing part can only add use
    assert code == 1 and data['rules'][0]['state'] == 'breach'


@pytest.mark.parametrize('expired_only', (True, False))
def test_strict_passes_a_week_whose_older_calls_expired(tmp_path, capsys, expired_only):
    # Hermes calls are kept for 7 days, so the first one left is always younger than the week that is checked
    now = time.time()
    home = make_home(tmp_path, covered=False, now=now)
    ledger = home / 'tokenscope' / 'ledger.sqlite3'
    call(ledger, 0, 's0', now - 8 * 86400, 100)
    call(ledger, 8, 's8', now - 3 * 86400, 100)
    history.update(home)
    with closing(core.connect_writer(ledger)) as db:
        db.execute('UPDATE request_receipts SET retain_until = ? WHERE event_id = (SELECT event_id FROM requests ORDER BY started_at LIMIT 1)',
                   (now - 1,))
        db.commit()
        while core.maintain(db, ledger, core.max_ledger_bytes()):
            pass
        if not expired_only:  # a call of the week itself is gone
            db.execute('DELETE FROM requests WHERE session_id = ?', ('s8',))
            db.commit()
        assert db.execute('SELECT count(*) FROM requests').fetchone()[0] == 4 - (not expired_only)
    code, data, _ = check(capsys, home, '--max-week', '100000000', '--strict')
    assert (code, data['rules'][0]['state']) == ((0, 'compliant') if expired_only else (4, 'insufficient_coverage'))


def test_strict_needs_every_profile_recorded(tmp_path, capsys):
    home = make_home(tmp_path)
    call(home / 'profiles' / 'new' / 'tokenscope' / 'ledger.sqlite3', 9, 'k', NOW - 100, 500)
    code, data, _ = check(capsys, home, '--max-day', '100000000', '--strict')
    r = data['rules'][0]
    assert code == 4 and r['state'] == 'insufficient_coverage' and r['partly_recorded_profiles'] == ['new']
    code, data, _ = check(capsys, home, '--max-day', '100000000', '--strict', '--profile', 'default')
    assert code == 0 and data['rules'][0]['state'] == 'compliant'


def test_waste_without_tool_results_to_read_is_not_zero(tmp_path, capsys):
    home = make_home(tmp_path)
    waste = ('--max-waste-per-day', '100000', '--strict')
    code, data, _ = check(capsys, home, *waste)
    assert code == 0 and data['rules'][0]['observed'] == 0 and data['rules'][0]['state'] == 'compliant'
    (home / 'state.db').unlink()
    code, data, _ = check(capsys, home, *waste)
    r = data['rules'][0]
    assert code == 4 and (r['status'], r['state'], r['observed']) == ('unknown', 'measurement_unavailable', None)
    assert 'state.db' in r['reason'] and 'default' in r['reason']
    (home / 'state.db').write_bytes(b'not a database' * 100)
    assert check(capsys, home, *waste)[0] == 4
    # one readable state.db does not speak for a profile without one
    (home / 'state.db').unlink()
    state_db(home)
    db = home / 'profiles' / 'b' / 'tokenscope' / 'ledger.sqlite3'
    call(db, 8, 'k', NOW - 8 * 86400, 500), call(db, 9, 'k', NOW - 100, 500)
    code, data, _ = check(capsys, home, *waste)
    assert code == 4 and 'tool results of b' in data['rules'][0]['reason']


def test_waste_already_over_the_limit_breaches_without_state_db(tmp_path, capsys):
    home = tmp_path / 'hermes'
    db = home / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOW - 8000, 100)
    call(db, 2, 's', NOW - 100, 50_000, write=40_000)  # rebuilt after an idle gap
    code, data, _ = check(capsys, home, '--max-waste-per-day', '100', '--strict')
    assert code == 1 and data['rules'][0]['state'] == 'breach' and data['rules'][0]['observed'] == 40_000


def test_an_unreadable_ledger_is_named_also_when_coverage_is_short(tmp_path, capsys):
    home = make_home(tmp_path, covered=False)
    bad = home / 'profiles' / 'bad' / 'tokenscope'
    bad.mkdir(parents=True)
    (bad / 'ledger.sqlite3').write_bytes(b'not a database' * 100)
    code, data, _ = check(capsys, home, '--max-week', '100000000', '--strict')
    r = data['rules'][0]
    assert code == 4 and r['state'] == 'measurement_unavailable'
    assert 'bad could not be read' in r['reason'] and 'of 168 hours' in r['reason']


# --- where a limit and a window end -------------------------------------------------------------------------------

NOON = float(int(NOW))


def judged(home, only=None, **limits):
    return {(r['rule'], r['route']): r for r in gate.evaluate(home, only, limits, NOON)}


@pytest.mark.parametrize('name, hours', [('5h', 5), ('day', 24), ('week', 168)])
def test_a_window_is_as_long_as_its_name_and_a_total_at_the_limit_is_within_it(tmp_path, monkeypatch, name, hours):
    monkeypatch.setattr(time, 'time', lambda: NOON)
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    # input tokens at an age in seconds; the 10 output tokens of each call are 50 units more
    for n, (age, size) in enumerate(((400 * 3600, 7), (hours * 3600, 1000), (hours * 3600 - 1, 10), (0, 1))):
        call(db, n, 's', NOON - age, size)
    for limit, status in ((111, 'ok'), (110.9, 'breach')):
        rule, = judged(tmp_path, **{f'max_weighted_{name}': limit}).values()
        assert (rule['observed'], rule['observed_max'], rule['status']) == (111, 111, status)
        assert rule['reason'] == ('111.0 <= limit 111' if status == 'ok' else '111.0 > limit 110.9')
        rule, = judged(tmp_path, routes={'p': {f'max_weighted_{name}': limit}}).values()
        assert (rule['route'], rule['observed'], rule['observed_max'], rule['status']) == ('p', 111, 111, status)
    call(db, 9, 's', NOON + 60, 1000)  # from a clock that was ahead: it began at an unknown time, so it may belong to any window
    for limit, status in ((1161, 'ok'), (1160.9, 'unknown'), (111, 'unknown'), (110.9, 'breach')):
        rule, = judged(tmp_path, **{f'max_weighted_{name}': limit}).values()
        assert (rule['observed'], rule['observed_max'], rule['status']) == (111, 1161, status)


def test_a_call_without_a_cache_split_is_judged_at_both_ends(tmp_path):
    """1,000 prompt tokens cost from 100 (all read from cache) to 1,250 (all written to it), and 10 of output 50 more."""
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOON - 8 * 86400, 1)
    assert record(db, 'post_api_request', dict(api_request_id='r2', session_id='s', started_at=NOON - 9, ended_at=NOON - 8,
                                               usage=dict(prompt_tokens=1000, output_tokens=10)))
    for limit, status in ((1300, 'ok'), (1299, 'unknown'), (150, 'unknown'), (149, 'breach')):
        rule, = judged(tmp_path, max_weighted_day=limit).values()
        assert (rule['status'], rule['observed_max'], rule['unknown_usage_calls']) == (status, 1300, 0)
        assert {'unknown': f'between 150 and 1,300, limit {limit:,}', 'breach': 'at least 150 > limit 149'}.get(status, '') in rule['reason']


def test_a_rebuild_starts_at_30000_tokens_written_and_the_limit_itself_is_allowed(tmp_path):
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    call(db, 9, 's', NOON - 86400, 50_000, write=40_000)  # as long ago as the day is: not in it
    for n, write in enumerate((29_999, 30_000, 30_001)):
        call(db, n, 's', NOON - 60 + n, 50_000, write=write)
    for limit, status in ((2, 'ok'), (1, 'breach')):
        rule, = judged(tmp_path, max_cache_rebuilds_per_day=limit).values()
        assert (rule['observed'], rule['status']) == (2, status)


def test_the_hours_a_window_covers_are_those_of_the_profile_that_began_last(tmp_path):
    """One profile is recorded for the whole day, one for 10 hours and one for 3: the day is known in full from 3 hours ago."""
    for name, hours in (('old', 24), ('mid', 10), ('new', 3)):
        call(tmp_path / 'profiles' / name / 'tokenscope' / 'ledger.sqlite3', name, 's', NOON - hours * 3600, 100)
    rule, = judged(tmp_path, max_weighted_day=10**9).values()
    assert (rule['status'], rule['covered_hours'], rule['partly_recorded_profiles']) == ('unknown', 3, ['mid', 'new'])
    rule, = judged(tmp_path, ['new', 'mid'], max_weighted_day=10**9).values()  # nothing at all from the first 14 hours
    assert (rule['status'], rule['covered_hours']) == ('unknown', 10)
    rule, = judged(tmp_path, ['old'], max_weighted_day=10**9).values()  # recorded from the first moment of the window
    assert (rule['status'], 'covered_hours' in rule) == ('ok', False)


def test_nothing_recorded_is_no_use_that_is_within_a_limit(tmp_path):
    """The tool results can be read and there are none, but no call was recorded in the last 7 days: every rule is unknown."""
    state_db(tmp_path)
    limits = dict(max_weighted_day=9, max_context_pct=9, max_cache_rebuilds_per_day=9, max_waste_tokens_per_day=9)
    for rule in judged(tmp_path, **limits).values():
        assert (rule['status'], rule['observed']) == ('unknown', None) and ('recorded' in rule['reason'] or 'no ledger rows' in rule['reason']), rule


def test_one_unknown_rule_beside_an_ok_one_fails_strict(tmp_path, capsys):
    home = make_home(tmp_path)
    (home / 'state.db').unlink()  # the waste rule cannot be measured
    code, data, _ = check(capsys, home, '--max-day', '100000000', '--max-waste-per-day', '100000', '--strict')
    assert data['counts'] == {'ok': 1, 'breach': 0, 'unknown': 1} and code == 4


def test_the_headroom_is_shared_by_the_calls_that_reported_nothing(tmp_path):
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOON - 86400 * 8, 1), call(db, 2, 's', NOON - 99, 50)
    for n in range(3, 7):
        nousage(db, n, 's', NOON - 10 * n)
    rule, = judged(tmp_path, max_weighted_day=500).values()
    assert (rule['unknown_usage_calls'], rule['headroom_per_unknown_call']) == (4, 100)  # (500 - 100) / 4


def test_calls_without_a_provider_are_the_route_unknown(tmp_path):
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's', NOON - 86400 * 8, 1), call(db, 2, 's', NOON - 99, 50, provider=None), call(db, 3, 's', NOON - 98, 900)
    rules = judged(tmp_path, routes={'unknown': {'max_weighted_day': 100}, 'p': {'max_weighted_day': 100}})
    assert [(r['observed'], r['status']) for r in (rules['weighted_day', 'unknown'], rules['weighted_day', 'p'])] == [(100, 'ok'), (950, 'breach')]


def test_context_is_the_fullest_chat_in_use_and_an_unread_chat_counts_only_while_it_is(tmp_path):
    ledger = lambda name: tmp_path / 'profiles' / name / 'tokenscope' / 'ledger.sqlite3'
    call(ledger('small'), 1, 'a', NOON - 60, 1_000), call(ledger('full'), 2, 'b', NOON - 3600, 100_000)
    call(ledger('left'), 3, 'c', NOON - 7 * 3600, 150_000), nousage(ledger('blind'), 4, 'd', NOON - 7 * 3600)  # idle for over 6 hours
    size = judged(tmp_path, max_context_pct=100)['context_pct', None]
    assert size['status'] == 'ok' and 'profile full' in size['reason']
    assert judged(tmp_path, max_context_pct=size['observed'] - 1)['context_pct', None]['status'] == 'breach'
    nousage(ledger('blind'), 5, 'd', NOON - 30)
    assert judged(tmp_path, max_context_pct=100)['context_pct', None]['status'] == 'unknown'


def test_waste_seen_up_to_the_limit_is_no_pass_while_some_was_not_looked_at(tmp_path):
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    call(db, 0, 'old', NOON - 8 * 86400, 100), call(db, 1, 's', NOON - 8000, 100)
    call(db, 2, 's', NOON - 100, 50_000, write=40_000)  # rebuilt after an idle gap
    for limit, status in ((40_000, 'unknown'), (39_999, 'breach')):  # without a state.db the tool results are not known
        assert judged(tmp_path, max_waste_tokens_per_day=limit)['waste_tokens_per_day', None]['status'] == status
    state_db(tmp_path)
    # neither an attempt that failed nor an auxiliary call without a session is an idle rebuild that reported no write
    assert record(db, 'api_request_error', dict(api_request_id='f', session_id='s', started_at=NOON - 4000, ended_at=NOON - 3999, error_type='x'))
    assert record(db, 'post_auxiliary_call', dict(api_request_id='x', started_at=NOON - 80, ended_at=NOON - 79, aux_task='title', provider='p'))
    assert judged(tmp_path, max_waste_tokens_per_day=40_000)['waste_tokens_per_day', None]['status'] == 'ok'
    nousage(db, 3, None, NOON - 70)  # a main call without a session may be one
    assert judged(tmp_path, max_waste_tokens_per_day=40_000)['waste_tokens_per_day', None]['status'] == 'unknown'
