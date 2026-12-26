---
type: process
universe: live
status: verified
verified: 2026-12-26 514bcda
title: answer-a-report
description: A report command reads ledgers and state.db read-only, computes, prints text or JSON.
---

# answer-a-report

A CLI command turns recorded rows into an answer, without writing to what it reads.

## Input → Movement → Output

Input is every profile's ledger and state.db under a Hermes home, plus optional config files. The command loads them read-only, computes in memory and labels unknowns and estimates. Output is text, or one JSON document with `--json`.

## Why this shape

Reports aggregate across profiles, so they read a home, not one `--db`; a shortcut reading only the default ledger would silently drop profiles. Treating missing usage as 0 would make savings look real.

## Steps

1. `tokenscope/cli.py:main` parses. For a home-based report, `--db` is narrowed to that one ledger or refused: `tokenscope/cli.py:_scope_to_db`.
2. It dispatches to a module's `run`, or to `tokenscope/cli.py:_v2` for the commands in `tokenscope/cli.py:V2`.
3. `tokenscope/sources.py:hermes_home` and `tokenscope/sources.py:profile_dirs` find the ledgers (default, named profiles, SDK agents; excluded dirs skipped).
4. `tokenscope/sources.py:load_requests` returns successful rows only; an unreadable ledger is skipped silently. Latency has its own loader, `tokenscope/sources.py:load_latency_rows`.
5. Each ledger opens with `mode=ro` (`tokenscope/core.py:reader`); state.db too (`tokenscope/sources.py:_ro`), for `tokenscope/sources.py:load_sessions` and `tokenscope/sources.py:load_tool_results`.
6. `tokenscope/sources.py:load_config` reads optional `limits.json` (multipliers, route limits); invalid entries are dropped, so limits stay unknown.
7. The report computes with `tokenscope/diagnose.py:weighted`; `tokenscope/measure.py:usage_known` separates unknown rows and `tokenscope/measure.py:bounds` says what they could have cost. `diagnose` reads one ledger.
8. Print: `render` text or JSON; `check`, `outcomes`, `profile` and others have published shapes in `schemas/`, held by `tests/test_json_schemas.py`.

Writes happen only on explicit request: `export`/`report --out`, `budgets suggest --write`, `route recommend --write`, `outcome`, `experiment`, `eval`, `compress-experiment`, `cachebust on/off`.

## If you change this

- **Hits:** the loaders: every report, the dashboard and MCP. `_v2` or `V2`: the commands listed there and `tokenscope/cli.py:DB_SCOPED`. A JSON key: its schema and test.
- **Does not hit:** recording (`tokenscope/observer.py:Observer`) and ingest. `stats`, `doctor`, `task` and `diagnose` read one ledger through `--db` and skip the home loaders.

## See

- Objects: [usage-reports](../objects/reports/usage-reports.md), [recommendations](../objects/reports/recommendations.md), [profiler](../objects/reports/profiler.md), [gates-outcomes](../objects/reports/gates-outcomes.md), [cost-what-if](../objects/reports/cost-what-if.md), [cache-analysis](../objects/reports/cache-analysis.md), [export-share](../objects/reports/export-share.md), [loaders](../objects/ledger/loaders.md), [cli](../objects/surfaces/cli.md)
