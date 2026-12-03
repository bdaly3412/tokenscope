# Isolated Observe-only subscription pilot (design, not started)

Status: **running since 2026-12-02 16:13 UTC on the owner's default profile, fully automated (see [Pilot as run](#pilot-as-run-started-2026-12-02-1613-utc-approved-by-the-owner)).** The `ts-pilot` design below was not used. As of 2026-12-02 the MVP claim is narrowed to **coverage of Hermes-accounted successful main calls** (failed attempts are diagnostic only; see [Scope decision](#scope-decision-2026-12-02)). The offline [pilot check](pilot-check.md) for that claim is built and verified, and the DirectSDK route was replayed offline ([route evidence](directsdk-route.md)). The volume policy was resolved later the same day: the owner approved pinning the `ts-pilot` limits, and the resulting per-turn attempt ceiling and operator stop rule were verified offline ([volume limit analysis](pilot-check.md#volume-limit-analysis)). The idle-host latency gate passed on 2026-12-02 (+0.28%, 95% interval −0.30% to +1.57%, host idle throughout). This document records the proposed scope, pass/fail criteria, stop conditions, rollback and data handling. Nothing here changes a production profile, permission or collector.

## Pilot as run (started 2026-12-02 16:13 UTC; approved by the owner)

The owner approved a fully automated pilot covering **their normal work in every Hermes profile**, all day whenever the computer is on, for 2026-12-02 to 2026-12-04 (UTC days). The default profile started at 16:13 UTC. The other 23 profiles were added the same afternoon; each starts at its own first observed call. Every profile is judged separately and rolls back on its own. `ts-pilot` is excluded and stays parked. This replaces the `ts-pilot` design below.

- **Install:** TokenScope (Observe only) is in `%LOCALAPPDATA%/hermes/plugins/tokenscope`, byte-identical to the release. `hermes plugins enable tokenscope` hot-loaded its hooks into the running gateway, so no restart was needed. Its first observed call was at 16:13 UTC. The only change to `config.yaml` is the one added `plugins.enabled` entry.
- **No extra quota.** TokenScope only observes calls the owner was making anyway. The `ts-pilot` pins and stop-rule caps do not apply to the default profile, and they are not needed: the pilot generates no traffic. Claude's own `/usage` limits apply as usual.
- **Rollback, rehearsed live on 2026-12-02:**
  - `hermes plugins disable tokenscope` stopped recording at once; no rows were written for about 25 s of live calls.
  - Re-enabling resumed recording, and `config.yaml` was byte-identical to the enabled copy.
  - The disposable offline-install rollback gate (`tests/offline_install_gate.py`) was also run.
- **Automation (Hermes cron, script-only, no model calls):**
  - *Watchdog, hourly:* checks ledger health (dropped, invalid, write or maintenance errors; integrity; WAL). On any problem it disables TokenScope and reports.
  - *Daily, 23:55 UTC:* takes a SQLite backup of the ledger (7 kept), then runs that day's `pilot-check --day D --since <first observed call>` and saves the JSON. A `fail` verdict disables TokenScope and reports.
  - *Final, 2026-12-05 08:00 UTC:* gives the aggregate verdict across the three days.
  - The scripts are [`scripts/tokenscope_pilot.py`](../scripts/tokenscope_pilot.py), tested by `tests/test_pilot_automation.py`.
- **`--since`:** sessions that began before TokenScope's first observed call (including long-lived desktop sessions) had unobserved calls. The check skips them and reports the count (`started_before_since`), so they never fail the pilot and never pass it silently.
- **Finding: hot-reload race on install (coder profile, 2026-12-02 16:31:58 UTC).**
  - Enabling TokenScope in a profile served by the running multiplexed gateway reloaded the plugin twice within about a second.
  - For a moment, two observer instances held the same ledger. One logged "ledger busy" and counted one write error and one maintenance error. An old instance's shutdown also timed out.
  - The watchdog caught it on its first pass and rolled back the coder profile only.
  - The fault came before coder's first recorded call (16:32:56), which was captured correctly, and no other profile was affected.
  - The faulty ledger was kept as evidence. Coder was re-enabled on a fresh ledger at 16:36 UTC, and its pilot window starts there.
  - This is a real product issue for **installing into a live gateway**, recorded here rather than hidden. Fix candidates are a cross-instance lock on ledger open and a hand-off on reload; the next release should test reload under contention.
- **Night 1 (2026-12-02): false rollback, corrected.**
  - The nightly check failed the default profile at 74% coverage (37/50) and rolled it back at 23:55 UTC.
  - Cause: a bug in the check, not in capture. A delegated child ran as the `coder` profile, so TokenScope recorded its 13 main calls (plus 1 auxiliary call) in coder's ledger. Hermes kept the child's session in the default profile's `state.db`, and the check only searched the profile's own ledger.
  - Fix: `pilot-check` now accepts several `--ledger`s (own first). The automation searches every profile's ledger. Orphans are still judged on the own ledger only.
  - Re-check of 2026-12-02 with the fix: **default PASS, 50/50 successful main calls, 0.00% error on all four token classes; reviewer PASS, 1/1.**
  - The default profile was re-enabled at 09:46 UTC on 2026-12-03 (`tokenscope_pilot.py resume`). The off window, 23:55 to 09:46 UTC, is recorded, and sessions overlapping it are skipped (`overlapping_unobserved_window`), not counted as gaps.
  - The rollback itself behaved as designed.
