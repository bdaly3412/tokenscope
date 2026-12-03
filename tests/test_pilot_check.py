"""Pilot check: expectations come from the scripted fixture, never from the ledger under test."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from test_core_hermes_integration import _counter_case
from tokenscope.cli import main
from tokenscope.core import SCHEMA
from tokenscope.pilot_check import check

# Real Hermes state.db column names/types (persistence/sqlite/_schema_ddl.py, schema v33), subset the check reads.
STATE_DDL = '''CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, started_at REAL NOT NULL,
    ended_at REAL, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0, api_call_count INTEGER DEFAULT 0)'''

# Scripted by tests/test_core_hermes_integration.py::_counter_response. Per case: successful main calls the
# loopback answered, failed HTTP statuses, auxiliary calls. Each success reports prompt 21 (12 uncached + 7 read
# + 2 write) and output 8; the auxiliary call reports 43/12/11/5 and must never be counted.
TRUTH = {'plain': (2, [], 0), 'retry': (1, [503], 0), 'terminal': (0, [400], 0), 'auxiliary': (2, [], 1)}
PER_CALL = {'input': 21, 'output': 8, 'cache_read': 7, 'cache_write': 2}
DUPLICATE_ROW = ("INSERT INTO requests SELECT 'dup-' || event_id, request_id, kind, outcome, session_id, turn_id,"
                 " hermes_task_id, provider, model, api_mode, aux_task, started_at, ended_at, retry_count, error_type,"
                 " status_code, input_tokens, output_tokens, cached_input_tokens, cache_write_tokens, reasoning_tokens"
                 " FROM requests WHERE kind='main' AND session_id=? LIMIT 1")


def _unit_dbs(tmp_path, sessions, rows):
    """sessions: (id, started, ended, calls, in, out, read, write); rows: (session, request, kind, outcome, status, in, out, read, write)."""
    tmp_path.mkdir(exist_ok=True)
    state, ledger = tmp_path / 'state.db', tmp_path / 'ledger.sqlite3'
    with closing(sqlite3.connect(state)) as db:
        db.execute(STATE_DDL)
        db.executemany("INSERT INTO sessions (id, source, started_at, ended_at, api_call_count, input_tokens, output_tokens,"
                       " cache_read_tokens, cache_write_tokens) VALUES (?, 'cli', ?, ?, ?, ?, ?, ?, ?)", sessions)
        db.commit()
    with closing(sqlite3.connect(ledger)) as db:
        db.executescript(SCHEMA)
        db.executemany('INSERT INTO requests (event_id, session_id, request_id, kind, outcome, status_code, input_tokens,'
                       ' output_tokens, cached_input_tokens, cache_write_tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       [(f'e{i}',) + r for i, r in enumerate(rows)])
        db.commit()
    return state, ledger


def _ok(sid, request, **kw):
    return (sid, request, 'main', 'success', None, kw.get('i', 21), kw.get('o', 8), kw.get('r', 7), kw.get('w', 2))


def _good(sid, started=1.0, calls=1):  # state input column is uncached: 12 + 7 + 2 = 21 per call
    return (sid, started, started + 1, calls, 12 * calls, 8 * calls, 7 * calls, 2 * calls)


def _tokens(report, name):
    return {c: v[name] for c, v in report['aggregate']['tokens'].items()}


def test_pass_and_retry_failure_is_not_duplicate(tmp_path):
    failed = ('secret-session', 'r1', 'main', 'failed', 503, None, None, None, None)
    state, ledger = _unit_dbs(tmp_path, [_good('secret-session')], [failed, _ok('secret-session', 'r1')])
    report = check(state, ledger, ['secret-session'])
    assert (report['verdict'], report['reasons']) == ('pass', [])
    assert report['aggregate']['duplicates'] == 0
    assert report['diagnostics']['failed_status_codes'] == {'503': 1}
    assert 'secret-session' not in json.dumps(report)


def test_gap_overcount_and_duplicate_are_separate_and_cannot_cancel(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [_good('a', calls=2), _good('b', 5.0)],
                              [_ok('a', 'r1'), _ok('b', 'r1'), _ok('b', 'r2')])
    report = check(state, ledger, ['a', 'b'])
    assert report['verdict'] == 'fail'
    assert [(s['gap'], s['overcount']) for s in report['sessions']] == [(1, 0), (0, 1)]
    assert report['aggregate']['coverage'] == 2 / 3 and report['aggregate']['duplicates'] == 0
    assert 'overcounts=1' in report['reasons']


def test_duplicate_success_rows_fail(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [_good('a')], [_ok('a', 'r1'), _ok('a', 'r1')])
    report = check(state, ledger, ['a'])
    assert report['aggregate']['duplicates'] == 1 and 'duplicates=1' in report['reasons'] and report['verdict'] == 'fail'


def test_null_is_missing_not_zero_on_both_sides(tmp_path):
    state, ledger = _unit_dbs(tmp_path / 'l', [_good('a')], [_ok('a', 'r1', o=None)])
    report = check(state, ledger, ['a'])
    assert report['sessions'][0]['tokens']['output'] == {'ledger': None, 'state': 8, 'error': 'missing'}
    assert 'token_output_missing' in report['reasons'] and report['verdict'] == 'fail'
    state, ledger = _unit_dbs(tmp_path / 's', [('a', 1.0, 2.0, 1, 12, None, 7, 2)], [_ok('a', 'r1')])
    report = check(state, ledger, ['a'])
    assert report['sessions'][0]['tokens']['output'] == {'ledger': 8, 'state': None, 'error': 'missing'}
    assert report['verdict'] == 'fail'


def test_session_token_faults_are_not_averaged_away(tmp_path):
    # Missing output in one of two sessions: the complete session must not carry the verdict.
    state, ledger = _unit_dbs(tmp_path / 'm', [_good('a'), _good('b', 5.0)], [_ok('a', 'r1', o=None), _ok('b', 'r2')])
    report = check(state, ledger, ['a', 'b'])
    assert report['aggregate']['tokens']['output']['error'] == 0.0
    assert report['reasons'] == ['token_output_missing'] and report['verdict'] == 'fail'
    # +4 in one session and -4 in another cancel in the total; each session is still 50% off.
    state, ledger = _unit_dbs(tmp_path / 'c', [_good('a'), _good('b', 5.0)], [_ok('a', 'r1', o=12), _ok('b', 'r2', o=4)])
    report = check(state, ledger, ['a', 'b'])
    assert report['aggregate']['tokens']['output']['error'] == 0.0
    assert report['reasons'] == ['token_output_error_at_least_0.01'] and report['verdict'] == 'fail'


def test_null_api_call_count_is_missing_not_zero(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [('a', 1.0, 2.0, None, 12, 8, 7, 2), _good('b', 5.0)],
                              [_ok('a', 'r1'), _ok('b', 'r2')])
    report = check(state, ledger, ['a', 'b'])
    assert report['sessions'][0] == {'session': 'session-1', 'expected': None, 'captured': 1,
                                     'failed_main_diagnostic': 0, 'api_call_count': 'missing'}
    assert report['aggregate']['expected'] == 1 and report['aggregate']['overcount'] == 0
    assert report['reasons'] == ['api_call_count_missing=1'] and report['verdict'] == 'fail'
    only = check(state, ledger, ['a'])
    assert (only['verdict'], only['reasons']) == ('no_evidence', ['api_call_count_missing=1', 'expected_calls_zero'])


def test_zero_state_total_matches_only_a_zero_ledger(tmp_path):
    # 0 == 0 is a recorded agreement (e.g. a day without cache writes), not missing evidence.
    state, ledger = _unit_dbs(tmp_path / 'z', [('a', 1.0, 2.0, 1, 12, 8, 7, 0)], [_ok('a', 'r1', i=19, w=0)])
    report = check(state, ledger, ['a'])
    assert report['aggregate']['tokens']['cache_write']['error'] == 0.0 and report['verdict'] == 'pass'
    # A non-zero ledger against a zero state total cannot be expressed as a ratio and fails.
    state, ledger = _unit_dbs(tmp_path / 'n', [('a', 1.0, 2.0, 1, 12, 0, 7, 2)], [_ok('a', 'r1', o=3)])
    report = check(state, ledger, ['a'])
    assert report['aggregate']['tokens']['output']['error'] == 'division_by_zero'
    assert report['reasons'] == ['token_output_division_by_zero'] and report['verdict'] == 'fail'


def test_selection_open_empty_and_unknown(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [('open', 1.0, None, 1, 12, 8, 7, 2), _good('a', 5.0)],
                              [_ok('open', 'r1'), _ok('a', 'r2')])
    only_open = check(state, ledger, ['open'])
    assert (only_open['verdict'], only_open['selection']['open_sessions_not_eligible']) == ('no_evidence', 1)
    assert check(state, ledger)['verdict'] == 'no_evidence'
    mixed = check(state, ledger, ['open', 'a', 'missing'])
    assert (mixed['verdict'], mixed['selection']) == ('fail', {
        'eligible_sessions': 1, 'open_sessions_not_eligible': 1, 'selected_ids_not_found': 1, 'started_before_since': 0,
        'overlapping_unobserved_window': 0})
    # Session times are 1970-01-01 UTC; the open session is reported for the day it started.
    assert check(state, ledger, day='1970-01-01')['selection'] == {
        'eligible_sessions': 1, 'open_sessions_not_eligible': 1, 'selected_ids_not_found': 0, 'started_before_since': 0,
        'overlapping_unobserved_window': 0}
    assert check(state, ledger, day='1999-01-01')['verdict'] == 'no_evidence'


def test_since_skips_day_sessions_started_before_observation(tmp_path):
    # Session 'a' started at t=1 (before observation began at t=3) and has an unobserved call: without
    # --since it shows as a gap; with it, 'a' is skipped and counted, never silently passed.
    state, ledger = _unit_dbs(tmp_path, [_good('a', 1.0, calls=2), _good('b', 5.0)], [_ok('a', 'a1'), _ok('b', 'b1')])
    assert check(state, ledger, day='1970-01-01')['verdict'] == 'fail'
    report = check(state, ledger, day='1970-01-01', since=3.0)
    assert report['verdict'] == 'pass' and report['selection']['started_before_since'] == 1
    assert report['selection']['eligible_sessions'] == 1
    assert check(state, ledger, ['a'], since=3.0)['verdict'] == 'fail'  # explicit ids are never filtered
    assert check(state, ledger, day='1970-01-01', since=99.0)['verdict'] == 'no_evidence'


def test_delegated_child_rows_in_another_profiles_ledger_are_captured(tmp_path):
    # Hermes keeps a delegated child's session in the parent's state.db, but TokenScope records its calls in the
    # child profile's ledger. Real 2026-12-02 shape: parent 'p' (1 call) + child 'c' (2 calls, 1 auxiliary).
    state, own = _unit_dbs(tmp_path / 'parent', [_good('p'), _good('c', 2.0, calls=2)], [_ok('p', 'p1')])
    _, child = _unit_dbs(tmp_path / 'coder', [], [_ok('c', 'c1'), _ok('c', 'c2'),
                                                    ('c', 'x1', 'auxiliary', 'success', None, 50, 1, 0, 0)])
    alone = check(state, own, ['p', 'c'])
    assert alone['verdict'] == 'fail' and alone['aggregate']['gap'] == 2
    report = check(state, [own, child], ['p', 'c'])
    assert report['verdict'] == 'pass' and report['aggregate']['captured'] == 3
    assert report['diagnostics']['auxiliary_rows_excluded'] == 1 and report['diagnostics']['orphan_main_rows'] == 0
    # The child's rows are not orphans of the parent profile, and listing a ledger twice never double counts ids.
    _, other = _unit_dbs(tmp_path / 'other', [], [_ok('zzz', 'z1')])
    assert check(state, [own, child, other], ['p', 'c'])['diagnostics']['orphan_main_rows'] == 0


def test_unobserved_window_skips_overlapping_sessions(tmp_path):
    # Observation was off from t=4 to t=6 (a rollback): 'mid' (5..6) overlaps it and is skipped, 'late' is judged.
    state, ledger = _unit_dbs(tmp_path, [_good('early', 1.0), _good('mid', 5.0, calls=2), _good('late', 9.0)],
                              [_ok('early', 'e1'), _ok('late', 'l1')])
    report = check(state, ledger, day='1970-01-01', gaps=[(4.0, 6.0)])
    assert report['verdict'] == 'pass' and report['selection']['overlapping_unobserved_window'] == 1
    assert report['aggregate']['expected'] == 2
    assert check(state, ledger, ['mid'], gaps=[(4.0, 6.0)])['verdict'] == 'fail'  # explicit ids never filtered


def test_auxiliary_orphans_and_ledgerless_sessions_are_reported(tmp_path):
    aux = ('a', 'x1', 'auxiliary', 'success', None, 43, 12, 11, 5)
    state, ledger = _unit_dbs(tmp_path, [_good('a'), _good('b', 5.0)], [_ok('a', 'r1'), aux, _ok('ghost', 'r9')])
    report = check(state, ledger, ['a', 'b'])
    assert report['diagnostics']['auxiliary_rows_excluded'] == 1
    assert report['diagnostics']['orphan_main_rows'] == 1
    assert report['diagnostics']['eligible_sessions_without_ledger_rows'] == 1
    assert _tokens(report, 'ledger')['output'] == 8  # auxiliary 12 excluded


def test_schema_and_missing_files_are_errors_and_nothing_is_written(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [_good('a')], [_ok('a', 'r1')])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert check(state, ledger, ['a'])['verdict'] == 'pass'
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    with closing(sqlite3.connect(state)) as db:
        db.execute('ALTER TABLE sessions RENAME COLUMN api_call_count TO calls')
    assert check(state, ledger, ['a'])['verdict'] == 'error'
    assert check(tmp_path / 'absent.db', ledger, ['a'])['verdict'] == 'error'
    assert main(['pilot-check', '--state-db', str(state), '--ledger', str(ledger), '--session', 'a']) == 2


# ---- installed-Hermes integration on real state.db + ledger ------------------------------------------------

@pytest.fixture(scope='module')
def real(tmp_path_factory):
    root = tmp_path_factory.mktemp('pilot')
    cases = {case: _counter_case(root, case) for case in TRUTH}
    for case, (_, _, _, requests) in cases.items():  # fixture truth: HTTP answered = successes + failures + auxiliary
        assert len(requests) == TRUTH[case][0] + len(TRUTH[case][1]) + TRUTH[case][2], case
    return cases


def _copy(src, dst):
    with closing(sqlite3.connect(src.as_uri() + '?mode=ro', uri=True)) as a, closing(sqlite3.connect(dst)) as b:
        a.backup(b)
    return dst


def _merged(real, tmp_path, cases):
    """Copies of the real DBs of several cases merged into one pair, so one run sees several sessions."""
    first = real[cases[0]]
    state, ledger = _copy(first[0], tmp_path / 'state.db'), _copy(first[1], tmp_path / 'ledger.sqlite3')
    for case in cases[1:]:
        for dst, src, table in ((state, real[case][0], 'sessions'), (ledger, real[case][1], 'requests')):
            with closing(sqlite3.connect(dst.as_uri(), uri=True)) as db:  # uri=True also enables URI ATTACH
                db.execute('ATTACH ? AS src', (src.as_uri() + '?mode=ro',))
                db.execute(f'INSERT INTO {table} SELECT * FROM src.{table}')
                db.commit()
    return state, ledger, [real[c][2] for c in cases]


@pytest.mark.parametrize('case', ['plain', 'retry', 'auxiliary'])
def test_real_session_matches_fixture_truth(real, case):
    state, ledger, sid, _ = real[case]
    successes, errors, aux = TRUTH[case]
    report = check(state, ledger, [sid])
    assert report['verdict'] == 'pass', report
    assert (report['aggregate']['expected'], report['aggregate']['captured'], report['aggregate']['coverage']) == (
        successes, successes, 1.0)
    assert report['aggregate']['duplicates'] == 0 and report['aggregate']['gap'] == 0
    assert report['diagnostics']['failed_main_rows'] == len(errors)
    assert report['diagnostics']['failed_status_codes'] == {str(e): 1 for e in errors}
    assert report['diagnostics']['auxiliary_rows_excluded'] == aux
    assert _tokens(report, 'ledger') == _tokens(report, 'state') == {c: v * successes for c, v in PER_CALL.items()}


def test_real_terminal_failure_contributes_no_evidence(real):
    state, ledger, sid, _ = real['terminal']
    report = check(state, ledger, [sid])
    assert report['verdict'] == 'no_evidence' and report['aggregate']['expected'] == 0
    assert report['diagnostics']['failed_status_codes'] == {'400': 1}
    assert main(['pilot-check', '--state-db', str(state), '--ledger', str(ledger), '--session', sid]) == 2


def test_real_all_cases_together_and_sanitized_output(real, tmp_path, capsys):
    state, ledger, ids = _merged(real, tmp_path, ['plain', 'retry', 'terminal', 'auxiliary'])
    args = ['pilot-check', '--state-db', str(state), '--ledger', str(ledger)] + [a for s in ids for a in ('--session', s)]
    assert main(args) == 0
    out = capsys.readouterr().out
    report = json.loads(out)
    assert report['verdict'] == 'pass'
    assert report['aggregate']['expected'] == report['aggregate']['captured'] == 5  # 2 + 1 + 0 + 2 scripted successes
    assert report['diagnostics']['failed_status_codes'] == {'400': 1, '503': 1}
    assert report['diagnostics']['auxiliary_rows_excluded'] == 1
    assert _tokens(report, 'ledger') == {c: v * 5 for c, v in PER_CALL.items()}
    assert [s['session'] for s in report['sessions']] == ['session-1', 'session-2', 'session-3', 'session-4']
    assert not any(s in out for s in ids + [str(tmp_path), 'TOKENSCOPE_PRIVATE_FIXTURE_TEXT', 'counter-tool-1'])
    with closing(sqlite3.connect(state)) as db:
        day = datetime.fromtimestamp(db.execute('SELECT max(ended_at) FROM sessions').fetchone()[0], timezone.utc)
    by_day = check(state, ledger, day=day.strftime('%Y-%m-%d'))
    assert by_day['selection']['eligible_sessions'] >= 1 and by_day['aggregate']['expected'] <= 5


def _tamper(real, tmp_path, cases, ledger_sql=()):
    """ledger_sql: (statement, optional bind of a session position) run on the merged COPY only."""
    state, ledger, ids = _merged(real, tmp_path, cases)
    with closing(sqlite3.connect(ledger)) as db:
        for statement, position in ledger_sql:
            db.execute(statement, () if position is None else (ids[position],))
        db.commit()
    return check(state, ledger, ids)


FIRST_MAIN = "(SELECT min(rowid) FROM requests WHERE kind='main' AND session_id=?)"


def test_tamper_deleted_success_row_is_a_gap(real, tmp_path):
    report = _tamper(real, tmp_path, ['plain'], [(f'DELETE FROM requests WHERE rowid={FIRST_MAIN}', 0)])
    assert report['verdict'] == 'fail' and report['aggregate']['gap'] == 1 and report['aggregate']['coverage'] == 0.5
    assert report['aggregate']['overcount'] == 0


def test_tamper_duplicated_success_row_is_duplicate_and_overcount(real, tmp_path):
    report = _tamper(real, tmp_path, ['plain'], [(DUPLICATE_ROW, 0)])
    assert report['verdict'] == 'fail' and report['aggregate']['duplicates'] == 1 and report['aggregate']['overcount'] == 1
    assert report['aggregate']['gap'] == 0


def test_tamper_altered_token_mismatches_only_that_class(real, tmp_path):
    report = _tamper(real, tmp_path, ['plain'], [(f'UPDATE requests SET output_tokens=output_tokens+1 WHERE rowid={FIRST_MAIN}', 0)])
    assert report['verdict'] == 'fail' and report['reasons'] == ['token_output_error_at_least_0.01']
    tokens = report['aggregate']['tokens']
    assert (tokens['output']['ledger'], tokens['output']['state']) == (17, 16)
    assert all(tokens[c]['error'] == 0 for c in ('input', 'cache_read', 'cache_write'))


def test_tamper_null_token_is_missing_not_zero(real, tmp_path):
    report = _tamper(real, tmp_path, ['plain'], [(f'UPDATE requests SET cache_write_tokens=NULL WHERE rowid={FIRST_MAIN}', 0)])
    assert report['verdict'] == 'fail' and report['reasons'] == ['token_cache_write_missing']
    assert report['sessions'][0]['tokens']['cache_write']['ledger'] is None


def test_tamper_overcount_in_one_session_does_not_hide_gap_in_another(real, tmp_path):
    # plain (2 expected): duplicate a success -> overcount 1. auxiliary (2 expected): delete one -> gap 1.
    report = _tamper(real, tmp_path, ['plain', 'auxiliary'],
                     [(DUPLICATE_ROW, 0), (f'DELETE FROM requests WHERE rowid={FIRST_MAIN}', 1)])
    assert report['verdict'] == 'fail'
    assert (report['aggregate']['gap'], report['aggregate']['overcount']) == (1, 1)
    assert report['aggregate']['coverage'] == 3 / 4  # Σmin(captured, expected) / Σexpected = (2 + 1) / 4
    assert 'coverage_below_0.95' in report['reasons'] and 'overcounts=1' in report['reasons']


def test_open_real_session_is_not_eligible(real, tmp_path):
    state, ledger, sid, _ = real['plain']
    state = _copy(state, tmp_path / 'state.db')
    with closing(sqlite3.connect(state)) as db:
        db.execute('UPDATE sessions SET ended_at=NULL')
        db.commit()
    report = check(state, ledger, [sid])
    assert report['verdict'] == 'no_evidence' and report['selection']['open_sessions_not_eligible'] == 1


def test_real_user_turns_are_countable_from_state_db(real):
    # Volume-limit evidence: one scripted run_conversation = one role='user' message, whatever the HTTP attempts were.
    for case, (state, _, sid, requests) in real.items():
        with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True)) as db:
            turns = db.execute("SELECT count(*) FROM messages WHERE session_id=? AND role='user'", (sid,)).fetchone()[0]
        assert turns == 1, case
        assert len(requests) - TRUTH[case][2] <= 3, case  # attempts per turn here stay under api_max_retries (3)


# ---- OPERATOR STOP RULE section: informational only, never part of the verdict ----
PINNED = dict(max_turns=60, api_max_retries=2, auto_recovery_cycles=0, stream_retries=2, compression_max_attempts=3)


def _with_messages(state, rows):
    with closing(sqlite3.connect(state)) as db:
        db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,'
                   ' timestamp REAL NOT NULL)')
        db.executemany('INSERT INTO messages (session_id, role, timestamp) VALUES (?, ?, ?)', rows)
        db.commit()


def test_stop_rule_is_informational_and_arithmetic_is_exact(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [_good('a', calls=2), _good('b', 10.0)], [_ok('a', 'a1'), _ok('a', 'a2'), _ok('b', 'b1')])
    _with_messages(state, [('a', 'user', 1.0), ('a', 'assistant', 2.0), ('a', 'assistant', 3.0), ('b', 'user', 1000.0),
                           ('b', 'assistant', 1001.0)])
    plain = check(state, ledger, ['a', 'b'])
    report = check(state, ledger, ['a', 'b'], stop_rule=PINNED)
    assert {k: v for k, v in report.items() if k != 'stop_rule'} == plain and 'stop_rule' not in plain
    rule = report['stop_rule']
    assert 'OPERATOR STOP RULE' in rule['label'] and 'not enforced' in rule['label']
    assert (rule['k'], rule['S'], rule['T'], rule['sessions_n']) == (12, 3, 2, 2)  # k = 2 attempts x 3 requests x 2 relay POSTs
    assert rule['attempt_upper_bound'] == 12 * (3 + 2) + 2
    assert [s['attempt_upper_bound'] for s in rule['per_session']] == [12 * 3 + 1, 12 * 2 + 1]
    assert rule['daily'] == {'limit': 720, 'stop': False} and rule['rolling_window']['limit'] == 180
    assert rule['rolling_window']['max_user_and_assistant_rows'] == 3 and rule['rolling_window']['window_bound'] == 36
    assert rule['rolling_window']['stop'] is False
    assert rule['per_turn_bound'] == 12 * 60 + 4


def test_stop_rule_thresholds_and_parameters(tmp_path):
    sessions = [_good(f's{i}', float(i), calls=4) for i in range(5)]
    rows = [_ok(f's{i}', f'r{i}{j}') for i in range(5) for j in range(4)]
    state, ledger = _unit_dbs(tmp_path, sessions, rows)
    _with_messages(state, [(f's{i}', 'user', 10.0 + i) for i in range(5)] + [(f's{i}', 'assistant', 20.0 + i + j / 10) for i in range(5) for j in range(4)])
    rule = check(state, ledger, [f's{i}' for i in range(5)], stop_rule=PINNED)['stop_rule']
    assert rule['attempt_upper_bound'] == 12 * 25 + 5 < 720 and rule['daily']['stop'] is False  # approved large cap
    assert rule['rolling_window']['stop'] is True  # 25 rows inside 5 minutes: 12 x 25 > 180
    small = check(state, ledger, [f's{i}' for i in range(5)], stop_rule={**PINNED, 'daily_limit': 240, 'window_limit': 60})
    assert small['stop_rule']['daily'] == {'limit': 240, 'stop': True} and small['stop_rule']['rolling_window']['stop'] is True
    looser = check(state, ledger, [f's{i}' for i in range(5)], stop_rule={**PINNED, 'api_max_retries': 1})['stop_rule']
    assert looser['k'] == 6 and looser['attempt_upper_bound'] == 6 * 25 + 5
    assert 'error' in check(state, ledger, ['s0'], stop_rule={**PINNED, 'auto_recovery_cycles': 5})['stop_rule']


def test_stop_rule_counts_open_sessions_and_lagging_counters(tmp_path):
    # Applied during the day: an open session still in progress counts, and its assistant rows are
    # used when Hermes' counter lags (NULL or behind), so the bound can only grow.
    state, ledger = _unit_dbs(tmp_path, [_good('a', calls=1), ('o', 50.0, None, None, None, None, None, None)],
                              [_ok('a', 'a1')])
    _with_messages(state, [('a', 'user', 1.0), ('a', 'assistant', 2.0), ('a', 'assistant', 3.0),
                           ('o', 'user', 50.0), ('o', 'assistant', 51.0), ('o', 'assistant', 52.0), ('o', 'assistant', 53.0)])
    report = check(state, ledger, ['a', 'o'], stop_rule=PINNED)
    assert report['selection']['open_sessions_not_eligible'] == 1  # the verdict still ignores open sessions
    rule = report['stop_rule']
    assert rule['open_sessions_included'] == 1
    assert [(s['S'], s['T']) for s in rule['per_session']] == [(2, 1), (3, 1)]
    assert rule['attempt_upper_bound'] == 12 * (5 + 2) + 2


def test_stop_rule_without_messages_table_reports_and_keeps_verdict(tmp_path):
    state, ledger = _unit_dbs(tmp_path, [_good('a')], [_ok('a', 'a1')])
    report = check(state, ledger, ['a'], stop_rule=PINNED)
    assert report['verdict'] == 'pass' and report['stop_rule']['error'] == 'schema_state_messages_missing'


def test_cli_stop_rule_defaults_equal_pins(tmp_path, capsys):
    state, ledger = _unit_dbs(tmp_path, [_good('a')], [_ok('a', 'a1')])
    _with_messages(state, [('a', 'user', 1.0), ('a', 'assistant', 2.0)])
    assert main(['pilot-check', '--state-db', str(state), '--ledger', str(ledger), '--session', 'a']) == 0
    assert 'stop_rule' not in json.loads(capsys.readouterr().out)
    assert main(['pilot-check', '--state-db', str(state), '--ledger', str(ledger), '--session', 'a', '--stop-rule']) == 0
    rule = json.loads(capsys.readouterr().out)['stop_rule']
    assert rule['parameters'] == {**PINNED, 'daily_limit': 720, 'window_limit': 180} and rule['attempt_upper_bound'] == 12 * 2 + 1
    assert main(['pilot-check', '--state-db', str(state), '--ledger', str(ledger), '--session', 'a', '--stop-rule',
                 '--api-max-retries', '3']) == 0
    assert json.loads(capsys.readouterr().out)['stop_rule']['k'] == 18


@pytest.mark.parametrize('case', ['plain', 'retry'])
def test_real_stop_rule_counts_from_real_state_db(real, case):
    state, ledger, sid, _ = real[case]
    rule = check(state, ledger, [sid], stop_rule=PINNED)['stop_rule']
    assert (rule['S'], rule['T']) == ({'plain': 2, 'retry': 1}[case], 1)  # scripted: 2 successful calls / 1 after a 503
