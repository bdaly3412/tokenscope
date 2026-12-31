---
type: object
universe: live
status: verified
verified: 2026-12-26 1aedf4e
title: measurement
description: What a missing number means - known usage, bounds, comparisons, session identity.
files: [tokenscope/measure.py, tokenscope/claims.py, tokenscope/pricing.py]
tests: [tests/test_pricing.py, tests/test_silent_writes.py, tests/test_measurement_integrity.py, tests/test_claims.py, tests/test_measure_inventory.py, tests/test_report_contract.py, tests/test_invariants.py]
---

# measurement

The one place that decides what an unreported number means. The specification is `docs/measurement.md`.

## Why this shape

Reports used to decide for themselves, and disagreed: a missing cache counter was priced as uncached in one place and as no rebuild in another. An interval says exactly what the counters allow, and it adds up.

## Shape

- A row is known only with all four counters: `tokenscope/measure.py:usage_known`. Raw tokens need two: `tokenscope/measure.py:tokens_known`.
- What a row, a sum and a change could be: `tokenscope/measure.py:bounds`, `tokenscope/measure.py:add`, `tokenscope/measure.py:change`.
- A limit is met or broken only if the whole interval is: `tokenscope/measure.py:compliance`.
- A sum or count over items that may not have reported: `tokenscope/measure.py:total`, `tokenscope/measure.py:tally`.
- Who never reports cache writes, so that their 0 is unknown: `tokenscope/measure.py:silent_writers`, `tokenscope/measure.py:cache_write`. Every rebuild count goes through them.
- A rate over the calls that reported it, and the least a share can be: `tokenscope/measure.py:cache_read_share`, `tokenscope/measure.py:least_share`.
- A claim (cheaper, dearer) survives every missing number: `tokenscope/claims.py:worst_case`, `tokenscope/claims.py:cheaper`. A failed call's assumed limit: `tokenscope/measure.py:claim_bounds`.
- Calls that a source counted and never stored raise only the high end: `tokenscope/capture.py:load`, on the [health](health.md) card.
- How a stored result was priced, and pricing several again with one set: `tokenscope/pricing.py:record`, `tokenscope/pricing.py:align`, `tokenscope/pricing.py:of_kept`.
- Session ids are unique per profile only: `tokenscope/measure.py:session_key`, `tokenscope/measure.py:separate_sessions`.

## Connected to

- **owns:** the meaning of missing usage.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [usage-reports](usage-reports.md), [gates-outcomes](gates-outcomes.md), [eval-and-experiments](../experiments/eval-and-experiments.md).
- **looks-like-but-is-not:** `tokenscope/diagnose.py:weighted` prices a known row and raises on any other. A new caller, or a new sum of raw counters, has to be listed in `tests/test_measure_inventory.py`.

## If you change this

- **Hits:** every total, budget rule and experiment verdict. A weight, threshold or bound: raise `tokenscope/pricing.py:RULES` (CONTRIBUTING.md).
- **Does not hit:** what is stored: the ledger keeps NULL for a counter that was not reported.

## Surfaces

| Surface | Role |
|---|---|
| All reports | reads |