- **Pass criteria are unchanged** (coverage ≥95% of Hermes-accounted successful main calls, per-class token error <1% in every session and in total, zero duplicates and overcounts, no TokenScope errors).
- **Coverage gaps:** auxiliary calls and failed attempts are outside the claim. Specialist one-shots (`hermes -p <profile>`) are covered through their own profile's ledger and `state.db`. Profiles on non-Claude routes (growth and ops on OpenCode Go) are observed for the first time in this pilot and reported separately.

## Scope decision (2026-12-02)

The pilot measures whether the ledger contains every **successful main call that Hermes itself accounted for** (`sessions.api_call_count`), once each, with matching token totals per class. It does **not** claim all-attempt coverage, completeness of failed records, provider billing accuracy, or auxiliary-call coverage. Failed attempts recorded in the ledger are reported as diagnostics only. Where older text below (definitions, criteria, the approval draft) implied attempt coverage, it is superseded by this section and by [pilot-check.md](pilot-check.md).

## Scope

| Item | Value |
| --- | --- |
| Profile | One new isolated Hermes profile, `ts-pilot`, created with `hermes profile create ts-pilot --no-skills` (no clone, no messaging channels, no MCP servers, no gateway). |
| Route claimed | Main-loop model API calls of `ts-pilot` on provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`. Auxiliary calls are recorded but **not** part of the coverage claim. |
| Mode | TokenScope normal Observe. `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset (fixture attribution off). CCE semantic provenance stays unsupported. No enforcement, no transforms. |
| Writers | One. Only one `hermes -p ts-pilot` process at a time (interactive `chat`); no gateway, cron or kanban worker for this profile. |
| Volume caps | **Operator stop rule (verified offline; not an attempt count, not enforced by TokenScope).** `ts-pilot` pins `agent.max_turns: 60`, `agent.api_max_retries: 2`, `agent.auto_recovery_cycles: 0` and `fallback_providers: []` (approved by the owner 2026-12-02). Hermes enforces these per turn, which caps upstream requests at 724 per user turn. Each day the operator runs `tokenscope pilot-check --stop-rule --day <today>` against `ts-pilot` and stops when the day's `attempt_upper_bound` = 12 × (successful calls + user turns) + sessions reaches **720**, or when 12 × (message rows in any 5 minutes) exceeds **180** (the large cap the owner chose on 2026-12-02; three times the old 240/60). Successful-call counts are never used as an attempt count. In practice this allows about 60 calls-plus-turns per day; most calls succeed first time, so real upstream requests are typically far fewer. See [volume limit analysis](pilot-check.md#volume-limit-analysis). |
| Quota guard | Stop for the window if Claude `/usage` shows the current 5-hour window at ≥75% used (≥25% stays free for normal work) or the weekly limit at ≥75%. Requests counts are not converted to a quota percentage: subscription limits are token-weighted and not published per request. |
| Storage | `TOKENSCOPE_MAX_BYTES=67108864` (64 MiB), `TOKENSCOPE_RETENTION_SECONDS=604800`, queue 512, retries 3 — the [single-writer envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) that peaked at 7.0 MB for 240/day. |
| Duration | Three consecutive working days, 09:00–18:00 GMT, beginning only after approval and an idle-host latency pass. Total: at most 2,160 `attempt_upper_bound` over the three days (3 × 720). |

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

