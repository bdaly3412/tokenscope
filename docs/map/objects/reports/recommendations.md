---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: recommendations
description: tokenscope optimise: rule-based findings with evidence levels over one snapshot.
files: [tokenscope/optimise.py, tokenscope/hermesconfig.py, tokenscope/modelcaps.py]
tests: [tests/test_optimise.py, tests/test_optimise_workload.py, tests/test_rec_accuracy.py, tests/test_rec_mutations.py, tests/test_rec_intel_tools.py, tests/test_r03_context.py, tests/test_hermesconfig.py]
---

# recommendations

`tokenscope optimise` (alias `optimize`; the product word is "recommendations") turns recorded usage into findings. It changes and runs nothing.

## Why this shape

Data is loaded once, each rule reads that snapshot, and impacts are never summed: findings overlap. A broken rule is listed in `rule_errors` instead of hiding the others.

## Shape

- `optimise.py`: snapshot, rules, ranking, text: `tokenscope/optimise.py:Snapshot`, `tokenscope/optimise.py:build`, `tokenscope/optimise.py:run`. Tests build one from memory: `tokenscope/optimise.py:Snapshot.of`.
- `hermesconfig.py`: read-only, allowlisted view of a profile's `config.yaml`: `tokenscope/hermesconfig.py:ALLOWLIST`, `tokenscope/hermesconfig.py:advise`. Precise advice only for `tokenscope/hermesconfig.py:VERIFIED_VERSION` with every value read; otherwise conditional.
- `modelcaps.py`: context window per exact model string from `limits.json` or Hermes' probe cache, never guessed: `tokenscope/modelcaps.py:resolve`.
- Rule list: `tokenscope/optimise.py:RULES`. There is no R11; R14 runs only with `--project` (`tokenscope/optimise.py:r14_project`).
- Every finding goes through `tokenscope/optimise.py:finding` (`additive=False`); levels `tokenscope/optimise.py:LEVELS`, tiers `tokenscope/optimise.py:TIERS`; order is `tokenscope/optimise.py:rank_key`, no numeric score.
- Problems: `tokenscope/optimise.py:_group` is the only place that groups findings; `tokenscope/optimise.py:top_problems` is what a surface shows, `tokenscope/optimise.py:relation_text` the words for a relation.
- Outcomes and compression experiments are shared stores; `include_shared_evidence=False` skips them: `tokenscope/optimise.py:Snapshot`.
- JSON: `schemas/recommendations.json:tokenscope.recommendations.v1`; non-finite numbers are rejected (`tokenscope/optimise.py:_finite`).
- Untrusted names are cleaned for output: `tokenscope/optimise.py:clean`.

## Connected to

- **owns:** rule ids, finding shape, thresholds.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [finding-lifecycle](../experiments/finding-lifecycle.md), [usage-reports](usage-reports.md), [profiler](profiler.md), [gates-outcomes](gates-outcomes.md), [cost-what-if](cost-what-if.md), [experiments](../experiments/eval-and-experiments.md).
- **looks-like-but-is-not:** `tokenscope/summary.py:first_action` is the one-line `FIRST:` advice in `today`/`week`/`profile`, not these rules. `route recommend` is a routing search ([what-if](cost-what-if.md)).

## If you change this

- **Hits:** finding fields, `build`'s document or the `_LEVEL_TEXT`/`_TIER_TEXT` names, or how findings are grouped (`tests/test_problems.py` compares every surface): [export-share](export-share.md) (`share`), `report`'s HTML section, `init`, the dashboard, `schemas/recommendations.json`. `clean` also: MCP. `scripts/bench_optimise.py` times it.
- **Does not hit:** `today`/`week` advice (`first_action`), `waste` findings (`tokenscope/attrib.py:waste_report`). `hermesconfig` is not what `experiment` uses to read config (`tokenscope/experiment.py:config_snapshot`); `modelcaps` explicit `context_windows` also set the meter's cap for agents other than Hermes (`tokenscope/summary.py:context_chats`).

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `optimise`, `--explain`, `--json` |
| [hooks-and-init](../ingest/hooks-and-init.md), [dashboard](../surfaces/standalone-dashboard.md) | read findings |
