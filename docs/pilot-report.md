# Live pilot report (2–4 December 2026)

**Verdict: PASS.** TokenScope captured **2,214 of 2,214** Hermes-accounted successful main calls in closed sessions, with **0.00% error** on input, output, cache-read and cache-write tokens, and no dropped records or write errors in any ledger. It ran over the owner's normal everyday work, all day, across every Hermes profile, fully automated, and added no model usage.

## Setup

- **Install:** Observe only, in the default profile and all 23 named profiles; the unused `ts-pilot` design profile was excluded. Hot-loaded into the running gateway, with one ledger per profile.
- **Window:** UTC days 2026-12-02 (from 16:13) to 2026-12-04. Each profile started at its first observed call. Sessions that began before observation, or overlapped an unobserved window, were skipped and counted, never passed.
- **Automation** (Hermes cron, script-only, no model calls):
  - An hourly watchdog checked ledger health and could roll back one profile at a time.
  - A nightly job backed up the ledgers and ran `pilot-check` against each profile's `state.db`, searching every profile's ledger.
  - A final report ran on 2026-12-05. See [`scripts/tokenscope_pilot.py`](../scripts/tokenscope_pilot.py).
- **Pass criteria** (fixed beforehand): coverage ≥95%, token error <1% per class in every session and in total, no duplicates or overcounts, and no TokenScope errors.

## Results

| Profile | Days with closed sessions | Calls captured / Hermes-accounted | Token error (all four classes) |
| --- | ---: | ---: | ---: |
| default | 3 | 2,147 / 2,147 | 0.00% |
| reviewer | 3 | 29 / 29 | 0.00% |
| frontend | 1 | 32 / 32 | 0.00% |
| coder | 1 | 6 / 6 | 0.00% |
| **Total** | | **2,214 / 2,214** | **0.00%** |

`qa`, `researcher` and `eval-scientist` show no closed sessions of their own. Their calls ran as subagents filed under the default profile's sessions, so they are counted in the default row. One failed main call was recorded; it is diagnostic only.

Ledger contents across 7 profiles at review time (2026-12-05), descriptive, not a verdict:
- 3,032 successful calls.
- About 417 M input tokens and 2.8 M output tokens: about 149 input tokens per output token.
- 95.8% of input served from cache reads.
- Three providers recorded: Claude subscription (DirectSDK), OpenAI Codex and OpenCode Go.

## Incidents

1. **Install-time hot-reload race (coder, 2026-12-02 16:31 UTC).** Two plugin instances briefly opened the same ledger, logging one write error and one maintenance error. The watchdog rolled back coder only. Coder restarted on a fresh ledger at 16:36. **Fixed (unreleased):** the hand-off already existed: reload runs `on_unload`, which closes the old observer, and the ledger deduplicates by event ID. Both logged errors were lock contention with no row lost. The observer now defers on a busy lock instead of counting an error. See `CHANGELOG.md` and `tests/test_core_observer.py::test_idle_observer_waits_out_another_writer_without_errors`.
2. **False rollback on night 1 (default, 2026-12-02 23:55 UTC).** The check reported 37/50. The 13 "missing" calls were a delegated child running as `coder`, recorded in coder's ledger while its session lived in default's `state.db`. **Fixed:** `pilot-check` now searches every profile's ledger. The re-check was 50/50 with 0.00% error. Default was off from 23:55 to 09:46 UTC; that window is recorded and overlapping sessions are skipped.

## Limits

- **Not claimed:** all-attempt coverage, failed-record completeness, provider billing accuracy, live latency overhead, or any savings.
- **Same source of usage data:** the reference (`state.db`) comes from the same in-process usage data Hermes receives. The pilot verifies TokenScope's capture, storage and de-duplication, not the provider's metering.
- **OpenCode Go is observed, not verified.** 107 calls were recorded without errors, but they belong to a session absent from every Hermes `state.db`, so the check could not reconcile them. Codex calls were recorded in reconciled sessions.
- **Lost observation:** about 10 hours on the default profile (night 1).
