"""Read-only reconciliation of Hermes-accounted successful main calls against the ledger.

Scope: closed sessions, `sessions.api_call_count` vs ledger main/success rows. Failed
attempts and auxiliary rows are diagnostic or excluded; nothing here claims all-attempt
coverage or provider billing accuracy. See docs/pilot-check.md.
"""

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone

COVERAGE_MIN = 0.95
ERROR_MAX = 0.01
CLASSES = ('input', 'output', 'cache_read', 'cache_write')
STATE_COLUMNS = {'sessions': {'id', 'started_at', 'ended_at', 'api_call_count', 'input_tokens',
                              'output_tokens', 'cache_read_tokens', 'cache_write_tokens'}}
LEDGER_COLUMNS = {'requests': {'request_id', 'kind', 'outcome', 'session_id', 'status_code', 'input_tokens',
                               'output_tokens', 'cached_input_tokens', 'cache_write_tokens'}}


def _open(path):
    db = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)
    db.execute('PRAGMA query_only=1')
    return db


def _schema_problems(db, required, label):
    problems = []
    for table, columns in required.items():
        have = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
        if columns - have:
            problems.append(f'schema_{label}_{table}_missing_{",".join(sorted(columns - have))}')
    return problems


def _total(values):
    return None if None in values else sum(values)


def _error(ledger, state):
    if ledger is None or state is None:
        return 'missing'
    if state == 0:
        return 0.0 if ledger == 0 else 'division_by_zero'
    return abs(ledger - state) / state


def _select(state, session_ids, day):
    """Return (selected rows, open count, unknown ids)."""
    cols = 'id, started_at, ended_at, api_call_count, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens'
    found = {}
    for sid in session_ids:
        row = state.execute(f'SELECT {cols} FROM sessions WHERE id=?', (sid,)).fetchone()
        if row:
            found[sid] = row
    unknown = len(set(session_ids)) - len(found)
    if day:
        start = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        low, high = start.timestamp(), (start + timedelta(days=1)).timestamp()
        for row in state.execute(f'SELECT {cols} FROM sessions WHERE ended_at>=? AND ended_at<?', (low, high)):
            found[row[0]] = row
        for row in state.execute(f'SELECT {cols} FROM sessions WHERE ended_at IS NULL AND started_at>=? AND started_at<?',
                                 (low, high)):
            found[row[0]] = row
    rows = sorted(found.values(), key=lambda r: (r[1], r[0]))
    eligible = [r for r in rows if r[2] is not None]
    return eligible, len(rows) - len(eligible), unknown


