# Isolated Observe-only subscription pilot (design, not started)

Status: **no-go for approval. Not approved, not started, no quota spent.** The idle-host latency gate remains open, and Hermes session counts cannot verify attempt coverage. This document records the proposed scope, pass/fail criteria, stop conditions, rollback and data handling. Nothing here changes a production profile, permission or collector.

## Scope

| Item | Value |
| --- | --- |
| Profile | One new isolated Hermes profile, `ts-pilot`, created with `hermes profile create ts-pilot --no-skills` (no clone, no messaging channels, no MCP servers, no gateway). |
| Route claimed | Main-loop model API calls of `ts-pilot` on provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`. Auxiliary calls are recorded but **not** part of the coverage claim. |
| Mode | TokenScope normal Observe. `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset (fixture attribution off). CCE semantic provenance stays unsupported. No enforcement, no transforms. |
| Writers | One. Only one `hermes -p ts-pilot` process at a time (interactive `chat`); no gateway, cron or kanban worker for this profile. |
| Volume caps | ≤240 main requests per calendar day and ≤60 in any rolling 5-minute window. |
| Quota guard | Stop for the window if Claude `/usage` shows the current 5-hour window at ≥75% used (≥25% stays free for normal work) or the weekly limit at ≥75%. Requests counts are not converted to a quota percentage: subscription limits are token-weighted and not published per request. |
| Storage | `TOKENSCOPE_MAX_BYTES=67108864` (64 MiB), `TOKENSCOPE_RETENTION_SECONDS=604800`, queue 512, retries 3 — the [single-writer envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) that peaked at 7.0 MB for 240/day. |
| Duration | Three consecutive working days, 09:00–18:00 GMT, beginning only after approval and an idle-host latency pass. Maximum 720 main requests in total. |

The workload is Ben's ordinary low-risk interactive use typed into `hermes -p ts-pilot chat`. There is no scripted load and no quota spent purely to generate traffic.

## Independent sources

**Proposed independent source (not sufficient for the current claim).** The pilot profile's own Hermes session store, `…/profiles/ts-pilot/state.db`, is opened read-only. Hermes core writes it; TokenScope never touches it. Per session it records `api_call_count`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` and `ended_at`. The [offline counter check](#pre-flight-blockers-offline-before-approval-is-acted-on) found that `api_call_count` omits failed attempts.

Claude Code transcripts (`~/.claude/projects/**/*.jsonl`) are **not usable** on this route. The DirectSDK provider launches Claude Code with `--no-session-persistence` (`directsdk.py`, line 1201), so these requests write no transcript, and no project folder exists for the provider workdir. The shared login at `C:/Users/jpdal/.claude` is never read or written by the pilot tooling.

What the session store cannot do: it comes from the same in-process usage object Hermes receives. Reconciling against it verifies TokenScope's capture, projection, storage and deduplication. It does **not** check Anthropic's metering. No per-request provider-side record is available on this route without modifying the provider plugin, which is out of scope. Claude `/usage` window percentages are logged before and after each session as a coarse sanity record only, with no pass/fail role.

## Definitions (proposed, not validated)

- **Claimed request:** one main-loop model API call on `ts-pilot`, counted by `state.db` `sessions.api_call_count`.
- **Captured request:** a ledger row with `kind='main'` and that session's `session_id`.
- **Complete record (session):** a session with `ended_at` set where captured rows = `api_call_count`, none has an error outcome, and all four token columns are non-null in the ledger. Reconciliation runs only on complete sessions.
- **Coverage** = Σ captured main rows ÷ Σ `api_call_count`, over all pilot sessions (complete or not).
- **Reconciliation error**, for each token class: |Σ ledger − Σ `state.db`| ÷ Σ `state.db`, over complete sessions.
- **Duplicate:** two ledger rows with the same `(session_id, request_id)`, **or** a session where captured rows exceed `api_call_count`.

## Pass/fail (fixed before start; missing evidence = fail)

