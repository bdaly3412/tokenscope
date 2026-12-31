---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: cost-what-if
description: Offline estimates: policy replay, other models, routing, plus an unwired USD price sheet.
files: [tokenscope/prices.py, tokenscope/whatif.py, tokenscope/counterfactual.py, tokenscope/routing.py, tokenscope/route_recommend.py]
tests: [tests/test_whatif.py, tests/test_v051.py, tests/test_counterfactual.py, tests/test_routing.py, tests/test_route_recommend.py, tests/test_model_claims.py, tests/test_model_id.py, tests/test_integrity.py, tests/test_capture_verdicts.py, tests/test_deleted_callers.py]
---

# cost-what-if

Simulations over recorded rows: "what if" for context policy, model choice and routing. No model is called and no request is changed.

## Why this shape

An estimate must not look like a measurement: results are weighted proxy units with stated assumptions, and quality is only what was observed on the target model.

## Shape

- `whatif.py`: replays sessions' prompt sizes under a context policy (upper bound on savings); a session with unknown usage is left out whole: `tokenscope/whatif.py:whatif`.
- `counterfactual.py`: re-prices recorded outcome tasks on another model, with its observed pass rate: `tokenscope/counterfactual.py:compare`, `tokenscope/counterfactual.py:SCHEMA`.
- `routing.py`: `route simulate`; policies may use only pre-call facts: `tokenscope/routing.py:simulate`, `tokenscope/routing.py:parse_policy`, `tokenscope/routing.py:HINDSIGHT`.
- `route_recommend.py`: searches policies using `simulate` as the only evaluator; writes a policy file only with `--write`: `tokenscope/route_recommend.py:recommend`, `tokenscope/route_recommend.py:_write`.
- Tasks whose model is not established count against every claim about one: `tokenscope/counterfactual.py:by_model`, `tokenscope/counterfactual.py:rate_ends` (routing uses both).
- Calls known to be missing are set against a saving and against the model of a task: `tokenscope/capture.py:load`, `tokenscope/routing.py:gap_text`; the search itself does not see them, so a larger gap cannot lead it to a better answer. The same goes for deleted calls (`tokenscope/outcomes.py:Deleted`).
- A model without a configured multiplier has unknown cost, not 1.0: `tokenscope/counterfactual.py:price_factor`; routing refuses such a target.
- `prices.py`: dated USD sheet, None never 0: `tokenscope/prices.py:SHEET`, `tokenscope/prices.py:quote_row`. **No module in the package imports it**; only tests do. It is a library, not a command.

## Connected to

- **owns:** price sheet, policy file format, switch penalty.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [gates-outcomes](gates-outcomes.md) (tasks), [usage-reports](usage-reports.md) (`weighted`).
- **looks-like-but-is-not:** `limits.json` multipliers are the cost input, not `prices.py`. `tokenscope/lab/analysis.py:route` is an unrelated advisory stub ([lab](../experiments/lab.md)).

## If you change this

- **Hits:** `counterfactual` (`InputError`, `price_factor`, `units`, bands): routing, route_recommend, [cache-analysis](cache-analysis.md) (`cache-sim`), [recommendations](recommendations.md). `routing`: route_recommend. `whatif`, `route_recommend`: CLI only.
- **Does not hit:** `prices.py` edits change no report. `whatif` does not feed `counterfactual` or `routing`. `route` never changes Hermes' routing.
- **Prices:** follow the update rule in `docs/prices.md` (add a dated entry, never edit an old number); tests pin rates and dates. Multipliers are matched in two places: `tokenscope/counterfactual.py:price_factor` and `tokenscope/diagnose.py:_multiplier`.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `whatif`, `counterfactual`, `route simulate`, `route recommend` |
