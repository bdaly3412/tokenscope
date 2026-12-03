# Pilot check (daily reconciliation)

A read-only check that compares **Hermes-accounted successful main calls** (`state.db` `sessions.api_call_count`) with the TokenScope ledger for **closed** sessions. It is the measurement behind the narrower MVP claim; failed attempts are diagnostic only.

## Invocation

```
python -m tokenscope.cli pilot-check --state-db <state.db> --ledger <ledger.sqlite3> \
    [--session ID ...] [--day YYYY-MM-DD] [--stop-rule [--max-turns 60 --api-max-retries 2 \
    --auto-recovery-cycles 0 --stream-retries 2 --compression-max-attempts 3]]
```

- `--ledger` may be repeated: this profile's ledger first, then other profiles' ledgers. A delegated child running as another profile records its calls in that profile's ledger while Hermes keeps its session in the parent's `state.db`. Orphans are counted on the first ledger only.
- `--since EPOCH` (with `--day`) skips sessions that started before observation began; their count is reported as `selection.started_before_since`. Explicit `--session` ids are never filtered.
- `--session` (repeatable) selects sessions by id; `--day` selects sessions whose `sessions.ended_at` falls in that UTC day. Both may be combined (union). No selection = `no_evidence`.
- Both databases are opened with SQLite URI `mode=ro` plus `PRAGMA query_only=1`; the check never writes. Caveat: reading a WAL-mode database read-only can still create transient `-shm`/`-wal` files beside it, so point the check at a copy if the directory must stay untouched.
- `--stop-rule` appends an informational `stop_rule` section (see Volume limit analysis). It reads `state.db` `messages` too, never changes `verdict`, reasons or the exit code, and its flags default to the pinned pilot values.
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

**Result: VERIFIED offline as an OPERATOR STOP RULE input under the pinned pilot profile; there is no countable attempt counter and no enforced daily/5-minute limit.** What Hermes enforces is a per-turn ceiling; everything else is operator-checked.

### Pins (ts-pilot profile `config.yaml`; approved by the owner)

```yaml
agent:
  max_turns: 60            # config_defaults.py:67 (default null = unlimited); cli_init_mixin.py:305 -> cli_agent_setup_mixin.py:695 AIAgent(max_iterations=)
  api_max_retries: 2       # config_defaults.py:121 (default 3); read agent_init.py:1275 (floored at 1)
  auto_recovery_cycles: 0  # config_defaults.py:128 (default 5); agent_init.py:1282; 0 disables the ladder
fallback_providers: []     # config_defaults.py:25; chain = get_fallback_chain, fallback_config.py:139-156
```

Empty fallback chain = `fallback_providers: []` **and** no legacy top-level `fallback_model` (both are merged, `fallback_config.py:150`; entries need `provider` and `model`, `agent_init_fallback.py:11-19`). `delegation.fallback_providers` (`config_defaults.py:1287`) is for subagents only. `tests/test_attempt_bound.py` asserts the pins reach the agent: `_api_max_retries=2`, `_auto_recovery_cycles=0`, `_fallback_chain=[]`, `max_iterations=60`.

### Formula

- **k** = requests per main-call iteration = `api_max_retries` × requests per Hermes attempt × upstream POSTs per request = 2 × 3 × 2 = **12**.
  - Hermes attempts per iteration ≤ `api_max_retries` because nothing resets `retry_count` under the pins (table below).
  - Requests per attempt = `max(HERMES_STREAM_RETRIES + 1, 2)` = 3: in-stream reconnects (`chat_completion_helpers.py:3656-3680`, env var, default 2; transient httpx/timeout/empty-stream errors only) and the one non-streaming unmask re-issue for a streamed 5xx (`:3585-3631`, one per 60 s per agent, `:75`, `:3608-3611`; invisible to every hook) are exclusive branches.
  - Upstream POSTs per request = 2: the relay admits one POST and one 401 `authentication_error` retry (`admission.py:887-908`, `auth_retry_used`); later POSTs are answered locally with `HERMES_MODEL_ADMISSION_CONSUMED` and never go upstream (`:918-927`).
