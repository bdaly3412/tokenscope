"""Read-only reconciliation of Hermes-accounted successful main calls against the ledger.

Scope: closed sessions, `sessions.api_call_count` vs ledger main/success rows. Failed
attempts and auxiliary rows are diagnostic or excluded; nothing here claims all-attempt
coverage or provider billing accuracy. See docs/pilot-check.md.
"""

from pathlib import Path
import sqlite3
from collections import Counter
from contextlib import ExitStack, closing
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


def _select(state, session_ids, day, include_open=False, since=None, gaps=()):
    """Return (selected closed rows, open count, unknown ids, day-selected sessions started before `since`).

    With include_open, closed and open rows. `since` (epoch seconds) drops day-selected sessions that started
    before observation began (for example before the gateway loaded TokenScope): their early calls were never
    observable, so counting them would report a gap that is not a capture fault. `gaps` [(start, end), ...] are
    windows when observation was off (for example after a rollback); day-selected sessions overlapping one are
    dropped the same way. Explicit ids are kept. Returns a fifth value: sessions dropped for overlapping a gap."""
    cols = 'id, started_at, ended_at, api_call_count, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens'
    found = {}
    for sid in session_ids:
        row = state.execute(f'SELECT {cols} FROM sessions WHERE id=?', (sid,)).fetchone()
        if row:
            found[sid] = row
    unknown = len(set(session_ids)) - len(found)
    before = overlapped = 0
    if day:
        start = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        low, high = start.timestamp(), (start + timedelta(days=1)).timestamp()
        for row in state.execute(f'SELECT {cols} FROM sessions WHERE ended_at>=? AND ended_at<?', (low, high)):
            found[row[0]] = row
        for row in state.execute(f'SELECT {cols} FROM sessions WHERE ended_at IS NULL AND started_at>=? AND started_at<?',
                                 (low, high)):
            found[row[0]] = row
        if since is not None:
            late = {sid: row for sid, row in found.items() if sid in session_ids or (row[1] or 0) >= since}
            before, found = len(found) - len(late), late
        if gaps:
            clear = {sid: row for sid, row in found.items() if sid in session_ids or not any(
                (row[1] or 0) < hi and (row[2] if row[2] is not None else float('inf')) > lo for lo, hi in gaps)}
            overlapped, found = len(found) - len(clear), clear
    rows = sorted(found.values(), key=lambda r: (r[1], r[0]))
    eligible = rows if include_open else [r for r in rows if r[2] is not None]
    return eligible, len(rows) - len(eligible), unknown, before, overlapped


def check(state_db, ledger, session_ids=(), day=None, stop_rule=None, since=None, gaps=()):
    """Return the sanitized report dict; `verdict` is pass|fail|no_evidence|error.

    `ledger` is one path or a list: the first is this profile's own ledger, the rest are the other profiles'
    ledgers. A delegated child running as another profile records its calls in that profile's ledger while
    Hermes keeps its session in the parent's state.db, so captured rows are gathered from every ledger given.

    `stop_rule` (dict of pinned Hermes values) only appends an informational section; it never touches the verdict.
    """
    ledgers = [ledger] if isinstance(ledger, (str, Path)) else list(ledger)
    report = _check(state_db, ledgers, session_ids, day, since, gaps)
    if stop_rule is not None and report['verdict'] != 'error':
        report['stop_rule'] = _stop_rule(state_db, session_ids, day, stop_rule, since)
    return report


