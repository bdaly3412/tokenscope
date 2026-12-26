---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: usage-reports
description: Weighted-unit breakdowns: today, week, models, sessions, trend, projects, waste, windows, diagnose, HTML.
files: [tokenscope/breakdown.py, tokenscope/summary.py, tokenscope/attrib.py, tokenscope/diagnose.py, tokenscope/report.py]
tests: [tests/test_breakdown.py, tests/test_v2.py, tests/test_v051.py, tests/test_diagnose.py, tests/test_report.py, tests/test_json_schemas.py, tests/test_scan_cache.py]
---

# usage-reports

The read-only "where did the usage go" reports. They also hold the weighted-unit formula most other reports import.

## Why this shape

One formula and one usage rule, so reports agree. Weighted units are a proxy, not money, and unknown usage is None, not 0.

## Shape

- `diagnose.py`: the formula and the `diagnose` command: `tokenscope/diagnose.py:weighted`, `tokenscope/diagnose.py:usage_known`, `tokenscope/diagnose.py:diagnose`.
- `attrib.py`: tools, projects and delegation trees, waste, 5h/week windows: `tokenscope/attrib.py:tools_report`, `tokenscope/attrib.py:projects_report`, `tokenscope/attrib.py:waste_report`, `tokenscope/attrib.py:windows_report`.
- `breakdown.py`: models, sessions, daily trend: `tokenscope/breakdown.py:models_report`, `tokenscope/breakdown.py:sessions_report`, `tokenscope/breakdown.py:trend_report`.
- `summary.py`: today/week, context meter, digest metrics: `tokenscope/summary.py:build`, `tokenscope/summary.py:context_meter`, `tokenscope/summary.py:digest_metrics`.
- `report.py`: one self-contained HTML file (the only writer here, at `--out`), escaped, no JavaScript; session ids and project names are opt-in: `tokenscope/report.py:build`.
- Days before the ledger's first row are not covered (None), not zero: `tokenscope/breakdown.py:trend_report`.
- `--json` shapes: `schemas/today.json:unknown_usage_calls`, `schemas/week.json:change_pct`, `schemas/models.json:weighted_unknown_rows`, `schemas/sessions.json:total_sessions`, `schemas/tools.json:terminal_families`, `schemas/waste.json:heuristic_note`.
- Two exceptions to unknown-is-not-zero: `tokenscope/diagnose.py:diagnose` sums unknown-usage rows as 0 and does not count them; `tokenscope/summary.py:prompt_size` turns unknown input into 0 (the meter then says `ok`).

## Connected to

- **owns:** the weighted-unit formula and default windows.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [loaders](../ledger/loaders.md), [recommendations](recommendations.md).
- **looks-like-but-is-not:** `diagnose` takes one ledger (`--db`) with its own SQL and state.db reader (`tokenscope/diagnose.py:state_sessions`), not the home-wide loaders.

## If you change this

- **Hits:** `weighted` / `usage_known`: nearly every report card ([gates](gates-outcomes.md), [what-if](cost-what-if.md), [profiler](profiler.md), [export](export-share.md), [experiments](../experiments/eval-and-experiments.md), [cache](cache-analysis.md)). `attrib` (weighted totals, windows, waste): also `check`, budgets, outcomes, anomalies, latency, experiment, eval, whatif, round trips, profile, optimise, breakdown, summary, CLI and the dashboard. `breakdown`: `report`, profiler, recommendations, MCP, dashboard. `summary`: alerts, `check`, `optimise`, `profile`, dashboard, `scripts/tokenscope_digest.py`.
- **Does not hit:** the text renderers `tokenscope/summary.py:render` and `tokenscope/breakdown.py:render_models` do not reach the HTML of `tokenscope/report.py:build`. `tokenscope/prices.py:reprice_row` (USD) does not use these weights.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | runs every report |
| [mcp](../surfaces/mcp.md), [dashboard](../surfaces/standalone-dashboard.md) | reads |
