# Implementation tracker

The source of truth for resuming work. Keep it short and current. Evidence links point to tests, reports or commits.

## Baseline (2026-12-11)

- Repository: `main` at `c7807b6` (v0.2.0). Work branch: `fix/writer-contention`.
- Host: Windows 11, Hermes Agent v1.0.0 (2026.9.24), source commit `2e0157dd9307`, managed Python 3.14.9. Tests run with `uv run --no-project --python 3.14 --with pytest --with fastapi --with httpx --with playwright`.
- Installed plugin on this machine: **0.1.0** (`%LOCALAPPDATA%/hermes/plugins/tokenscope`). The branch is at 0.2.1. Upgrading is an owner action.
- Live ledgers: 25 profile ledgers holding 5,864 rows. Health counters show `write_errors` 64, `maintenance_errors` 288 and `dropped` 0. The logs contain 136 "ledger busy" warnings. All of this is lock contention with no rows lost (see below).

## Hook surface (verified in installed Hermes source)

| Hook | Carries | TokenScope use |
|---|---|---|
| `post_api_request`, `api_request_error`, `post_auxiliary_call` | usage, ids, timings | ledger rows (in use) |
| `pre_llm_call` | turn context | context alert (in use) |
| `pre_api_request` (`agent/turn_api_request.py`) | system prompt, request messages, `request.body` incl. `tools` | opt-in cache-bust fingerprints (`tokenscope cachebust on`); measured 3-12 ms p95 on the agent thread (history over 2 MiB not hashed), so default off. Registering it makes Hermes copy and sanitise every request. Also used by the loopback fixture when its env var is set |
| `post_tool_call` (`tools/calls.py`) | tool name, args, result, status, duration | not used (tool attribution is read from `state.db` instead) |
| `subagent_start` / `subagent_stop` | parent/child session ids, role, status, duration | not used (delegation is read from `state.db`) |

## Decisions