- **B** (per turn) = k × `max_turns` + 2 × 2 (the toolless iteration-summary request after the cap: one try + one empty retry, non-streaming, `turn_finalizer.py:132-164`, `chat_completion_helpers.py:2239`) = 12 × 60 + 4 = **724**. No grace call exists under an empty chain: `_budget_grace_call` is only set after a fallback activation (`turn_truncation.py:663`). With compression restarts (refunded iterations, `turn_iteration_prep.py:487`) the ceiling is B + 6 × `compression.max_attempts` (3) × 61 = 1822.
- **Data-dependent session bound** `attempt_upper_bound = k × (S + T) + n`, with S = `sessions.api_call_count`, T = `messages.role='user'` rows, n = sessions (once-per-process gzip resend, `admission.py:47-52`, `:971`, only toward `api.anthropic.com`).

**Correction to "at most one non-successful iteration per turn".** That is false in general; what holds is that every non-successful iteration is either terminal or covered by a persisted `role='user'` row:

- Retry exhaustion, terminal 4xx and the 401 path end the turn (the turn's own user row covers that iteration). Retries inside an iteration are inside k.
- A `finish_reason=length` reply is handled before usage is recorded (`turn_response_check.py:176-197`, `record_response_usage` at `:201`) so it is **not** in `api_call_count`, but each continuation appends a persisted user nudge row (`turn_truncation.py:335`, cap n < 4) and the summary request appends one too: fixture `max_tokens continuation x2` = 3 upstream, S=1, T=3.
- Not covered by a row, so excluded from `attempt_upper_bound` and reported in `attempt_upper_bound_worst_case`: same-request truncated-tool-call re-issues (≤ 4 per tool round, `turn_truncation.py:413`, reset `turn_tool_round.py:202`) and context-overflow compression restarts (refunded iteration, one attempt each, ≤ `compression.max_attempts` per episode: `turn_overflow.py:121-124`, `config_defaults.py:596`, `agent_init.py:1887`). Worst case = min(k × 5 × (S+T) + 6 × 3 × (S+T) + n, T × (B + overflow) + n). Not exercised offline except one overflow restart (2 upstream, S=1, T=1).

### Paths that could add attempts (each bounded, or excluded with a reason)

| path | extra attempts under the pins | evidence |
|---|---|---|
| fallback activation (resets `retry_count`) | 0: chain empty, `try_activate_fallback` returns False | `turn_api_error.py:363,402`; `chat_completion_helpers.py:1997-1998` |
| auto-recovery ladder (resets `retry_count`) | 0: `ladder_eligible` false when cycles ≤ 0 | `turn_api_error.py:413`; `turn_recovery_autorecover.py:54-62` |
| primary transport recovery (resets `retry_count`) | 0 for DirectSDK: only httpx/openai exception names qualify, `ClaudeAPIError` is a `RuntimeError`; if it applied it would be one extra `api_max_retries` block | `turn_api_error.py:384-388`; `agent_runtime_helpers.py:741,1040` |
| provider credential refresh (resets `retry_count`) | 0: needs a profile overriding `refresh_runtime_credentials`/`is_stale_credential_error`; the DirectSDK plugin has neither (grep) | `turn_api_error.py:332-346`; `conversation_loop.py:378-386` |
| credential-pool rotation / auth refresh (no `retry_count` change) | 0 with the single Claude login assumed (**operator-checked**); otherwise ≤ 2 refreshes per entry (`_MAX_AUTH_REFRESH_ATTEMPTS`) plus one rotation per other pool entry | `agent_runtime_helpers.py:558`; `credential_auth_recovery.py:22` |
| one-shot content repairs (reasoning-field/thinking-signature/reasoning-mandatory/402-clamp/image strips) | ≤ 1 each per iteration, each needs a distinct matching 4xx body; **not in k** (bounded, not exercised; operator may add attempts per iteration) | `turn_recovery.py:237-331,463,603,654-799` |
| streamed-5xx unmask re-issue | ≤ 1 per attempt (inside k) | `chat_completion_helpers.py:3585-3631` |
| invalid-response retries | inside `api_max_retries` | `turn_response_check.py:291-313` |
| max-tokens continuation | iterations capped by `max_turns`, covered by user nudge rows | see above |
| empty-response / tool-validation retries | after usage is recorded, so counted in S and capped by `max_turns` | `turn_empty_response.py:124-127` |
| relay 401 retry | ≤ 1 upstream POST per request (inside k) | `admission.py:887-908` |
| relay denied retries | 0 upstream (answered locally) | `admission.py:918-927` |
| relay gzip resend | ≤ 1 per process, api.anthropic.com only (the `+ n` term) | `admission.py:47-52,962-972` |
| iteration-cap summary | ≤ 2 requests per capped turn (in B) | `turn_finalizer.py:164`; `chat_completion_helpers.py:2239` |
| budget grace call | 0 with empty chain | `turn_truncation.py:663` |

`HERMES_STREAM_RETRIES` is an environment variable, not a config pin; the operator must not set it above 2 (the check's `--stream-retries` parameter must match).

### Offline verification (`tests/test_attempt_bound.py`)

Disposable home with exactly the pins, installed Hermes, installed DirectSDK plugin, synthetic `claude.cmd`, loopback upstream whose own request count is the truth. Every case asserts upstream ≤ `attempt_upper_bound` and ≤ T × B. Last run (`33 passed` with `test_pilot_check.py` and `test_directsdk_route.py`):

| case | upstream HTTP | S | T | k(S+T)+n | T×B |
|---|---|---|---|---|---|
| tool turn (2 calls) + second turn | 3 | 3 | 2 | 61 | 1448 |
| recovered 429 retry | 2 | 1 | 1 | 25 | 724 |
| streamed 503 -> unmask re-issue | 2 | 1 | 1 | 25 | 724 |
| retry exhaustion, all 503 (stream, unmask, stream) | 3 | 0 | 1 | 13 | 724 |
| retry exhaustion, all 529 | 3 | 0 | 1 | 13 | 724 |
| terminal 400 | 1 | 0 | 1 | 13 | 724 |
| 401 + native re-issue (relay auth retry) | 2 | 0 | 1 | 13 | 724 |
| 503 + native re-issue (denied by relay) | 2 | 1 | 1 | 25 | 724 |
| endless tool calls (cap holds at 60, plus 2 summary requests) | 62 | 60 | 2 | 745 | 1448 |
| max_tokens continuation x2 | 3 | 1 | 3 | 49 | 2172 |
| context-overflow 400 then success | 2 | 1 | 1 | 25 | 724 |

### OPERATOR STOP RULE (the operator runs the check; nothing enforces it)

`pilot-check --stop-rule` reports S, T, k, per-session and daily `attempt_upper_bound` (labelled as an operator stop-rule input, **not an attempt count**), and the rolling-window figure. Stop the pilot day when:

1. the day's `attempt_upper_bound` ≥ 720 (`--daily-limit`, default 720: the approved large cap, three times the old 240/day; selected with `--day` or all `--session`s of the day). Because the rule is applied during the day, the stop-rule section also counts **open** sessions (`open_sessions_included`), and for every session uses S = max(`api_call_count`, assistant rows) so a counter that lags in a running session cannot shrink the bound. The pass/fail verdict still uses closed sessions only. Or
2. in any rolling 5 minutes, k × (user + assistant message rows) > 180 (`--window-limit`, default 180, three times the old 60). This is the closest countable form: the requested "user-turn timestamps × B ≤ 60" cannot work because B = 724 ≫ 60 (a single legitimate turn would already trip it). Message timestamps come from `state.db`; assistant rows over-count successes slightly (continuation fragments), which errs on the side of stopping.

With k = 12 the daily rule trips at S + T ≈ 60 and the 5-minute rule at 16 message rows. The owner chose this large cap over the old 240/60 caps (S + T ≈ 20, 5 rows) to gather enough calls for the coverage and reconciliation criteria; the 75% `/usage` stops remain the quota protection. Lower `api_max_retries`/`HERMES_STREAM_RETRIES` shrinks k.

### Enforced by code vs operator-checked

- **ENFORCED HARD LIMIT (Hermes, per turn):** `agent.max_turns` caps main-call iterations (`conversation_loop.py:1724-1726`, `turn_iteration_prep.py:402-416`), `api_max_retries` caps attempts per iteration, the empty chain and `auto_recovery_cycles: 0` remove the resets. Together they give the per-turn ceiling B. Enforced only while the ts-pilot `config.yaml` carries the pins; TokenScope neither reads nor guards that file.
- **OPERATOR-CHECKED:** the daily 720 and rolling-5-minute (180) rules, the single-login assumption, no `HERMES_STREAM_RETRIES` override, and the exclusion of the two uncovered worst-case paths. `attempt_upper_bound` is an arithmetic ceiling from successful-call and user-turn counts, never a count of attempts, and the check does not change its verdict. The existing 75% `/usage` quota stops are unchanged and remain the controlling stops.
- **Unbounded:** none found. Bounded but not exercised offline: pool rotation with several logins, one-shot content repairs, tool-call truncation re-issues, repeated overflow restarts, the gzip resend (needs api.anthropic.com), a real Claude Code's own retry behaviour (synthetic `claude` only).
