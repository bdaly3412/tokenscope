# Isolated Observe-only subscription pilot (design, not started)

Status: **no-go for approval. Not approved, not started, no quota spent.** As of 2026-12-02 the MVP claim is narrowed to **coverage of Hermes-accounted successful main calls** (failed attempts are diagnostic only; see [Scope decision](#scope-decision-2026-12-02)). The offline [pilot check](pilot-check.md) for that claim is built and verified, and the DirectSDK route was replayed offline ([route evidence](directsdk-route.md)). The volume policy was resolved later the same day: the owner approved pinning the `ts-pilot` limits, and the resulting per-turn attempt ceiling and operator stop rule were verified offline ([volume limit analysis](pilot-check.md#volume-limit-analysis)). The idle-host latency gate is the remaining offline prerequisite; neither afternoon preflight on 2026-12-02 qualified. This document records the proposed scope, pass/fail criteria, stop conditions, rollback and data handling. Nothing here changes a production profile, permission or collector.

## Scope decision (2026-12-02)

The pilot measures whether the ledger contains every **successful main call that Hermes itself accounted for** (`sessions.api_call_count`), once each, with matching token totals per class. It does **not** claim all-attempt coverage, completeness of failed records, provider billing accuracy, or auxiliary-call coverage. Failed attempts recorded in the ledger are reported as diagnostics only. Where older text below (definitions, criteria, the approval draft) implied attempt coverage, it is superseded by this section and by [pilot-check.md](pilot-check.md).

## Scope

| Item | Value |
| --- | --- |
| Profile | One new isolated Hermes profile, `ts-pilot`, created with `hermes profile create ts-pilot --no-skills` (no clone, no messaging channels, no MCP servers, no gateway). |
| Route claimed | Main-loop model API calls of `ts-pilot` on provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`. Auxiliary calls are recorded but **not** part of the coverage claim. |
| Mode | TokenScope normal Observe. `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset (fixture attribution off). CCE semantic provenance stays unsupported. No enforcement, no transforms. |
| Writers | One. Only one `hermes -p ts-pilot` process at a time (interactive `chat`); no gateway, cron or kanban worker for this profile. |
| Volume caps | **Operator stop rule (verified offline; not an attempt count, not enforced by TokenScope).** `ts-pilot` pins `agent.max_turns: 60`, `agent.api_max_retries: 2`, `agent.auto_recovery_cycles: 0` and `fallback_providers: []` (approved by the owner 2026-12-02). Hermes enforces these per turn, which caps upstream requests at 724 per user turn. Each day the operator runs `tokenscope pilot-check --stop-rule --day <today>` against `ts-pilot` and stops when the day's `attempt_upper_bound` = 12 × (successful calls + user turns) + sessions reaches **240**, or when 12 × (message rows in any 5 minutes) exceeds **60**. Successful-call counts are never used as an attempt count. In practice this allows about 19 calls-plus-turns per day. See [volume limit analysis](pilot-check.md#volume-limit-analysis). |
| Quota guard | Stop for the window if Claude `/usage` shows the current 5-hour window at ≥75% used (≥25% stays free for normal work) or the weekly limit at ≥75%. Requests counts are not converted to a quota percentage: subscription limits are token-weighted and not published per request. |
| Storage | `TOKENSCOPE_MAX_BYTES=67108864` (64 MiB), `TOKENSCOPE_RETENTION_SECONDS=604800`, queue 512, retries 3 — the [single-writer envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) that peaked at 7.0 MB for 240/day. |
| Duration | Three consecutive working days, 09:00–18:00 GMT, beginning only after approval and an idle-host latency pass. Total: at most 720 `attempt_upper_bound` over the three days (3 × 240). |

The workload is the owner's ordinary low-risk interactive use typed into `hermes -p ts-pilot chat`. There is no scripted load and no quota spent purely to generate traffic.

## Independent sources

**Proposed independent source (not sufficient for the current claim).** The pilot profile's own Hermes session store, `…/profiles/ts-pilot/state.db`, is opened read-only. Hermes core writes it; TokenScope never touches it. Per session it records `api_call_count`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` and `ended_at`. The [offline counter check](#pre-flight-blockers-offline-before-approval-is-acted-on) found that `api_call_count` omits failed attempts.

Claude Code transcripts (`~/.claude/projects/**/*.jsonl`) are **not usable** on this route. The DirectSDK provider launches Claude Code with `--no-session-persistence` (`directsdk.py`, line 1201), so these requests write no transcript, and no project folder exists for the provider workdir. The shared Claude login directory (`%USERPROFILE%/.claude`) is never read or written by the pilot tooling.

What the session store cannot do: it comes from the same in-process usage object Hermes receives. Reconciling against it verifies TokenScope's capture, projection, storage and deduplication. It does **not** check Anthropic's metering. No per-request provider-side record is available on this route without modifying the provider plugin, which is out of scope. Claude `/usage` window percentages are logged before and after each session as a coarse sanity record only, with no pass/fail role.

## Definitions (narrowed 2026-12-02; implemented by `tokenscope pilot-check`)

- **Eligible session:** a `ts-pilot` session with `ended_at` set. Open sessions are counted and reported, never passed.
- **Expected calls:** `sessions.api_call_count` (Hermes-accounted successful main calls). NULL is missing evidence, never 0.
- **Captured call:** a ledger row with `kind='main'`, `outcome='success'` and that session's `session_id`. Failed rows are diagnostic only.
- **Coverage** = Σ min(captured, expected) ÷ Σ expected over eligible sessions, so an overcount in one session cannot hide a gap in another. Any overcount fails separately.
- **Reconciliation error**, per class (input = ledger inclusive vs state `input + cache_read + cache_write`; output; cache read; cache write): |ledger − state| ÷ state, judged per session **and** over the sum. NULL on either side is missing and fails.
- **Duplicate:** two or more success main rows with the same `(session_id, request_id)`. A failed row followed by a successful retry with the same logical request id is **not** a duplicate.

Superseded (2026-12-02): "claimed request" as every main-loop attempt, coverage over all attempts, and "a session where captured rows exceed `api_call_count`" as a duplicate (which misflags legitimate retries if failed rows are counted). The pre-flight blocker 2 table below shows why.

## Pass/fail (fixed before start; missing evidence = fail)

| # | Criterion | Pass |
| --- | --- | --- |
| 1 | Coverage of Hermes-accounted successful main calls (not attempts) | ≥95%, with zero overcounts and ≥1 expected call (an empty day is `no_evidence`, not a pass) |
| 2 | Reconciliation error for each of input/output/cache-read/cache-write, in every eligible session and in the sum | <1%; any missing value fails |
| 3 | Duplicates (definition above) | 0 |
| 4 | Latency overhead | 95% CI upper bound < +2% in the fixed 240-pair loopback gate run on an idle host **before** the pilot. The pilot has no off arm, so it **makes no live overhead claim**. In the pilot itself: 0 `dropped` (queue overflow would indicate the nonblocking path saturated). |
| 5 | Unchanged workload outputs | Payloads pass through unchanged. TokenScope only observes hooks and never edits requests or responses. Evidence: loopback on/off arms returned identical outputs (480/480 per arm), and `replay-off` produced identical outputs after rollback. In-pilot: zero TokenScope tracebacks or warnings in `ts-pilot` logs and zero `invalid`/`write_errors`/`maintenance_errors`. Live outputs are not compared, because LLM responses are not deterministic. |

## Pre-flight blockers (offline, before approval is acted on)

1. **Idle-host latency gate: open.** The fixed 240-pair repeat met the statistical threshold (+1.29% upper bound), but CPU exceeded the limit during the run. Two 2026-12-02 afternoon preflights did not qualify (other workloads on the host); no benchmark ran. See the [latency gate record](implementation-plan.md#latency-gate-record).
2. **Counter equivalence: resolved for the narrowed claim (2026-12-02); still failed for all-attempt coverage.** The [pilot check](pilot-check.md) reconciles Hermes-accounted successful main calls. On the real installed-Hermes fixture databases it returns, from scripted fixture truth, 2/2 (two-request turn), 1/1 with one diagnostic 503 row that is not a duplicate (recovered retry), 0 expected with one diagnostic 400 row (terminal failure, contributes no evidence), and 2/2 with the auxiliary row excluded; all four token classes reconcile. Tamper tests on copies (deleted, duplicated, altered and NULL-ed rows; an overcount in one session beside a gap in another; open sessions; empty selection) fail as specified. The original finding, kept for the record:
3. **DirectSDK route: offline replay done; live behaviour unverified.** [directsdk-route.md](directsdk-route.md) drives the real installed adapter, relay and Hermes persistence with a synthetic `claude` and a loopback upstream. Successes and multi-call turns reach `state.db` and the ledger with the expected fields; a 429 and a 400 reach the ledger as failed rows; a streamed 503 is re-issued by Hermes without any hook, so that attempt is invisible to the ledger and `state.db` (consistent with the narrowed claim, fatal to an attempt claim). The DirectSDK `req_…` id never reaches the ledger. Real Claude Code and Anthropic responses are not exercised.
4. **Volume policy: resolved (2026-12-02, after the owner approved the pins).** It is a verified per-turn ceiling enforced by Hermes, plus an operator stop rule computed from `state.db`. 11 offline cases at the pinned values stayed within both bounds: tool turns, a recovered 429, a streamed-503 unmask, 503 and 529 retry exhaustion, a terminal 400, a 401 relay retry, endless tool calls capped at 60, length continuations and a context overflow. Details are in `tests/test_attempt_bound.py` and the [volume limit analysis](pilot-check.md#volume-limit-analysis).

Original counter-equivalence finding (2026-12-02 morning): The installed-Hermes loopback regression test (`test_installed_hermes_session_counter_mapping`, Hermes `caafe5389a`) reads both SQLite stores after closing each disposable session. No requests left the fixture. Token tuples below are `(input, output, cache read, cache write)`; the state input column is **uncached**, while ledger input is **inclusive**.

| Case | Fixture HTTP calls (all kinds) | `sessions.api_call_count` | Ledger main rows (success + error) | Session token totals | Ledger main token sums |
| --- | ---: | ---: | ---: | --- | --- |
| Plain two-request tool turn | 2 | 2 | 2 + 0 | (24, 16, 14, 4) | (42, 16, 14, 4) |
| One 503, recovered by Hermes retry | 2 | 1 | 1 + 1 | (12, 8, 7, 2) | (21, 8, 7, 2) |
| Terminal 400 | 1 | 0 | 0 + 1 | (0, 0, 0, 0) | No usage (`NULL` in the error row) |
| Two main requests and one in-turn auxiliary call | 3 | 2 | 2 + 0 | (24, 16, 14, 4) | (42, 16, 14, 4) |

On this path, `api_call_count` tracks successful main calls, not attempts. The 503 and its successful retry share a logical `request_id`; the terminal 400 is visible only in the ledger. Both error rows have no usage in all four fields. For sessions with reported main usage, compare ledger input to `sessions.input_tokens + cache_read_tokens + cache_write_tokens`; output and both cache columns match as-is. The explicitly invoked auxiliary call contributes neither to the count nor to token totals in `sessions`: its separate `session_model_usage` task row is `(27, 12, 11, 5)` for one call; the auxiliary ledger row has inclusive input `43`.

**Criteria 1–2 were unverifiable as originally defined (all attempts); the narrowed definitions above replace them.** Filtering to success would hide missed failed attempts, and a missing error row can make an incomplete session look complete. The existing duplicate rule also misidentifies a legitimate retry. The fixture proves the token conversion, not a sound independent all-attempt denominator or a way to identify complete sessions. Do not change the claim or count failed rows using the ledger as its own denominator. Next: identify an independent, offline-verifiable attempt record that includes retries and terminal errors.

### Existing evidence sources checked

- **Hermes `agent.log`: not an attempt denominator.** The disposable fixtures log both the recovered 503 and terminal 400. But `agent/turn_api_error.py` can return from recovery after firing the error hook and before `log_api_error_attempt`; counting warning lines would miss those failures. The logs can also contain conversation text and raw error details. Do not copy them into the pilot report.
- **Hermes Relay shared metrics: not independent for this claim.** `hermes_cli/observability/relay_shared_metrics.py` builds model-call metrics from the Hermes API request hooks and groups them by logical request. An exporter would add collection and still not prove that a request missing from the hook stream was counted. No exporter was enabled.

There are two paths forward. **Keep all-attempt coverage:** separately approve a pilot-only, metadata-only reference at the Hermes/provider dispatch boundary, with explicit attempt IDs and guarded DirectSDK replay before any live use. **Keep the no-collector boundary (recommended for the MVP):** separately approve a narrower pilot that measures *accounted successful main calls* against `state.db`. Label failed-attempt rows as diagnostic only; do not claim attempt completeness, provider billing, or failure coverage, and do not use successful-call counts to enforce the existing attempt caps. A narrower design still needs offline DirectSDK-path validation and an explicit, verifiable counting policy for its volume caps. Neither path waives the idle-host latency gate. **The narrower path was adopted on 2026-12-02**; its offline check, DirectSDK replay and volume stop rule are done.

## Stop conditions (any one ends the pilot for the day; items marked † end it entirely)

- †Any TokenScope traceback, `invalid`, `write_errors` or `maintenance_errors` > 0.
- †`dropped` > 0, or a `pilot-check` daily verdict of `fail` (duplicates, overcounts, coverage <95%, token mismatch or missing values) for the previous day's closed sessions.
- †`doctor` integrity not `ok`.
- Operator stop rule: `pilot-check --stop-rule --day <today>` shows the day's `attempt_upper_bound` ≥ 240 or `rolling_window.stop` true (check before each new session and at least hourly while a session is open). The pinned `ts-pilot` limits (`max_turns 60`, `api_max_retries 2`, `auto_recovery_cycles 0`, empty fallback chain) are changed or overridden, or `HERMES_STREAM_RETRIES` is set above 2 (†).
- Claude `/usage` reaches ≥75% for the 5-hour window (resume in the next window) or ≥75% weekly (†).
- Free disk on the profile volume falls below 1 GiB, or the ledger plus sidecars exceed 64 MiB (†).
- A second `ts-pilot` process starts (single-writer violated) (†).
- The owner asks to stop (†).

## Rollback

These are the same steps `tests/offline_install_gate.py rollback` verified on the disposable offline install (disable transaction, config read-back, other profile byte-identical, plugin directory removed, replay with no new rows, `doctor` ok). They must be **rehearsed once on `ts-pilot` before the first live request**, using a replay that needs no quota.

```bash
P="$LOCALAPPDATA/hermes/profiles/ts-pilot"
DB="$P/tokenscope/ledger.sqlite3"
python -m tokenscope.cli --db "$DB" stats > rollback-before.json   # from the TokenScope checkout
# stop every ts-pilot process (exit chat; no gateway is configured)
hermes -p ts-pilot plugins disable tokenscope
grep -A3 '^plugins:' "$P/config.yaml"      # expect tokenscope under disabled, not enabled
rm -rf "$P/plugins/tokenscope"
hermes -p ts-pilot plugins list            # extra visual check, not part of the offline gate
python -m tokenscope.cli --db "$DB" stats  # must equal rollback-before.json after the next chat turn
python -m tokenscope.cli --db "$DB" doctor # integrity ok
```

The rollback touches nothing outside `ts-pilot`. The offline gate also asserted that the other profile's config and ledger stayed byte-identical.

## Retention and erasure

| Data | Handling |
| --- | --- |
| Aggregate pilot report (counts, percentages, criteria verdicts; no request/session IDs, no content) | Committed to this repo. |
| Ledger `profiles/ts-pilot/tokenscope/` (metadata: IDs, model, timing, token counts; no prompts or outputs) | Kept ≤7 days after the last pilot day for audit, then deleted as a whole directory with SQLite sidecars after all readers and writers stop. A SQLite-aware backup taken pre-flight is deleted at the same time. |
| `ts-pilot` profile, including its `state.db` (contains conversation content) | Deleted with `hermes profile delete -y ts-pilot` once the report is accepted. |
| Claude `/usage` snapshots | Percentages only, in the report. |

File deletion is not secure erasure. Pruning inside the ledger is not erasure either (see [disk and replay guarantees](ledger-pilot.md#disk-and-replay-guarantees)).

## Not claimed

The pilot does not claim live provider-path latency overhead, Anthropic billing accuracy, auxiliary-call coverage, multi-writer or gateway behaviour, production ACLs, disk-full or power-loss safety, CCE provenance, savings or efficiency. It also does not claim behaviour for any profile, provider or model other than `ts-pilot` / DirectSDK / `claude-sonnet-5-5`.

## Approval request (draft for the owner) — NOT SENDABLE

**Decisive blocker:** the idle-host latency gate is still open. Neither 2026-12-02 afternoon preflight found a 30-minute window below 15% CPU, so the fixed 240-pair run did not launch. Every other offline prerequisite listed below is verified. No start date is proposed until the gate passes.

**Single highest-value next action:** reserve the host. Pause scheduled agent work (gateway one-shots, cron, other benchmark runs) for about 75 minutes, then run the scratch runner once. The pass rule is fixed in advance: exit 0; numeric CPU readings within 15 s before launch and after exit; no gap over 15 s; every rolling 5-minute mean below 15%; 95% CI upper bound strictly below +2%. If it passes, fill in the blanks below. The proposed start is the next working day after approval, if approval is given on the day the draft is sent; a later approval moves the start to the first working day after that approval.

> **Request: three-day isolated TokenScope Observe-only pilot**
>
> **Profile:** `ts-pilot` (already created and parked; no live traffic yet). Provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`, shared Claude Max 5x login, `max_concurrent: 1`, `extra_usage: stop`. Pinned: `agent.max_turns: 60`, `agent.api_max_retries: 2`, `agent.auto_recovery_cycles: 0`, `fallback_providers: []`. No gateway, MCP, channels, cron or kanban. No production profile or permission changes.
>
> **Quota and window:** three consecutive working days, 09:00–18:00 GMT, starting on ___.
> - Volume is limited by the operator stop rule from `tokenscope pilot-check --stop-rule --day <today>`. Stop for the day when 12 × (successful calls + user turns) + sessions reaches 240, or when 12 × message rows in any 5 minutes exceeds 60. That allows about 19 calls-plus-turns per day, and at most 720 bounded attempts in total.
> - Hermes enforces the per-turn ceiling (724 upstream requests per turn, given the pins). The daily and 5-minute rules are operator-checked.
> - Usage also pauses in any 5-hour window where `/usage` reaches 75%, and the pilot ends if the weekly limit reaches 75%.
> - All traffic is my own normal interactive use; there is no synthetic load.
>
> **What is measured:**
> - Coverage of Hermes-accounted successful main calls against `state.db` `sessions.api_call_count` (pass ≥95%, zero overcounts).
> - Per-class token reconciliation in every closed session and in total (pass <1%; missing values fail).
> - Duplicate successful rows (pass 0).
> - TokenScope drops and errors (pass 0).
>
> Failed attempts are diagnostics only. Everything is checked daily with `tokenscope pilot-check`. Latency is not measured live; it is gated beforehand by the idle-host loopback run (95% CI upper bound < +2%; result: ___).
>
> **Risks:**
> - Shares the Max 5x quota with normal work. Mitigated by the 75% stop and the stop rule.
> - A TokenScope fault could add errors to `ts-pilot` sessions; it cannot change requests or responses.
> - The ledger stores request metadata (IDs, timings, token counts) for up to 7 days after the pilot.
> - `ts-pilot`'s `state.db` holds conversation content until the profile is deleted.
> - The independent source shares Hermes' usage parsing, so a Hermes-side parsing error would go undetected.
>
> **Not claimed:** all-attempt coverage, completeness of failed records, live latency overhead, billing accuracy, auxiliary-call coverage, savings, or anything outside `ts-pilot`.
>
> **Rollback:** the commands above. Disable, remove and read-back were rehearsed on `ts-pilot` on 2026-12-02. The replay step needs one live turn and runs before day 1.
>
> **Retention:** the aggregate report is kept; the ledger is deleted ≤7 days after the pilot; the profile is deleted after the report.
>
> Approve: yes / no / change limits to ___.

## Pre-flight checklist

- [ ] Idle-host latency gate passed (95% CI upper bound < +2%, host load low throughout, no pooling). *2026-12-02: two afternoon preflights did not qualify.*
- [x] Narrowed counter check verified offline: on real installed-Hermes fixture databases, `tokenscope pilot-check` matches scripted fixture truth (two-request turn, recovered retry, terminal failure, auxiliary call) and fails every tamper case (`tests/test_pilot_check.py`). All-attempt counter equivalence remains unverified and is no longer claimed.
- [x] DirectSDK route replayed offline with the real adapter, relay and Hermes persistence, a synthetic `claude` and a loopback upstream (`tests/test_directsdk_route.py`). Live Claude Code and Anthropic behaviour are unverified.
- [x] Volume policy: pins approved and set in `ts-pilot`. The per-turn ceiling and operator stop rule were verified offline in 11 cases (`tests/test_attempt_bound.py`).
- [ ] Written approval received for the exact profile, limits and window above.
- [ ] Host idle at start: no benchmark, power run or other heavy job; CPU under 15% for 5 minutes, sampled every 10 s.
- [x] `ts-pilot` created (`--no-skills --no-alias --no-credentials`; logins shared with default). `config.yaml` read back: provider and model, pins, `max_concurrent: 1`, `extra_usage: stop`, no MCP servers, no cron, gateway parked (`gateway.parked`). DirectSDK plugin copied byte-identical from the tested install. TokenScope installed per [core install](core.md#install-and-remove) and byte-identical to `7bc8c96`. `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset; storage defaults (64 MiB, 7 days).
- [ ] Rollback rehearsed on `ts-pilot`. *Partly done 2026-12-02: disable, read back (`tokenscope` under `disabled`), plugin directory removed, `plugins list` without TokenScope, and the default profile's `config.yaml` byte-identical; then reinstalled and re-enabled. The replay/`stats`/`doctor` step needs one live turn (quota) and is still owed before day 1.*
- [ ] Ledger backup: a SQLite-aware copy (`sqlite3 "$DB" ".backup '$DB.bak'"`) taken before day 1 and after each day.
- [ ] Disk budget: at least 1 GiB free on the profile volume; 64 MiB admission cap set.
- [ ] Baseline `/usage` recorded; 5-hour window below 50% at start.
- [x] Daily check script ready: `python -m tokenscope.cli pilot-check --state-db … --ledger … --day YYYY-MM-DD [--stop-rule]` ([pilot-check.md](pilot-check.md)); read-only, sanitized JSON, exit 0/1/2.