| Date | Decision | Evidence |
|---|---|---|
| 2026-12-11 | The hot-reload race needed no cross-instance lock. Reload already closes the old observer through `on_unload`, and duplicate events are removed by event ID. The defect was that contention was counted as an error. Fixed by deferring on a busy lock. | `tests/test_core_observer.py` (idle-contention test fails on `c7807b6`, passes on the fix); live counters above |
| 2026-12-30 | **Keep `tokenscope composition` as a main feature** (owner's decision, #140). This replaces the 2026-12-11 decision below. The comparison with Token Lens recorded there was not redone. | [docs/composition.md](composition.md) |
| 2026-12-11 | **Do not build the per-request context-composition profiler (planned v0.3) as a headline feature.** Hermes Token Lens (official catalog, v0.1.0) already splits each request into system prompt, per-MCP schemas, skills, memory, history and tool results, calibrated to billed totals, plus 7 or more proxy tools. | [catalog page](https://hermes-agent.nousresearch.com/marketplace/token-lens); `docs/research/2026-12-11-competitive.md` |
| 2026-12-11 | Positioning: stay zero-model-call, per-profile and capture-verified. Token Lens calls the user's main model by default, applies model-proposed rule changes automatically, and records every profile into one database. These are product differences, not marketing claims. | Token Lens's own disclosure text |
| 2026-12-11 | The upgrade needs no migration code. Only two ledger schemas have shipped: the 4ab1b72 baseline and the 8ec4978 retention schema, which is unchanged through 0.2.0. The current writer already migrates the baseline. The installed "0.1.0" is a copied pre-release folder that writes the retention schema; only its `plugin.yaml` label is old. | `git log` over every `core.py` schema; `tests/test_upgrade.py`. In a scratch `HERMES_HOME`, an install from a local bare origin at `c7807b6` seeded 53 rows; `hermes plugins update tokenscope` to `9cc958d` kept all 53, and the updated observer wrote row 54. `hermes plugins remove` kept the ledger and left a junction or symlink target (the live `dashboard` link is a junction into this repo) untouched |
| 2026-12-11 | Independent review of `5a00ea6` (reviewer profile, Opus) asked for changes. A busy shutdown flush could silently lose counters, including `dropped`; a pinned checkpoint was ignored; two tests were vacuous or flaky. All were fixed. Re-review: APPROVE WITH NITS, nits applied. The final shutdown flush retries until a deadline within `close()`; housekeeping keeps the 1 s cadence only for a pinned WAL over 1/8 of the budget | `tests/test_core_observer.py` shutdown tests; `test_reader_pinned_wal_keeps_fast_housekeeping_only_when_large` |
| 2026-12-11 | Third review (Opus, the nit fixes plus the 0.2.1 bump): APPROVE WITH NITS. Its findings A (shutdown margin) and "max_bytes None/0" do not apply: `busy_timeout` is fixed at 0.05 s and `max_bytes` has a 256 KiB floor. Finding B was fixed: the pinned-WAL check now measures the `-wal` file size, which the disk budget counts, not the frames in the current log. Deferred: C (try a PASSIVE checkpoint before TRUNCATE while a large WAL is pinned) and D (an observer-level cadence test). | `core.maintain`; review at `%TEMP%/ts-review-v021/review-out.md` (temporary) |
| 2026-12-11 | PR #15 CI: on macOS 3.14, `close(timeout=1.5)` took 1.519 s. Cause: after stop, the worker loop still ran housekeeping and an unbounded flush, and each shutdown flush started another attempt whatever attempts were costing. Fix: once stopping, the loop only drains rows. Shutdown saves counters first, never starts an attempt the last busy attempt says would overrun, and runs housekeeping only with clear room. Opus re-reviews: REQUEST CHANGES twice, then APPROVE. | `test_shutdown_on_a_slow_host_…`, `test_stopping_with_an_open_ledger_…` (both fail on `fee1e1d`; 0.6-0.8 s against a 1.5 s timeout), `test_unbounded_close_saves_counters_after_a_long_drain` |
| 2026-12-11 | This machine's install cannot use `update`: it shows `Source: user`. The path is `hermes plugins remove tokenscope`, then `hermes plugins install bdaly3412/tokenscope --enable` once the fix is on `main`. Owner action. | `hermes plugins show tokenscope` |
| 2026-12-12 | Shutdown drain (follow-up from the 0.2.1 review): keep it. Rows still queued when `close()` hits its deadline keep draining on the daemon writer thread, and `close()` returns False. The cost: after a False return a writer may still hold the ledger, so a successor observer (plugin reload) contends with it and the WAL stays pinned until it finishes. Accepted because the alternative loses usage rows that would otherwise be recorded, a long-running gateway gives the drain time to finish, and the drop itself could not be recorded (the counter goes to the same busy ledger). When a CLI exits mid-drain, the uncommitted transaction is discarded when the ledger is next opened. | A False return logs `TokenScope observer shutdown timed out; queued metadata may be lost` (`tokenscope/observer.py`); revisit if that warning appears in practice. |

## Prioritised plan (dependency order)

| # | Item | Status | Depends on | Acceptance |
|---|---|---|---|---|
| 1 | Writer contention accounting (v0.2.1) | merged (`5c68408`) | none | full suite green; idle-contention regression test; no counted error without a lost row |
| 2 | Upgrade path 0.1.0 → 0.2.x keeps ledgers | merged (`5c68408`) | 1 | `tests/test_upgrade.py` (frozen baseline + retention schemas, 200 rows, counters, bindings); README update section; live `hermes plugins update` run in a scratch home (see Decisions) |
| 3 | **Cache-bust diagnosis** (v0.3) | released in 0.3.0 (PR #21 `74dd688`, tag `v0.3.0` on `18293ff`, release run 48920056167): opt-in, default off (hook p95 3-12 ms); four independent Opus review rounds, all findings fixed or verified | 1 | per request, store only keyed hashes of the system prompt, tool set and message history plus the tool-name diff. When a call writes cache where the previous one read it, name the segment that changed (system prompt, tool set, history rewrite or idle TTL) or say `unknown`. Hook cost measured |
| 4 | Outcome join and `tokenscope check` CI gate (v0.4) | released in 0.4.0 (PR #24 `4db8dbe`); see [outcomes.md](outcomes.md) | 2 | ingest pass/fail from an existing runner (Harbor, Inspect or Promptfoo); paired cost per verified success with intervals; undefined when there are zero successes |
| 5 | OTel GenAI export (optional) | released in 0.4.0 (PR #24 `4db8dbe`) | 1 | `gen_ai.usage.*` incl. `cache_read`/`cache_write`; pin spec version (Development status); `tokenscope export`, docs/export.md, tests/test_export.py |
| 6 | Cross-agent adapters | deferred | 4 | only with user demand; ccusage already covers usage |

## Open issues

- Deferred review nits: try a PASSIVE checkpoint before TRUNCATE while a large WAL is pinned; add an observer-level idle-cadence test; gate shutdown housekeeping by the remaining budget as well.
- The docs' `uv run --offline ...` test command fails on a cold uv cache: Playwright's `greenlet` wheel is missing. Use the online run, or warm the cache first.
- Live macOS and Linux runs come from CI only. They have not been live-tested on a host.
- v0.4 review nit left open: `check`'s context rule reads its age (`sources.latest_main`) and its percentage (`summary.context_meter`) in two reads. Both select the newest main call, so the two disagree only if a call lands between the reads. Return `started_at` from `context_meter` to make it one read.
- CLI commands follow a symlinked ledger in your own Hermes home; only the dashboard API refuses one. This is intentional for now, not yet a documented decision.

## Test runs

| Date | Revision | Result |
|---|---|---|
| 2026-12-11 | `c7807b6` baseline | 309 passed, 2 skipped (Windows: no `mkfifo`, no newline filenames), 291 s, real Hermes integration tests included. Pin `playwright==1.64.0` to match the installed Chromium build 1248; 1.65.3 gave 25 browser-missing errors |
| 2026-12-11 | `fix/writer-contention` | 311 passed, 2 skipped, 300 s (baseline plus 2 new tests) |
| 2026-12-11 | `fix/writer-contention` + review fixes + upgrade tests | 317 passed, 2 skipped, 266 s. Real-Hermes tests need `TOKENSCOPE_HERMES_SOURCE=<hermes-agent>` and `TOKENSCOPE_HERMES_PYTHON=<installs/…/environments/<facts.json venv>/venv/Scripts/python.exe>`; without them, 24 more skip. The `e16e429c…` env used before has been replaced by `d9cf32fa…`. The new shutdown tests fail on `5a00ea6` (verified by stash) |
| 2026-12-11 | branch (observer subset) | 15 passed, 16.3 s (`test_core_observer`, `test_retention`, `test_pilot_storage`) |
| 2026-12-11 | 0.2.1 bump + review finding B | 317 passed, 2 skipped, 309 s, real Hermes on |
| 2026-12-11 | shutdown-deadline fix (PR #15) | 321 passed, 2 skipped, 312 s, real Hermes on; the targeted observer and retention files passed 3 of 3 runs after each change |
| 2026-12-12 | 0.3.0 release branch (`release/0.3.0` on main `74dd688`) | 368 passed, 3 skipped, 256 s, real Hermes on (skips: no playwright, no mkfifo, newline filenames); without real Hermes 345 passed, 27 skipped on 3.11 and 3.14. CI 15/15 on PR #21. Downgrade check: 0.2.1 reads, writes and maintains a ledger written by 0.3.0 with cache-bust on (integrity ok); its hashes stay until `cachebust off` |
| 2026-12-12 | v0.3.0 release ([run 48920056167](https://github.com/bdaly3412/tokenscope/actions/runs/48920056167), [release](https://github.com/bdaly3412/tokenscope/releases/tag/v0.3.0)) | verify, build, test (Ubuntu, Windows), attest, publish all green. Downloaded assets: SHA256SUMS OK; sdist, wheel and plugin zip pass `gh attestation verify` (API and the attached `.sigstore.json`); the 0.2.1 bundle is rejected for the 0.3.0 sdist. `hermes plugins validate` on the released zip passes with the warning "provides_hooks declares pre_api_request but register() did not register them": by design, `register()` adds that hook only when `cachebust on` was set before Hermes started (`test_register_adds_pre_api_request_only_when_enabled_by_the_cli`; the CLI says `on` takes effect at the next start) |
| 2026-12-12 | v0.4 (PR #24, merged `4db8dbe`) | local 445 passed, 26 skipped; ruff clean; CI 15/15 (pytest on Ubuntu, macOS and Windows × 3.11, 3.13 and 3.14, lint, CodeQL). Independent review: REQUEST CHANGES (4 major, 12 minor, 6 nits). All were fixed with tests, then a re-review returned APPROVE WITH NITS, SECURITY PASS; its nits were fixed too, except the context-rule read noted under open issues. Read-only smoke of every new command against the live Hermes home, with stdout redirected on Windows |