def _check(state_db, ledgers, session_ids=(), day=None, since=None, gaps=()):
    report = {'scope': 'hermes_accounted_successful_main_calls_only', 'verdict': 'error', 'reasons': []}
    try:
        with ExitStack() as stack:
            state = stack.enter_context(closing(_open(state_db)))
            leds = [stack.enter_context(closing(_open(path))) for path in ledgers]
            problems = _schema_problems(state, STATE_COLUMNS, 'state')
            for led in leds:
                problems += [p for p in _schema_problems(led, LEDGER_COLUMNS, 'ledger') if p not in problems]
            if problems:
                report['reasons'] = problems
                return report
            eligible, open_count, unknown, before, overlapped = _select(state, list(session_ids), day, since=since,
                                                                        gaps=gaps)
            ids = {r[0] for r in eligible}
            by_session = {sid: [] for sid in ids}
            excluded = 0
            ledger_rows = dict.fromkeys(ids, 0)
            for led in leds:
                for row in led.execute('SELECT session_id, request_id, kind, outcome, status_code, input_tokens, '
                                       'output_tokens, cached_input_tokens, cache_write_tokens FROM requests'):
                    if row[0] in by_session:
                        ledger_rows[row[0]] += 1
                        if row[2] == 'main':
                            by_session[row[0]].append(row)
                        else:
                            excluded += 1
            known = {r[0] for r in state.execute('SELECT id FROM sessions')}
            # Orphans are judged on this profile's own ledger only: rows in other profiles' ledgers belong to
            # sessions in those profiles' state.db (or to this one's, as delegated children).
            orphans = sum(1 for sid, in leds[0].execute("SELECT session_id FROM requests WHERE kind='main'")
                          if sid not in known)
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
                   'selected_ids_not_found': unknown, 'started_before_since': before,
                   'overlapping_unobserved_window': overlapped},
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


# ---- attempt-bound arithmetic: OPERATOR STOP RULE input; nothing here is enforced, counted or part of the verdict ----
# Constants read from installed Hermes (rev caafe5389a) and the DirectSDK plugin; file:line evidence in docs/pilot-check.md.
RELAY_UPSTREAM_PER_REQUEST = 2  # admitted POST + one 401 auth retry (admission.py:887-927); gzip resend is once per process
SUMMARY_REQUESTS = 2            # toolless summary after the iteration cap: one try + one empty retry (chat_completion_helpers.py:2243)
TOOL_TRUNCATION_RETRIES = 4     # same-request re-issues per tool round (turn_truncation.py:413)
# Approved pilot limits (large cap, 2026-12-02): 3x the old 240/day and 60-per-5-minute caps. Operator-checked only;
# override per run with daily_limit / window_limit in the stop-rule parameters (CLI --daily-limit / --window-limit).
DAILY_LIMIT, WINDOW_SECONDS, WINDOW_LIMIT = 720, 300, 180


def attempt_bounds(*, sessions, successes, user_turns, max_turns, api_max_retries, auto_recovery_cycles=0,
                   stream_retries=2, compression_max_attempts=3):
    """Upper bounds on upstream HTTP requests for the pinned profile (DirectSDK route, empty fallback chain).

    k: requests per main-call iteration = Hermes attempts (api_max_retries; nothing resets retry_count under the
    pins) x requests per attempt (one stream request, or `stream_retries + 1` in-stream reconnects, or one stream
    request plus one 5xx unmask re-issue: exclusive branches) x upstream POSTs per request (the relay).
    attempt_upper_bound = k (S + T) + sessions: every iteration beyond S is covered by a persisted role='user' row
    (the turn's own row, a length-continuation nudge, the iteration-summary nudge) or ends the turn; `sessions`
    covers the once-per-process gzip resend. The worst case adds the paths no row covers: same-request tool-call
    truncation re-issues (<= 4 per tool round) and context-overflow compression restarts (<= compression_max_attempts
    per overflow episode, one attempt each). Hermes' max_turns caps iterations per turn, so T x per-turn bound also holds.
    """
    if auto_recovery_cycles != 0:
        raise ValueError('bound only holds with agent.auto_recovery_cycles=0')
    per_attempt = max(stream_retries + 1, 2) * RELAY_UPSTREAM_PER_REQUEST
    k = api_max_retries * per_attempt
    events = successes + user_turns
    per_turn = k * max_turns + SUMMARY_REQUESTS * RELAY_UPSTREAM_PER_REQUEST
    per_turn_overflow = per_turn + per_attempt * compression_max_attempts * (max_turns + 1)
    worst = k * (1 + TOOL_TRUNCATION_RETRIES) * events + per_attempt * compression_max_attempts * events + sessions
    return {'k': k, 'per_turn_bound': per_turn, 'per_turn_bound_with_overflow_restarts': per_turn_overflow,
            'attempt_upper_bound': k * events + sessions,
            'attempt_upper_bound_worst_case': min(worst, user_turns * per_turn_overflow + sessions)}


