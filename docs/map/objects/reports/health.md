---
type: object
universe: live
status: verified
verified: 2026-12-30 54e88ae
title: health
description: tokenscope health and the data_trust warning that reports carry.
files: [tokenscope/health.py, tokenscope/capture.py]
tests: [tests/test_health.py, tests/test_sdk.py, tests/test_data_line_inventory.py, tests/test_capture.py, tests/test_capture_verdicts.py, tests/test_dashboard_memory.py]
---

# health

Says what the data behind a report lacks, with reasons and no score.

## Why this shape

Reports need a cheap answer (one query per ledger); the full view may load more. Neither invents what was not recorded, and neither decides a claim.

## Shape

- A usable start time: `tokenscope/core.py:dated` and `undated`, no later than the clock; the loaders in `tokenscope/sources.py` use the same rule, so `undated_calls` are the ones they leave out.
- Report side: `tokenscope/health.py:trust`, `tokenscope/health.py:line`, `tokenscope/health.py:stamp`. Each report calls it where it prints, for example `tokenscope/cli.py:_v2`. `--db` commands use `tokenscope/health.py:for_ledger`. Which surface carries it: [the table](../../../measurement.md#data-health), pinned by `tests/test_data_line_inventory.py:REPORTS`.
- Dashboards: `tokenscope/dashboard_data.py:data_trust` and `data_health` (`tokenscope/health.py:sections`, `todo`, `HEADLINES`).
- View: `tokenscope/health.py:view`, per ledger from `tokenscope/core.py:measurement_health`; capabilities from `tokenscope/optimise.py:capabilities`, asked of a `tokenscope/optimise.py:Reach`, which counts calls while reading; `optimise` asks it of a `Snapshot`, which holds them. `tests/test_dashboard_memory.py` keeps the two equal.
- Possible double counting: `tokenscope/source_overlap.py:possible_overlap` and `cross_ledger_overlap` read a sample twice, first for hashes (`tokenscope/source_overlap.py:_repeated`), then for the rows that can match, and hold only those.
- Ingestion time: `ledger_meta.last_ingest_at`, written by `tokenscope/observer.py:Observer._write` and `tokenscope/sdk.py:record_many`, `tokenscope/sdk.py:record_files`. Absent means unknown.
- A window longer than the record, or with calls deleted from inside it (`tokenscope/core.py:deleted_until`): `tokenscope/health.py:_stored_from`, in `data_trust.stored_from` and the dashboard overview.
- Whether all calls were recorded, apart from filled counters: `tokenscope/capture.py:check`, from the side table `tokenscope/capture.py:TABLE` that the Codex and OpenCode ingests fill (`tokenscope/capture.py:save`), and from what the ledger notes about calls it does not hold (`tokenscope/capture.py:_stored_from`). Comparisons take the amount from `tokenscope/capture.py:load` (`check` also the cache writes, from `tokenscope/capture.py:writes`) and the words beside a verdict from `tokenscope/capture.py:beside`.
- Whether TokenScope deleted calls of a compared period: `tokenscope/capture.py:deleted`, from the [history](history.md), and `tokenscope/capture.py:gone_before`.
- Schema: `schemas/health.json:efficiency_conclusion`.

## Connected to

- **owns:** `session_capture`, `data_trust`, `tokenscope.health.v1`.
- **owned-by:** none.
- **joins:** [measurement](measurement.md), [loaders](../ledger/loaders.md), [recommendations](recommendations.md).
- **looks-like-but-is-not:** `doctor` checks the integrity of each ledger.

## If you change this

- **Hits:** the `data_trust` object is repeated in each report schema under `schemas/`. A new blocker must match what the reports refuse. `tokenscope/capture.py:load` widens the verdicts of [history](history.md), [gates-outcomes](gates-outcomes.md), [cost-what-if](cost-what-if.md) and [eval-and-experiments](../experiments/eval-and-experiments.md).
- **Hits:** `tokenscope/mcpserver.py:_trusted`, `tokenscope/share.py:_trust` (a new field or state needs `schemas/share.json`), and `health` output reaches the dashboards as `sections`.
- **Does not hit:** `statusline`, hooks and the context alert do not call it.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `health`, the warning line |
| [hermes-tabs](../surfaces/hermes-tabs.md), [standalone-dashboard](../surfaces/standalone-dashboard.md), [mcp](../surfaces/mcp.md) | the data check |
