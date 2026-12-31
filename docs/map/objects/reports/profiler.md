---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: profiler
description: Context profile, latency, tool round trips and anomaly detection.
files: [tokenscope/profile.py, tokenscope/latency.py, tokenscope/roundtrip.py, tokenscope/anomalies.py]
tests: [tests/test_profile.py, tests/test_latency.py, tests/test_roundtrip.py, tests/test_anomalies.py, tests/test_anomalies_p1.py, tests/test_anomalies_states.py, tests/test_short_retention.py, tests/test_json_schemas.py]
---

# profiler

Where context and time went, and what is unusual. `profile` here is the profiler command, not a Hermes profile.

## Why this shape

Observed and estimated figures are kept apart: tool sizes are chars/4, and a tool preceding a call is not claimed to have caused it.

## Shape

- `profile.py`: aggregate report or one session's timeline: `tokenscope/profile.py:build` (pure), `tokenscope/profile.py:run`. The two modes share `tokenscope/profile.py:SCHEMA` but differ in shape; branch on `mode`.
- `latency.py`: time to first chunk, throughput, duration; retried calls are reported apart, untimed calls counted by reason: `tokenscope/latency.py:classify`, `tokenscope/latency.py:report`.
- `roundtrip.py`: calls that followed tool results, and batching candidates (`tools --round-trips`): `tokenscope/roundtrip.py:analyse`, `tokenscope/roundtrip.py:public`.
- `anomalies.py`: median/MAD scores of days and sessions against a baseline; today is not scored: `tokenscope/anomalies.py:score`, `tokenscope/anomalies.py:report`, `tokenscope/anomalies.py:load_config`.
- A day or session with any unknown-usage row has no weighted value: `tokenscope/anomalies.py:_dayval`, `tokenscope/anomalies.py:report`.
- Days whose calls expired come from the daily history: `tokenscope/history.py:past_days`. What was judged, and what not: `tokenscope/anomalies.py:_kind`; `--strict`: `tokenscope/anomalies.py:not_judged`.
- `anomalies --fail-on-anomaly` exits 1 on a high flag (`tokenscope/anomalies.py:has_high`); config errors use the `check` code.
- JSON: `schemas/profile.json:flagged_sessions` (aggregate mode only). Latency, anomalies and round trips have no own schema file; round trips are inside `schemas/tools.json:round_trips`.

## Connected to

- **owns:** anomaly floors and `anomalies.json`.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [usage-reports](usage-reports.md), [loaders](../ledger/loaders.md) (`load_latency_rows`), [gates-outcomes](gates-outcomes.md) (quality of flagged days).
- **looks-like-but-is-not:** `diagnose` and `waste` also report growth and rebuilds with their own thresholds.

## If you change this

- **Hits:** `profile`: demo (`fit`), [recommendations](recommendations.md). `latency`: recommendations, [eval](../experiments/eval-and-experiments.md). `roundtrip`: CLI, dashboard, recommendations. `anomalies`: `profile`, recommendations, eval, dashboard, and `counterfactual` (`tokenscope/anomalies.py:newcombe`, `tokenscope/anomalies.py:QUALITY_MIN_TASKS`).
- **Does not hit:** Hermes profile resolution (`tokenscope/sources.py:profile_dirs`). `check`'s context and rebuild rules (`tokenscope/gate.py:evaluate`) are separate from anomaly flags.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `profile`, `latency`, `anomalies`, `tools --round-trips` |
| [dashboard](../surfaces/standalone-dashboard.md) | anomalies, round trips |
