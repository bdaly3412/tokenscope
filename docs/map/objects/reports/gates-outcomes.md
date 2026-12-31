---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: gates-outcomes
description: Budget gate for CI, budget suggestions, and pass/fail outcomes joined to cost.
files: [tokenscope/gate.py, tokenscope/budgets.py, tokenscope/outcomes.py]
tests: [tests/test_gate.py, tests/test_budgets.py, tests/test_budgets_history.py, tests/test_outcomes.py, tests/test_outcomes_quality.py, tests/test_outcome_integrity.py, tests/test_outcome_properties.py, tests/test_outcomes_deleted.py, tests/test_outcomes_profile.py, tests/test_attribution_audit.py, tests/test_v05_review.py, tests/test_json_schemas.py]
---

# gates-outcomes

`check` compares usage with budgets; `outcomes` ties task pass/fail to weighted cost.

## Why this shape

A gate must not pass or fail on missing data, so a rule is `ok`, `breach` or `unknown`, and `--strict` turns unknown into a failure. `state` splits unknown into too little history and could not be measured. The second includes an agent whose newest usage the [automatic update](../ingest/hooks-and-init.md) did not read.

## Shape

- `gate.py`: the `check` command over `budgets.json` and flags: `tokenscope/gate.py:load_budgets`, `tokenscope/gate.py:evaluate`, `tokenscope/gate.py:exit_code` (0 ok, 1 breach, 3 config error, 4 unknown under `--strict`; 2 stays argparse's).
- Calls known to be missing can take an `ok` away and never prove a breach: `tokenscope/capture.py:load`, `tokenscope/capture.py:writes`, on the [health](health.md) card.
- `budgets.py`: proposes budgets from your own history; writes only with `suggest --write`: `tokenscope/budgets.py:suggest`, `tokenscope/budgets.py:observe`. It shares `tokenscope/gate.py:rebuild_count` and `tokenscope/gate.py:waste_tokens` with `check`, but not `tokenscope/gate.py:window_used`: a period with any unknown-usage row is excluded here, while `check` sums the known rows.
- The periods of one rule are rolling ones from the ledger (`tokenscope/budgets.py:_rolling`) or whole UTC days (`tokenscope/budgets.py:_utc_days`), never both. The latter come from the ledger and `tokenscope/history.py:past_days`, only for `tokenscope/budgets.py:STORED_DAYS`.
- `outcomes.py`: the outcome store, runner-result parsers, the join to ledger rows: `tokenscope/outcomes.py:record_outcome`, `tokenscope/outcomes.py:load_store`, `tokenscope/outcomes.py:join`, `tokenscope/outcomes.py:report`.
- A task with no known usage has no cost, never 0, and stays in the group: `tokenscope/outcomes.py:join`, `tokenscope/outcomes.py:claim_units`.
- Every caller of `join` that draws a conclusion passes `tokenscope/outcomes.py:Deleted`: the calls that are left do not show that others were deleted.
- An outcome may name the profile beside the session id; `tokenscope/outcomes.py:set_profile` adds it later.
- A direction between two sets of tasks comes only from `tokenscope/outcomes.py:cheaper`; all use = tied to a task + tied to none: `tokenscope/outcomes.py:use_split`.
- Writes: `<home>/tokenscope/outcomes.jsonl` plus a lock, via `tokenscope/outcomes.py:run_outcome`. `outcome run` executes your command without the approval-bypass variables (`tokenscope/outcomes.py:child_env`).
- JSON: `schemas/check.json:exit_code`, `schemas/outcomes.json:weighted_per_success`.
- Join is association, not proof.

## Connected to

- **owns:** budgets.json rules, outcomes.jsonl format, exit codes.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [tasks](tasks.md) (store helpers, `join`), [usage-reports](usage-reports.md), [loaders](../ledger/loaders.md), [experiments](../experiments/eval-and-experiments.md).
- **looks-like-but-is-not:** `outcome` (writes) and `outcomes` (reports) are different commands. `tokenscope/lab/policy.py:inspect` budgets are unwired ([lab](../experiments/lab.md)).

## If you change this

- **Hits:** `outcomes` (store, join, `child_env`, the lock): recommendations, `profile`, anomalies, [cost-what-if](cost-what-if.md), [eval and experiments](../experiments/eval-and-experiments.md), and [context-alert](../surfaces/context-alert.md) (`_try_lock`). `gate`: budgets, anomalies (`ConfigError`, `_num`).
- **Does not hit:** alert thresholds (`tokenscope/summary.py:limits`) are not budgets.json. `budgets.py` edits do not change what `check` enforces.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `check`, `budgets`, `outcome`, `outcomes` |
| CI / cron | reads `check`'s exit code |
