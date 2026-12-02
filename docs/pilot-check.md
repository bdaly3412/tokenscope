# Pilot check (daily reconciliation)

A read-only check that compares **Hermes-accounted successful main calls** (`state.db` `sessions.api_call_count`) with the TokenScope ledger for **closed** sessions. It is the measurement behind the narrower MVP claim; failed attempts are diagnostic only.

## Invocation

```
python -m tokenscope.cli pilot-check --state-db <state.db> --ledger <ledger.sqlite3> \
    [--session ID ...] [--day YYYY-MM-DD]
```

- `--session` (repeatable) selects sessions by id; `--day` selects sessions whose `sessions.ended_at` falls in that UTC day. Both may be combined (union). No selection = `no_evidence`.
- Both databases are opened with SQLite URI `mode=ro` plus `PRAGMA query_only=1`; the check never writes. Caveat: reading a WAL-mode database read-only can still create transient `-shm`/`-wal` files beside it, so point the check at a copy if the directory must stay untouched.
- Exit codes: `0` pass, `1` fail, `2` `no_evidence` or schema/input error. JSON goes to stdout.

## Output fields

`verdict` (`pass|fail|no_evidence|error`), `reasons[]`, and:

- `selection`: `eligible_sessions`, `open_sessions_not_eligible` (no `ended_at`; never silently passed), `selected_ids_not_found`.
- `sessions[]`: opaque `session-N` labels ordered by `started_at` (no raw session/request ids, prompts, or paths). Per session: `expected` (`api_call_count`), `captured` (ledger `kind='main'`, `outcome='success'`), `gap`, `overcount`, `duplicates`, `failed_main_diagnostic`, and `tokens` per class (`ledger`, `state`, `error`).
- `aggregate`: `expected`, `captured`, `covered`, `coverage` = Σ min(captured, expected) / Σ expected, `gap`, `overcount`, `duplicates`, and per-class `tokens` (`ledger`, `state`, `sessions_complete`, `error`).
- `diagnostics`: `failed_main_rows` and `failed_status_codes` (diagnostic only), `auxiliary_rows_excluded`, `orphan_main_rows` (ledger main rows whose session has no `state.db` row, whole ledger), `eligible_sessions_without_ledger_rows`.

Token classes: `input` (ledger inclusive `input_tokens` vs state `input_tokens + cache_read_tokens + cache_write_tokens`), `output`, `cache_read`, `cache_write`. A NULL on either side makes that class for that session `missing` (error `"missing"`), never 0; missing sessions are left out of the aggregate sum but still fail the run. Class error = |ledger − state| / state, computed per session and over the sum of sessions complete for the class; the run fails if the aggregate **or any single session** is missing or ≥ 1%, so a fault in one session cannot be averaged away by others (including opposite-signed mismatches that cancel in the sum). 0 vs 0 is a recorded agreement (error 0.0; for example a terminal-failure session with 0 expected calls, or a day without cache writes); a non-zero ledger against a zero state value reports `"division_by_zero"` and fails.

A NULL `sessions.api_call_count` is missing evidence: the session is listed with `api_call_count: "missing"`, kept out of coverage, and fails the run (`api_call_count_missing=N`); it is never read as 0.

Duplicates: two or more **success** main rows with the same `(session_id, request_id)`. A failed row sharing a `request_id` with the later successful retry is legitimate and is not a duplicate.

## Verdict rules

`pass` needs all of: ≥1 eligible session and Σ expected ≥ 1; coverage ≥ 95%; zero duplicates; zero overcounts (an overcount in one session never offsets a gap in another); every token class present with error < 1% in the aggregate and in every eligible session; every selected id found; required columns present in both databases. Empty evidence is `no_evidence` (exit 2), a schema/input problem is `error` (exit 2); neither is ever a pass.

## Claim and Not claimed

Claim: for the selected closed sessions, the ledger contains the successful main calls Hermes itself counted, once each, with matching token totals per class.

Not claimed: all-attempt coverage; completeness of failed records (error rows carry NULL usage and are diagnostic only); provider billing accuracy; auxiliary-call coverage (auxiliary rows are excluded, and Hermes excludes them from `sessions` totals). A terminal failure with `api_call_count = 0` contributes no evidence.

Evidence (installed Hermes, loopback fixture only): `tests/test_pilot_check.py`. Expectations are scripted fixture truth, not ledger readings: a two-request tool turn (2 successes), a 503 recovered by retry (1 success + 1 diagnostic failure sharing a request id, not a duplicate), a terminal 400 (0 expected), and a turn with an in-turn auxiliary call (2 successes, auxiliary excluded). Tamper tests run on copies of the real databases.

## Volume limit analysis

Old design: ≤240 main requests/day, ≤60 per rolling 5 minutes (attempts). Successful-call counts (`api_call_count`, ledger success rows) must **not** stand in for attempts: the retry fixture shows 2 HTTP attempts for 1 counted call.

**Conclusion: BLOCKED for an attempt limit that is independently countable and offline-verified.** No Hermes-side attempt counter exists in `state.db`; ledger error rows are not independent (and are diagnostic only). Candidate "user turns (`messages.role='user'`) × per-turn attempt bound":

- Turn counting works: the fixture shows exactly 1 `role='user'` row per scripted turn in all four cases (`test_real_user_turns_are_countable_from_state_db`).
- A per-turn attempt bound does not exist under defaults:
  - Iterations per turn are unlimited by default: `agent.max_turns` default `None` (`hermes_cli/config_defaults.py:67`), `AIAgent(max_iterations=sys.maxsize)` (`run_agent.py:242`, `agent/agent_init.py:2045`), loop gated by `(api_call_count < max_iterations and iteration_budget.remaining > 0) or _budget_grace_call` (`agent/conversation_loop.py:1724-1726`), none of which is finite by default.
  - Per-call retries: `api_max_retries` default 3 (`config_defaults.py:121`, read at `agent/agent_init.py:1275`; loop `while retry_count < max_retries`, `conversation_loop.py:1555`). SDK retries are off for main calls (`agent/agent_runtime_helpers.py:1617-1621`), but `retry_count` is **reset to 0** by credential refresh (`agent/turn_api_error.py:345`), primary-transport recovery (`:388`), fallback activation (`:363`, `:402`) and auto-recovery (`:413`; up to `auto_recovery_cycles` default 5, `config_defaults.py:128`, `agent/turn_recovery_autorecover.py:82-90`). The ceiling depends on the fallback chain length and provider behaviour, none of which the offline fixture exercises beyond one 503 retry and one terminal 400.
  - Auxiliary calls (not wrapped by the loop) keep SDK retries (`agent/auxiliary_client.py:200`), so some attempts never reach any Hermes hook.
- The fixture only shows attempts per turn ≤ 3 for its two scripted failure shapes; that is not a bound for live traffic.

What can be said without overclaiming: an **OPERATOR STOP RULE** (checked by Ben/daily check, nothing enforces it) on *user turns per day* from `state.db` is countable independently, but it limits workload size, not attempts, and must not be reported as an attempt cap. It becomes an attempt ceiling only if the operator also pins `agent.max_turns`, `api_max_retries`, `auto_recovery_cycles` and the fallback chain in the pilot profile (a pilot-profile configuration decision that needs approval and was not made or tested here), and the resulting per-turn formula is verified offline against every reset path above plus the DirectSDK paths that add upstream attempts outside Hermes' retry counter (the streamed-5xx unmask probe and the relay's 401 retry; see [DirectSDK route](directsdk-route.md)). Until then no **ENFORCED HARD LIMIT** exists and none is claimed. The existing 75% `/usage` quota stops are unchanged and remain the controlling stops.