1. **Idle-host latency gate: passed (2026-12-02, 15:15–15:50 GMT; [report](../benchmarks/reports/observe-loopback-idle-240-repeat2.json)).** Earlier history: The fixed 240-pair repeat met the statistical threshold (+1.29% upper bound), but CPU exceeded the limit during the run. Two 2026-12-02 afternoon preflights did not qualify (other workloads on the host); no benchmark ran. See the [latency gate record](implementation-plan.md#latency-gate-record).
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
- Operator stop rule: `pilot-check --stop-rule --day <today>` shows the day's `attempt_upper_bound` ≥ 720 or `rolling_window.stop` true (check before each new session and at least hourly while a session is open). The pinned `ts-pilot` limits (`max_turns 60`, `api_max_retries 2`, `auto_recovery_cycles 0`, empty fallback chain) are changed or overridden, or `HERMES_STREAM_RETRIES` is set above 2 (†).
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

## Approval request (draft for the owner) — READY, NOT SENT

All offline prerequisites are verified (checklist below). This draft has not been sent or approved, and no live traffic has run. **Proposed start:** Thursday 2026-12-03, if approved on Wednesday 2026-12-02. Pilot days would then be Thu 3, Fri 4 and Mon 7 December 2026. A later approval moves the start to the first working day after approval.

> **Request: three-day isolated TokenScope Observe-only pilot**
>
> **Profile:** `ts-pilot` (created; gateway parked; no live traffic yet). Provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`, shared Claude Max 5x login, `max_concurrent: 1`, `extra_usage: stop`. Pinned: `agent.max_turns: 60`, `agent.api_max_retries: 2`, `agent.auto_recovery_cycles: 0`, `fallback_providers: []`. No gateway, MCP, channels, cron or kanban. No production profile or permission changes.
>
> **Quota and window:** three consecutive working days, 09:00–18:00 GMT, starting Thursday 2026-12-03 if approved on 2026-12-02 (otherwise the first working day after approval).
> - **Large cap.** Stop for the day when `tokenscope pilot-check --stop-rule --day <today>` reports `attempt_upper_bound` = 12 × (successful calls + user turns) + sessions ≥ **720**, or when 12 × (message rows in any 5 minutes) > **180**.
> - That allows about 60 calls-plus-messages per day, and at most 2,160 bounded attempts in total.
> - Hermes enforces the per-turn ceiling (724 upstream requests per turn, given the pins). The daily and 5-minute rules are operator-checked.
> - Usage pauses in any 5-hour window where `/usage` reaches 75%, and the pilot ends if the weekly limit reaches 75%.
> - All traffic is my own normal interactive use; there is no synthetic load.
>
> **What is measured:**
> - Coverage of Hermes-accounted successful main calls against `state.db` `sessions.api_call_count` (pass ≥95%, zero overcounts).
> - Per-class token reconciliation in every closed session and in total (pass <1%; missing values fail).
> - Duplicate successful rows (pass 0).
> - TokenScope drops and errors (pass 0).
>
> Failed attempts are diagnostics only. Everything is checked daily with `tokenscope pilot-check`. Latency is not measured live. The idle-host loopback gate passed beforehand: +0.28%, 95% interval −0.30% to +1.57% (limit +2%).
>
> **Risks:**
> - Shares the Max 5x quota with normal work. Mitigated by the 75% stops and the stop rule.
> - A TokenScope fault could add errors to `ts-pilot` sessions; it cannot change requests or responses.
> - The ledger stores request metadata (IDs, timings, token counts) for up to 7 days after the pilot.
> - `ts-pilot`'s `state.db` holds conversation content until the profile is deleted.
> - The independent source shares Hermes' usage parsing, so a Hermes-side parsing error would go undetected.
>
> **Not claimed:** all-attempt coverage, completeness of failed records, live latency overhead, billing accuracy, auxiliary-call coverage, savings, or anything outside `ts-pilot`.
>
> **Rollback:** the commands above. Disable, remove and read-back were rehearsed on 2026-12-02. The replay/`stats`/`doctor` step runs after the first live turn on day 1.
>
> **Retention:** the aggregate report is kept; the ledger is deleted ≤7 days after the pilot; the profile is deleted after the report.
>
> Approve: yes / no / change limits to ___.

## Pre-flight checklist

- [x] Idle-host latency gate passed (95% CI upper bound < +2%, host load low throughout, no pooling): +0.28%, −0.30% to +1.57%, 0 of 179 windows ≥15% ([report](../benchmarks/reports/observe-loopback-idle-240-repeat2.json)).
- [x] Narrowed counter check verified offline: on real installed-Hermes fixture databases, `tokenscope pilot-check` matches scripted fixture truth (two-request turn, recovered retry, terminal failure, auxiliary call) and fails every tamper case (`tests/test_pilot_check.py`). All-attempt counter equivalence is not claimed.
- [x] DirectSDK route replayed offline with the real adapter, relay and Hermes persistence, a synthetic `claude` and a loopback upstream (`tests/test_directsdk_route.py`). Live Claude Code and Anthropic behaviour are unverified.
- [x] Volume policy: pins approved and set in `ts-pilot`. The per-turn ceiling and operator stop rule were verified offline in 11 cases (`tests/test_attempt_bound.py`). Large cap chosen (720/day, 180 per 5 minutes).
- [ ] Written approval received for the exact profile, limits and window above.
- [ ] Day 1, before the first turn: host check (no benchmark or heavy job), `/usage` baseline recorded with the 5-hour window below 50%, ledger backup.
- [x] `ts-pilot` created (`--no-skills --no-alias --no-credentials`; logins shared with default). `config.yaml` read back: provider and model, pins, `max_concurrent: 1`, `extra_usage: stop`, no MCP servers, no cron, gateway parked. DirectSDK plugin byte-identical to the tested install. TokenScope enabled and byte-identical to the merged release. `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset; storage defaults (64 MiB, 7 days).
- [ ] Rollback fully rehearsed. *Disable, read-back, removal, `plugins list` and default-config byte-identity were done 2026-12-02. The replay/`stats`/`doctor` step needs one live turn and runs on day 1 before normal use.*
- [x] Disk budget: 235 GB free on the profile volume (≥1 GiB); 64 MiB admission cap (default).
- [x] Daily check ready: `python -m tokenscope.cli pilot-check --state-db … --ledger … --day YYYY-MM-DD --stop-rule` ([pilot-check.md](pilot-check.md)); read-only, sanitized JSON, exit 0/1/2.