def check(state_db, ledger, session_ids=(), day=None):
    """Return the sanitized report dict; `verdict` is pass|fail|no_evidence|error."""
    report = {'scope': 'hermes_accounted_successful_main_calls_only', 'verdict': 'error', 'reasons': []}
    try:
        with closing(_open(state_db)) as state, closing(_open(ledger)) as led:
            problems = _schema_problems(state, STATE_COLUMNS, 'state') + _schema_problems(led, LEDGER_COLUMNS, 'ledger')
            if problems:
                report['reasons'] = problems
                return report
            eligible, open_count, unknown = _select(state, list(session_ids), day)
            ids = {r[0] for r in eligible}
            by_session = {sid: [] for sid in ids}
            excluded = 0
            for row in led.execute('SELECT session_id, request_id, kind, outcome, status_code, input_tokens, output_tokens, '
                                   'cached_input_tokens, cache_write_tokens FROM requests'):
                if row[0] in by_session:
                    if row[2] == 'main':
                        by_session[row[0]].append(row)
                    else:
                        excluded += 1
            known = {r[0] for r in state.execute('SELECT id FROM sessions')}
            orphans = sum(1 for sid, in led.execute("SELECT session_id FROM requests WHERE kind='main'") if sid not in known)
            ledger_rows = {sid: led.execute('SELECT count(*) FROM requests WHERE session_id=?', (sid,)).fetchone()[0]
                           for sid in ids}
    except (OSError, sqlite3.Error) as error:
        report['reasons'] = [f'input_error_{type(error).__name__}']
        return report
    except ValueError:
        report['reasons'] = ['input_error_bad_day']
        return report

    sessions, failed_codes = [], Counter()
    sums = {c: {'ledger': 0, 'state': 0, 'sessions': 0} for c in CLASSES}
    expected_total = covered = captured_total = overcounts = gaps = duplicates = failed = zero_ledger = missing_counts = 0
    for ordinal, (sid, _, _, expected, s_in, s_out, s_read, s_write) in enumerate(eligible, 1):
        main = by_session[sid]
        ok = [r for r in main if r[3] == 'success']
        failed += len(main) - len(ok)
        failed_codes.update(str(r[4]) for r in main if r[3] != 'success')
        if expected is None:  # Hermes recorded no count: missing evidence, never 0 and never coverage
            missing_counts += 1
            sessions.append({'session': f'session-{ordinal}', 'expected': None, 'captured': len(ok),
                             'failed_main_diagnostic': len(main) - len(ok), 'api_call_count': 'missing'})
            continue
        dupes = sum(n - 1 for n in Counter(r[1] for r in ok).values() if n > 1)
        ledger_side = {'input': _total([r[5] for r in ok]), 'output': _total([r[6] for r in ok]),
                       'cache_read': _total([r[7] for r in ok]), 'cache_write': _total([r[8] for r in ok])}
        state_side = {'input': _total([s_in, s_read, s_write]), 'output': s_out, 'cache_read': s_read,
                      'cache_write': s_write}
        tokens = {}
        for c in CLASSES:
            ledger_v, state_v = ledger_side[c], state_side[c]
            err = _error(ledger_v, state_v)
            tokens[c] = {'ledger': ledger_v, 'state': state_v, 'error': err}
            if ledger_v is not None and state_v is not None:
                sums[c]['ledger'] += ledger_v
                sums[c]['state'] += state_v
                sums[c]['sessions'] += 1
        expected_total += expected
        captured_total += len(ok)
        covered += min(len(ok), expected)
        gaps += max(expected - len(ok), 0)
        overcounts += max(len(ok) - expected, 0)
        duplicates += dupes
        zero_ledger += ledger_rows[sid] == 0
        sessions.append({'session': f'session-{ordinal}', 'expected': expected, 'captured': len(ok),
                         'gap': max(expected - len(ok), 0), 'overcount': max(len(ok) - expected, 0),
                         'duplicates': dupes, 'failed_main_diagnostic': len(main) - len(ok), 'tokens': tokens})

    aggregate_tokens = {}
    for c, s in sums.items():
        err = _error(s['ledger'], s['state']) if s['sessions'] else 'missing'
        aggregate_tokens[c] = {'ledger': s['ledger'], 'state': s['state'], 'sessions_complete': s['sessions'], 'error': err}
    coverage = covered / expected_total if expected_total else None
    report.update(
        selection={'eligible_sessions': len(eligible), 'open_sessions_not_eligible': open_count,
                   'selected_ids_not_found': unknown},
        sessions=sessions,
        aggregate={'expected': expected_total, 'captured': captured_total, 'covered': covered, 'coverage': coverage,
                   'gap': gaps, 'overcount': overcounts, 'duplicates': duplicates, 'tokens': aggregate_tokens},
        diagnostics={'failed_main_rows': failed, 'failed_status_codes': dict(sorted(failed_codes.items())),
                     'auxiliary_rows_excluded': excluded, 'orphan_main_rows': orphans,
                     'eligible_sessions_without_ledger_rows': zero_ledger})

    reasons = report['reasons']
    if missing_counts:
        reasons.append(f'api_call_count_missing={missing_counts}')
    if not eligible or expected_total < 1:
        reasons.append('no_eligible_session' if not eligible else 'expected_calls_zero')
        report['verdict'] = 'no_evidence'
        return report
    if unknown:
        reasons.append(f'selected_ids_not_found={unknown}')
    if covered < COVERAGE_MIN * expected_total:
        reasons.append(f'coverage_below_{COVERAGE_MIN}')
    if duplicates:
        reasons.append(f'duplicates={duplicates}')
    if overcounts:
        reasons.append(f'overcounts={overcounts}')
    # Judge every session as well as the total: a missing class or an opposite-signed
    # mismatch in one session must not be averaged away by complete sessions elsewhere.
    for c in CLASSES:
        errors = [aggregate_tokens[c]['error']] + [s['tokens'][c]['error'] for s in sessions if 'tokens' in s]
        for kind in ('missing', 'division_by_zero'):
            if kind in errors:
                reasons.append(f'token_{c}_{kind}')
        if any(not isinstance(e, str) and e >= ERROR_MAX for e in errors):
            reasons.append(f'token_{c}_error_at_least_{ERROR_MAX}')
    report['verdict'] = 'fail' if reasons else 'pass'
    return report


EXIT_CODES = {'pass': 0, 'fail': 1, 'no_evidence': 2, 'error': 2}
