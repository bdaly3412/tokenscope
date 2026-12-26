---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: lab
description: Opt-in offline sandbox and the loopback context fixture; mostly not wired into the product.
files: [tokenscope/lab/__init__.py, tokenscope/lab/analysis.py, tokenscope/lab/artifacts.py, tokenscope/lab/policy.py, tokenscope/context.py]
tests: [tests/test_lab.py, tests/test_lab_policy.py, tests/test_context_attribution.py]
---

# lab

Experimental pieces for context attribution. Only the fixture observer and `context inspect` are reachable from the product.

## Why this shape

Ideas are tried on caller-supplied or loopback data, so nothing experimental touches real prompts, routing or spend.

## Shape

- `context.py`: records one user-text slot of requests to a loopback fixture model, then `context inspect` reads it back: `tokenscope/context.py:FixtureContext`, `tokenscope/context.py:inspect_fixture`. The plugin registers it only when `TOKENSCOPE_CONTEXT_FIXTURE_PORT` is set (`__init__.py:register`).
- It accepts only provider `custom`, model `fixture-model` and that 127.0.0.1 URL (`tokenscope/context.py:FixtureContext._key`); it stores lengths, ordinals and usage, no text, in `context-fixture.json` beside the ledger.
- `lab/__init__.py`: package marker.
- `lab/analysis.py`: retained-token and prefix-change analysis, used by `inspect_fixture`: `tokenscope/lab/analysis.py:analyse`. Its `tokenscope/lab/analysis.py:route` is advisory and has no caller outside tests.
- `lab/artifacts.py`: scoped, expiring raw-result store that **does keep content**, only with `approved=True`: `tokenscope/lab/artifacts.py:Artifacts`. Used by `benchmarks/offline.py` and tests only.
- `lab/policy.py`: monthly-spend allocation and budget/loop findings, never enforced: `tokenscope/lab/policy.py:allocate`, `tokenscope/lab/policy.py:inspect`. Tests only.

## Connected to

- **owns:** the fixture evidence file.
- **owned-by:** nothing in the report processes.
- **joins:** [agent-plugins](../surfaces/agent-plugins.md) (registration), [cli](../surfaces/cli.md).
- **looks-like-but-is-not:** `tokenscope context` without `inspect` is the real context meter (`tokenscope/summary.py:context_meter`, [usage-reports](../reports/usage-reports.md)). `lab/policy` budgets are not `check` budgets ([gates](../reports/gates-outcomes.md)). `lab/artifacts` is not the ledger.

## If you change this

- **Hits:** `context.py`: the plugin's fixture registration, `context inspect`, `benchmarks/context.py`. `tokenscope/lab/analysis.py:analyse`: `context inspect` output. `artifacts`: the offline benchmark.
- **Does not hit:** the context meter, alerts, `route simulate`, `check`. `policy.py` changes reach no command.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `context inspect` |
| Hermes plugin | fixture observer, env-gated |
