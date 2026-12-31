---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: cache-analysis
description: Prompt-cache busts, a semantic-cache simulation and compression audit.
files: [tokenscope/cachebust.py, tokenscope/cachesim.py, tokenscope/compress.py]
tests: [tests/test_cachebust.py, tests/test_silent_writes.py, tests/test_cachesim.py, tests/test_v2.py, tests/test_experiment.py, tests/test_upgrade.py]
---

# cache-analysis

Three separate questions about caching: why a prompt cache broke (`cachebust`), what a response cache would save (`cache-sim`), what compression did (`compress-audit`).

## Why this shape

Cache-bust has to see the request before it is sent, so it has a hook side and a read side. It keeps keyed hashes, never text.

## Shape

- `cachebust.py`: opt-in hashing hook and report: `tokenscope/cachebust.py:Fingerprinter`, `tokenscope/cachebust.py:report`, `tokenscope/cachebust.py:classify`.
- One rule decides whether a pair is a break: `tokenscope/cachebust.py:lost_prefix`. Where writes are never reported (`tokenscope/measure.py:silent_writers`) it uses reads alone.
- A cause is named only with evidence, else `unknown`: `tokenscope/cachebust.py:CAUSES`. Changing the hashing needs a bump of `tokenscope/cachebust.py:HASH_SCHEME`.
- Not read-only: `cachebust on/off` writes the key and settings beside the ledger, and `off` deletes stored digests: `tokenscope/cachebust.py:set_enabled`, `tokenscope/cachebust.py:forget`.
- `cachesim.py`: offline simulation over state.db turns and ledger rows; text is compared in process and never output: `tokenscope/cachesim.py:load_turns`, `tokenscope/cachesim.py:simulate`, `tokenscope/cachesim.py:SCHEMA`. Claude Code transcripts are not read.
- Unknown-cost turns fill the simulated cache but are never counted as savings: `tokenscope/cachesim.py:simulate`.
- `compress.py`: measured before/after of rows with `aux_task == 'compression'`: `tokenscope/compress.py:events`, `tokenscope/compress.py:audit`.
- In `tokenscope/compress.py:events` a next call with unknown cache reads is `unreported`, neither rebuilt nor kept. `experiment` counts it against the change. The cache write after a compression is null for a provider that never reports one; a rebuild is judged by reads.
- `cache-sim` prices need a configured multiplier (`tokenscope/counterfactual.py:price_factor`), unlike the usage reports' 1.0 default.

## Connected to

- **owns:** fingerprint key/settings files, the cache-bust causes.
- **owned-by:** [observe-a-call](../../processes/observe-a-call.md) (hook side), [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [observer](../ledger/observer.md), [ledger](../ledger/ledger.md), [cost-what-if](cost-what-if.md) (pricing for `cache-sim`).
- **looks-like-but-is-not:** cache rebuild counts in [usage-reports](usage-reports.md) and [gates](gates-outcomes.md) are a write-size threshold on ledger rows, not this hash diagnosis.

## If you change this

- **Hits:** `cachebust`: CLI, [composition](composition.md) (`lost_prefix`, `classify`, `MIN_LOST`), the plugin's `__init__.py`, `dashboard/plugin_api.py`, `benchmarks/cachebust.py`; the row type is `tokenscope/core.py:Fingerprint`, written by the observer. `compress`: CLI, [experiment](../experiments/eval-and-experiments.md), `scripts/tokenscope_digest.py`. `cachesim`: CLI only.
- **Does not hit:** `compressexp.py` (the paired compression experiment) does not import `compress.py`. `diagnose`'s `cache_rebuilds` (`tokenscope/diagnose.py:diagnose`) does not use `cachebust`. `tokenscope/ttlcache.py:TTLCache` is an in-memory result cache, unrelated.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `cachebust`, `cache-sim`, `compress-audit` |
| Hermes plugin | writes fingerprints when on |