| # | Criterion | Pass |
| --- | --- | --- |
| 1 | Request coverage on the claimed route | ≥95% |
| 2 | Reconciliation error on complete records, for each of input/output/cache-read/cache-write | <1% |
| 3 | Duplicates (both definitions above) | 0 |
| 4 | Latency overhead | 95% CI upper bound < +2% in the fixed 240-pair loopback gate run on an idle host **before** the pilot. The pilot has no off arm, so it **makes no live overhead claim**. In the pilot itself: 0 `dropped` (queue overflow would indicate the nonblocking path saturated). |
| 5 | Unchanged workload outputs | Payloads pass through unchanged. TokenScope only observes hooks and never edits requests or responses. Evidence: loopback on/off arms returned identical outputs (480/480 per arm), and `replay-off` produced identical outputs after rollback. In-pilot: zero TokenScope tracebacks or warnings in `ts-pilot` logs and zero `invalid`/`write_errors`/`maintenance_errors`. Live outputs are not compared, because LLM responses are not deterministic. |

## Pre-flight blockers (offline, before approval is acted on)

1. **Idle-host latency gate: open.** The fixed 240-pair repeat met the statistical threshold (+1.29% upper bound), but CPU exceeded the limit during the run. See the [latency gate record](implementation-plan.md#latency-gate-record).
2. **Counter equivalence failed.** The installed-Hermes loopback regression test (`test_installed_hermes_session_counter_mapping`, Hermes `caafe5389a`) reads both SQLite stores after closing each disposable session. No requests left the fixture. Token tuples below are `(input, output, cache read, cache write)`; the state input column is **uncached**, while ledger input is **inclusive**.

| Case | Fixture HTTP calls (all kinds) | `sessions.api_call_count` | Ledger main rows (success + error) | Session token totals | Ledger main token sums |
| --- | ---: | ---: | ---: | --- | --- |
| Plain two-request tool turn | 2 | 2 | 2 + 0 | (24, 16, 14, 4) | (42, 16, 14, 4) |
| One 503, recovered by Hermes retry | 2 | 1 | 1 + 1 | (12, 8, 7, 2) | (21, 8, 7, 2) |
| Terminal 400 | 1 | 0 | 0 + 1 | (0, 0, 0, 0) | No usage (`NULL` in the error row) |
| Two main requests and one in-turn auxiliary call | 3 | 2 | 2 + 0 | (24, 16, 14, 4) | (42, 16, 14, 4) |

On this path, `api_call_count` tracks successful main calls, not attempts. The 503 and its successful retry share a logical `request_id`; the terminal 400 is visible only in the ledger. Both error rows have no usage in all four fields. For sessions with reported main usage, compare ledger input to `sessions.input_tokens + cache_read_tokens + cache_write_tokens`; output and both cache columns match as-is. The explicitly invoked auxiliary call contributes neither to the count nor to token totals in `sessions`: its separate `session_model_usage` task row is `(27, 12, 11, 5)` for one call; the auxiliary ledger row has inclusive input `43`.

**Criteria 1–2 are unverifiable as defined.** Filtering to success would hide missed failed attempts, and a missing error row can make an incomplete session look complete. The existing duplicate rule also misidentifies a legitimate retry. The fixture proves the token conversion, not a sound independent all-attempt denominator or a way to identify complete sessions. Do not change the claim or count failed rows using the ledger as its own denominator. Next: identify an independent, offline-verifiable attempt record that includes retries and terminal errors.

### Existing evidence sources checked

- **Hermes `agent.log`: not an attempt denominator.** The disposable fixtures log both the recovered 503 and terminal 400. But `agent/turn_api_error.py` can return from recovery after firing the error hook and before `log_api_error_attempt`; counting warning lines would miss those failures. The logs can also contain conversation text and raw error details. Do not copy them into the pilot report.
- **Hermes Relay shared metrics: not independent for this claim.** `hermes_cli/observability/relay_shared_metrics.py` builds model-call metrics from the Hermes API request hooks and groups them by logical request. An exporter would add collection and still not prove that a request missing from the hook stream was counted. No exporter was enabled.

There are two paths forward. **Keep all-attempt coverage:** separately approve a pilot-only, metadata-only reference at the Hermes/provider dispatch boundary, with explicit attempt IDs and guarded DirectSDK replay before any live use. **Keep the no-collector boundary (recommended for the MVP):** separately approve a narrower pilot that measures *accounted successful main calls* against `state.db`. Label failed-attempt rows as diagnostic only; do not claim attempt completeness, provider billing, or failure coverage, and do not use successful-call counts to enforce the existing attempt caps. A narrower design still needs offline DirectSDK-path validation and an explicit, verifiable counting policy for its volume caps. Neither path waives the idle-host latency gate.

## Stop conditions (any one ends the pilot for the day; items marked † end it entirely)

- †Any TokenScope traceback, `invalid`, `write_errors` or `maintenance_errors` > 0.
- †`dropped` > 0, or any duplicate by either definition at a daily check.
- †`doctor` integrity not `ok`.
- The daily cap (240) or the burst cap (60 in 5 minutes) is reached.
- Claude `/usage` reaches ≥75% for the 5-hour window (resume in the next window) or ≥75% weekly (†).
- Free disk on the profile volume falls below 1 GiB, or the ledger plus sidecars exceed 64 MiB (†).
- A second `ts-pilot` process starts (single-writer violated) (†).
- Ben asks to stop (†).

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

## Approval request (blocked draft for Ben; do not send)

The wording below preserves the original scope, but it is not sendable: the `state.db` denominator was disproved for all attempts. Replace the measurement language and fill in the exact dates and measured latency result only after the selected offline gates pass.

> **Request: three-day isolated TokenScope Observe-only pilot**
>
> **Profile:** new `ts-pilot` (`hermes profile create ts-pilot --no-skills`). Provider `claude-subscription-directsdk-experimental`, model `claude-sonnet-5-5`, shared Claude Max 5x login. No gateway, MCP, channels, cron or kanban. No production profile or permission changes.
>
> **Quota and window:** three consecutive working days, 09:00–18:00 GMT, starting the first working day after this approval and after the idle-host latency gate passes. At most 240 main requests per day, 60 in any 5 minutes, 720 in total. Usage pauses in any 5-hour window where `/usage` reaches 75%, and the pilot ends if the weekly limit reaches 75%. All traffic is my own normal interactive use; no synthetic load.
>
> **What is measured:** request coverage against Hermes' own `state.db` call counts (pass ≥95%); token reconciliation on complete sessions (pass <1% per class); duplicates (pass 0); TokenScope drops and errors (pass 0). Latency is not measured live. It is gated beforehand by the idle-host loopback run (95% CI upper bound < +2%).
>
> **Risks:** shares the Max 5x quota with normal work (mitigated by the caps and the 75% stop). A TokenScope fault could add errors to `ts-pilot` sessions; it cannot change requests or responses. The ledger stores request metadata (IDs, timings, token counts) for up to 7 days after the pilot. `ts-pilot`'s `state.db` holds conversation content until the profile is deleted. The independent source shares Hermes' usage parsing, so a Hermes-side parsing error would go undetected.
>
> **Not claimed:** live latency overhead, billing accuracy, auxiliary-call coverage, savings, or anything outside `ts-pilot`.
>
> **Rollback:** the commands above, rehearsed before the first request. **Retention:** aggregate report kept; ledger deleted ≤7 days after; profile deleted after the report.
>
> Approve: yes / no / change caps to ___.

## Pre-flight checklist

- [ ] Idle-host latency gate passed (95% CI upper bound < +2%, host load low throughout, no pooling).
- [ ] Counter-equivalence loopback test passed (pre-flight blocker 2).
- [ ] Written approval received for the exact profile, caps and window above.
- [ ] Host idle at start: no benchmark, power run or other heavy job; CPU under 15% for 5 minutes, sampled every 10 s.
- [ ] `ts-pilot` created; `config.yaml` reviewed (provider/model, no MCP/channels/gateway); TokenScope installed per [core install](core.md#install-and-remove); `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset; storage variables exported.
- [ ] Rollback rehearsed on `ts-pilot` (disable, read back, remove, `stats` unchanged, `doctor` ok), then reinstalled.
- [ ] Ledger backup: a SQLite-aware copy (`sqlite3 "$DB" ".backup '$DB.bak'"`) taken before day 1 and after each day.
- [ ] Disk budget: at least 1 GiB free on the profile volume; 64 MiB admission cap set.
- [ ] Baseline `/usage` recorded; 5-hour window below 50% at start.
- [ ] Daily check script ready: coverage, duplicates and reconciliation queries against `state.db` (read-only) and the ledger.
