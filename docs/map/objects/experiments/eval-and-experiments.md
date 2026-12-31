---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: eval-and-experiments
description: Before/after experiments, eval suites and paired compression experiments.
files: [tokenscope/experiment.py, tokenscope/paired.py, tokenscope/evalharness.py, tokenscope/compressexp.py]
tests: [tests/test_experiment.py, tests/test_experiment_quality.py, tests/test_eval.py, tests/test_compressexp.py, tests/test_compressexp_failed_calls.py, tests/test_paired.py, tests/test_experiment_claims.py, tests/test_short_retention.py, tests/test_eval_claims.py]
---

# eval-and-experiments

Did the change help? Compare time windows, run a suite twice, or run paired arms.

## Why this shape

Cost alone rewards doing the job badly, so savings are gated on quality. You apply the change; TokenScope only measures.

## Shape

- `experiment.py`: record a lever change, compare before vs after: `tokenscope/experiment.py:start`, `tokenscope/experiment.py:report`, `tokenscope/experiment.py:quality`, `tokenscope/experiment.py:gated`.
- Its store is outside the Hermes home, in Documents: `tokenscope/experiment.py:STORE`. `stop` keeps the result there: `tokenscope/experiment.py:keep_result`.
- Lost records are set against an improvement: `tokenscope/experiment.py:_controls`, `tokenscope/experiment.py:_attach`, `tokenscope/experiment.py:_orphans`. Rules: [measurement.md](../../../measurement.md#lost-records).
- `evalharness.py`: runs a suite, writes a manifest without prompts or output, compares two runs: `tokenscope/evalharness.py:run_suite`, `tokenscope/evalharness.py:compare_runs`. Cost is attributed by time window, concurrent activity included.
- `compressexp.py`: order-balanced arms, each block one eval run: `tokenscope/compressexp.py:run_experiment`, `tokenscope/compressexp.py:report`. Declared conditions are judged in `tokenscope/compressexp.py:_conditions`; only `met` can lead to a recommendation, and `tokenscope/compressexp.py:_stop_if_void` ends the runs early. LLM attempts need `--confirm-spend`.
- Directions in `experiment` and `eval` cost come from `tokenscope/claims.py:cheaper`, with missing numbers set against them: `tokenscope/experiment.py:compare`, `tokenscope/evalharness.py:cost_bounds`. In paired arms one pair of unknown cost leaves no direction: `tokenscope/paired.py:left_out`. Use that was never stored widens these, and a period with deleted calls has no verdict (`tokenscope/experiment.py:DELETED`; [health](../reports/health.md)). Nor does one scheduled pair that is missing: `tokenscope/compressexp.py:_scheduled`.
- Runs priced with other multipliers are priced again, or get no cost verdict: `tokenscope/evalharness.py:priced_alike` ([measurement](../reports/measurement.md)).
- `paired.py`: paired log-ratio statistics, stdlib only: `tokenscope/paired.py:ratio_interval`, `tokenscope/paired.py:pairs_needed`, `tokenscope/paired.py:verdict`.
- All three report what was measured on this machine, not proof: `tokenscope/experiment.py:NOTE`.
- No files in `schemas/`; `compressexp` output carries `tokenscope/compressexp.py:SCHEMA`.

## Connected to

- **owns:** experiments.json, eval manifests, compression experiment manifests.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md) for the reading half.
- **joins:** [finding-lifecycle](finding-lifecycle.md), [gates-outcomes](../reports/gates-outcomes.md), [loaders](../ledger/loaders.md), [cache-analysis](../reports/cache-analysis.md).
- **looks-like-but-is-not:** [lab](lab.md) is an unwired sandbox. `compress-audit` (`tokenscope/compress.py:audit`) observes past events; `compress-experiment` runs new ones.

## If you change this

- **Hits:** `experiment`: [history](../reports/history.md) (its verdict), eval (imports it for the bootstrap, the claim check and the source check), CLI, `scripts/tokenscope_digest.py`. `evalharness`: `compressexp`, `benchmarks/attribution_check.py`. `compressexp.report`: [recommendations](../reports/recommendations.md) and [finding-lifecycle](finding-lifecycle.md) read its verdicts. `experiment.json` in `benchmarks/focused/` has to equal what its `experiment.py` describes. `paired`: `compressexp` and `benchmarks/`.
- **Does not hit:** `paired.py` does not drive `experiment` or `eval compare` (their intervals are bootstrap/Newcombe). `tokenscope/outcomes.py:paired` is another function.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `experiment`, `eval`, `compress-experiment` |
| `scripts/tokenscope_digest.py` | reads experiment status |
