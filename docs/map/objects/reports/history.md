---
type: object
universe: live
status: verified
verified: 2026-12-30 54e88ae
title: history
description: Daily aggregates that outlive the ledger, and this period against the one before.
files: [tokenscope/history.py]
tests: [tests/test_history.py, tests/test_history_config.py]
---

# history

`tokenscope history` answers "more efficient than last month?" from a small store beside each ledger. User guide: `docs/history.md`.

## Why this shape

The ledger keeps seven days, 90 for ingested files. Sums are grouped by which counters were reported, so a group behaves as one row in `tokenscope/measure.py:bounds` and nothing missing becomes 0. The report turns groups back into rows and hands them to `experiment.py`, so there is no second set of rules.

## Shape

- Store: `tokenscope/history.py:path_of`, schema steps in `tokenscope/history.py:STEPS` (never edit a released one). `tokenscope/history.py:_writer` is one transaction and refuses a newer, damaged or foreign file.
- `tokenscope/history.py:roll` adds the ledger; `tokenscope/history.py:_roll_day` rewrites a day while all its rows exist and only adds once one is gone. `seen` holds a digest per counted call for as long as the day is kept, so late calls are told from counted ones; without it (`NULL`) the day is closed and any row marks it `late`.
- Loss: `tokenscope/history.py:_roll` compares the ledger's `pruned` and `dropped` counters with the rows it saw go. A gap is never removed: `tokenscope/history.py:GAPS`. How far a gap reaches is `tokenscope/history.py:kept_from`, which for files reads what the ledger notes about deletions (`tokenscope/sdk.py:file_meta`, `tokenscope/sdk.py:LIVE_AT`).
- Limits: `tokenscope/history.py:_trim` gives up digests older than `tokenscope/history.py:CLOSE_DAYS` before it deletes whole days.
- Models: a call that names none is stored under `tokenscope/history.py:_session_model`, and what that says is part of the day's `sig`. `usage.model` is `''` when nothing names one and `NULL` when no `state.db` was asked; `tokenscope/history.py:_price` turns the doubt into a range and `tokenscope/history.py:build` withholds.
- Projects: `tokenscope/projects.py:Folders.stamp`; `tokenscope/history.py:roll` makes the key. A stored one without a colon is a hash of a name, from before.
- Settings: a Hermes profile's are a change log (`tokenscope/history.py:_roll_config`); other agents' come with each call and are counted per day and value (`tokenscope/history.py:_put`, table `setup`). `tokenscope/history.py:_settings` gives both one shape.
- `tokenscope/history.py:_configuration` judges one profile and never credits a change of version, model or project; `tokenscope/history.py:_moved` is three-valued, None when unknown calls decide.
- `tokenscope/history.py:past_days` gives `anomalies` and `budgets suggest` the days whose calls expired. It stops at a day that is not whole, or with `gaps` names each one.
- Report: `tokenscope/history.py:Record` rolls the newest rows into a copy in memory; `tokenscope/history.py:_rows` and `tokenscope/history.py:_calls` make rows; `tokenscope/history.py:build` withholds, also for known gaps in what was recorded (`tokenscope/capture.py:load`).

## Connected to

- **owns:** `ledger-history.sqlite3`, `schemas/history.json:tokenscope.history.v1`.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md) for the reading half.
- **joins:** [ledger](../ledger/ledger.md), [observer](../ledger/observer.md), [measurement](measurement.md), [gates-outcomes](gates-outcomes.md), [eval-and-experiments](../experiments/eval-and-experiments.md).
- **looks-like-but-is-not:** `tokenscope trend` ([usage-reports](usage-reports.md)) reads the ledger's own rows, so it ends where they do.

## If you change this

- **Hits:** `roll` runs on the observer's writer thread (`tokenscope/observer.py:Observer._roll_history`) and before every ingest (`tokenscope/cli.py:_roll_history`), so it must stay fast and may only fail without effect. A new ledger column that matters to a comparison needs a schema step here.
- **Does not hit:** the ledger, which is only read. Outcomes and experiment results are not copied: `tokenscope/experiment.py:keep_result` stores the latter.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `history` reads, `history update` writes |
| `tokenscope/sdk.py:history`, `tokenscope/sdk.py:update_history` | the same from Python |
| Hermes plugin, `ingest`, `init`, `otlp-receiver` | write |