def _stop_rule(state_db, session_ids, day, params, since=None):
    """Operator stop-rule input from state.db alone: S, T, k and the rolling 5-minute event bound. Never enforced."""
    section = {'label': 'OPERATOR STOP RULE input: the operator applies it; not enforced by code, not an attempt count',
               'parameters': dict(params)}
    params = dict(params)
    daily_limit, window_limit = params.pop('daily_limit', DAILY_LIMIT), params.pop('window_limit', WINDOW_LIMIT)
    try:
        with closing(_open(state_db)) as state:
            # The stop rule is applied during the day, so open sessions count too. S is the larger of Hermes'
            # counter and the session's assistant rows, so a counter that lags in an open session cannot shrink it.
            selected, *_ = _select(state, list(session_ids), day, include_open=True, since=since)
            if _schema_problems(state, {'messages': {'session_id', 'role', 'timestamp'}}, 'state'):
                section['error'] = 'schema_state_messages_missing'
                return section
            per_session, stamps = [], []
            section['open_sessions_included'] = sum(row[2] is None for row in selected)
            for ordinal, row in enumerate(selected, 1):
                sid, calls = row[0], row[3]
                assistant = state.execute("SELECT count(*) FROM messages WHERE session_id=? AND role='assistant'",
                                          (sid,)).fetchone()[0]
                if calls is not None or row[2] is None:
                    calls = max(calls or 0, assistant)
                turns = state.execute("SELECT count(*) FROM messages WHERE session_id=? AND role='user'", (sid,)).fetchone()[0]
                stamps += [t for t, in state.execute("SELECT timestamp FROM messages WHERE session_id=? AND role IN ('user','assistant')", (sid,))]
                per_session.append((f'session-{ordinal}', calls, turns))
    except (OSError, sqlite3.Error) as error:
        section['error'] = f'input_error_{type(error).__name__}'
        return section
    if any(calls is None for _, calls, _ in per_session):
        section['error'] = 'api_call_count_missing'
        return section
    try:
        bounds = [attempt_bounds(sessions=1, successes=c, user_turns=t, **params) for _, c, t in per_session]
        total = attempt_bounds(sessions=len(per_session), successes=sum(c for _, c, _ in per_session),
                               user_turns=sum(t for _, _, t in per_session), **params)
    except (ValueError, TypeError) as error:
        section['error'] = f'unpinned_parameters: {error}'
        return section
    stamps.sort()
    low = widest = 0
    for high, stamp in enumerate(stamps):  # most message rows inside any 300 s window
        while stamp - stamps[low] > WINDOW_SECONDS:
            low += 1
        widest = max(widest, high - low + 1)
    section.update(
        k=total['k'], per_turn_bound=total['per_turn_bound'], sessions_n=len(per_session),
        S=sum(c for _, c, _ in per_session), T=sum(t for _, _, t in per_session),
        per_session=[{'session': label, 'S': c, 'T': t, 'attempt_upper_bound': b['attempt_upper_bound']}
                     for (label, c, t), b in zip(per_session, bounds)],
        attempt_upper_bound=total['attempt_upper_bound'],
        attempt_upper_bound_worst_case=total['attempt_upper_bound_worst_case'],
        daily={'limit': daily_limit, 'stop': total['attempt_upper_bound'] >= daily_limit},
        rolling_window={'seconds': WINDOW_SECONDS, 'limit': window_limit, 'max_user_and_assistant_rows': widest,
                        'window_bound': total['k'] * widest, 'stop': total['k'] * widest > window_limit})
    return section


EXIT_CODES = {'pass': 0, 'fail': 1, 'no_evidence': 2, 'error': 2}
