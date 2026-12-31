import json
import sqlite3
import time
from contextlib import closing

import pytest

from tokenscope import core, history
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
    from tokenscope import gate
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
