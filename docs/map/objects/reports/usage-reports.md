---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: usage-reports
description: Weighted-unit breakdowns: today, week, models, sessions, trend, projects, waste, windows, diagnose, HTML.
files: [tokenscope/breakdown.py, tokenscope/summary.py, tokenscope/attrib.py, tokenscope/diagnose.py, tokenscope/report.py, tokenscope/projects.py]
tests: [tests/test_breakdown.py, tests/test_v2.py, tests/test_v051.py, tests/test_diagnose.py, tests/test_report.py, tests/test_json_schemas.py, tests/test_scan_cache.py, tests/test_projects.py]
---

# usage-reports

The read-only "where did the usage go" reports. They also hold the weighted-unit formula most other reports import.

## Why this shape

One formula and one usage rule, so reports agree. Weighted units are a proxy, not money, and unknown usage is None, not 0.

## Shape

- `diagnose.py`: the formula and the `diagnose` command: `tokenscope/diagnose.py:weighted`, `tokenscope/diagnose.py:diagnose`. When a row counts as known: [measurement](measurement.md).
- `attrib.py`: tools, projects and delegation trees, waste, 5h/week windows: `tokenscope/attrib.py:tools_report`, `tokenscope/attrib.py:projects_report`, `tokenscope/attrib.py:waste_report`, `tokenscope/attrib.py:windows_report`.
- `projects.py`: the project of a session, its keyed identifier and label: `tokenscope/projects.py:Folders`, `tokenscope/projects.py:labels`, `tokenscope/projects.py:match`. Rules: `docs/projects.md`.
- `breakdown.py`: models, sessions, daily trend: `tokenscope/breakdown.py:models_report`, `tokenscope/breakdown.py:sessions_report`, `tokenscope/breakdown.py:trend_report`.
- `summary.py`: today/week, context meter, digest metrics: `tokenscope/summary.py:build`, `tokenscope/summary.py:context_meter`, `tokenscope/summary.py:digest_metrics`.
- `report.py`: one self-contained HTML file (the only writer here, at `--out`), escaped, no JavaScript; session ids and project names are opt-in: `tokenscope/report.py:build`.
- Coverage is per profile: a profile's record starts at its own first row (`tokenscope/sources.py:profile_starts`), and every figure that compares periods or fills a day with 0 goes through `tokenscope/sources.py:change_coverage` or `tokenscope/sources.py:unrecorded`. Days not covered are None, not zero: `tokenscope/breakdown.py:trend_report`.
- A report about answered calls names what it leaves out: `tokenscope/sources.py:split_answered`.
- `--json` shapes: `schemas/today.json:unknown_usage_calls`, `schemas/week.json:change_pct`, `schemas/models.json:weighted_unknown_rows`, `schemas/sessions.json:total_sessions`, `schemas/tools.json:terminal_families`, `schemas/waste.json:heuristic_note`.
- Totals cover every attempt (`tokenscope/sources.py:load_attempts`); latency and prompt sizes cover answered calls only (`tokenscope/measure.py:answered`).

## Connected to

- **owns:** the weighted-unit formula and default windows.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [loaders](../ledger/loaders.md), [recommendations](recommendations.md).
- **looks-like-but-is-not:** `diagnose` takes one ledger (`--db`) with its own SQL and state.db reader (`tokenscope/diagnose.py:state_sessions`), not the home-wide loaders.

## If you change this

- **Hits:** `weighted`: nearly every report card ([gates](gates-outcomes.md), [what-if](cost-what-if.md), [profiler](profiler.md), [export](export-share.md), [experiments](../experiments/eval-and-experiments.md), [cache](cache-analysis.md)). `attrib` (weighted totals, windows, waste): also `check`, budgets, outcomes, anomalies, latency, experiment, eval, whatif, round trips, profile, optimise, breakdown, summary, CLI and the dashboard. `breakdown`: `report`, profiler, recommendations, MCP, dashboard. `summary`: alerts, `check`, `optimise`, `profile`, dashboard, `scripts/tokenscope_digest.py`.
- **Hits:** `projects.py`: another folder or spelling for a project needs a new `tokenscope/projects.py:SCHEME`; stored identifiers ([history](history.md), `tokenscope/experiment.py:kept`) then match none.
- **Does not hit:** the text renderers `tokenscope/summary.py:render` and `tokenscope/breakdown.py:render_models` do not reach the HTML of `tokenscope/report.py:build`. `tokenscope/prices.py:reprice_row` (USD) does not use these weights.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | runs every report |
| [mcp](../surfaces/mcp.md), [dashboard](../surfaces/standalone-dashboard.md) | reads |
