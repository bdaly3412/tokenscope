---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: demo-and-pilot
description: Synthetic demo home, ledger coverage check, pilot and digest scripts, desktop benchmarks.
files: [tokenscope/demo.py, tokenscope/pilot_check.py, scripts/tokenscope_pilot.py, scripts/tokenscope_digest.py, scripts/desktop_bench]
tests: [tests/test_demo.py, tests/test_pilot_check.py, tests/test_pilot_automation.py, tests/test_attempt_bound.py, tests/test_gate.py, tests/test_v2.py, tests/test_experiment.py]
---

# demo-and-pilot

Evidence and operations tooling around the product: fake data to show it, checks that the ledger captured real use.

## Why this shape

Screenshots and tests need data with no real content, and coverage claims need a second source: Hermes' own `state.db`.

## Shape

- `tokenscope/demo.py:generate` writes a deterministic home; `tokenscope/demo.py:run` refuses non-demo directories, links and foreign ledgers.
- `tokenscope/pilot_check.py:check` compares successful main calls with `state.db`; needed columns are `tokenscope/pilot_check.py:STATE_COLUMNS` and `tokenscope/pilot_check.py:LEDGER_COLUMNS`; verdict thresholds `tokenscope/pilot_check.py:COVERAGE_MIN`, `tokenscope/pilot_check.py:ERROR_MAX`.
- `tokenscope/pilot_check.py:attempt_bounds` models Hermes retry behaviour.
- `scripts/tokenscope_pilot.py:watch` and `scripts/tokenscope_pilot.py:daily` run from Hermes cron and can disable the plugin per profile. It imports the installed copy under `ROOT/plugins/tokenscope`, not this checkout. Its `scripts/tokenscope_pilot.py:DAYS` are fixed pilot dates, already past.
- `scripts/tokenscope_digest.py:main` writes a dated report outside Hermes data.
- `scripts/desktop_bench/serve.py:spec` loads the real router, served to the real desktop page; no test covers it.

## Connected to

- **owns:** demo data shape, pilot state files.
- **owned-by:** the operator's cron jobs.
- **joins:** [ledger](../ledger/ledger.md), [profiler](../reports/profiler.md), [hermes-tabs](../surfaces/hermes-tabs.md).
- **looks-like-but-is-not:** [eval and experiments](../experiments/eval-and-experiments.md) measure changes, not capture.

## If you change this

- **Hits:** ledger schema: `demo` builds from `tokenscope/core.py:SCHEMA` but has its own `tokenscope/demo.py:INSERT` and `tokenscope/demo.py:STATE`. Demo output feeds many tests and `scripts/check_dist.py:main`. `check` arguments or report keys: the pilot script and `tokenscope/cli.py:main`. A Hermes retry change can invalidate `attempt_bounds`.
- **Does not hit:** editing the repo's `pilot_check.py` does not change a running pilot until the installed plugin is updated. `demo.FIXED_END` data is old on purpose; fix report windows, not the constant.

## Surfaces

| Surface | Role |
|---|---|
| Hermes cron | runs the pilot; stdout is the message |
| `state.db`, ledgers | read; demo writes new ones |
