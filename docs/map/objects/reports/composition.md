---
type: object
universe: live
status: verified
verified: 2026-12-31 7caef8b
title: composition
description: What a request's context is made of - parts that repeat, break the cache, grow or show no use.
files: [tokenscope/composition.py]
tests: [tests/test_composition.py, tests/test_composition_sources.py, tests/test_json_schemas.py, tests/test_dashboard_memory.py]
---

# composition

`tokenscope composition`. Not `tokenscope context` (prompt size) nor `tokenscope/context.py` (a loopback fixture).

## Why this shape

Provider counters and sizes of recorded text are different things, so each block carries a `basis` and the two are never added. Only a remainder uses both: the unexplained part, and the bound on a first prompt. A sequence is only read inside one context, because a ledger session can hold several.

## Shape

- `tokenscope/composition.py:load` reads rows, session files and digests (`tokenscope/composition.py:read_contexts`; `few` reads the records of the given sessions only); `tokenscope/composition.py:build` is pure. Sessions are read whole, not cut at the window; `tokenscope/sources.py:load_active_calls` leaves the rest of the history in SQLite, so memory grows with the window (`tests/test_dashboard_memory.py`).
- A context is one window of one session: `tokenscope/composition.py:_owner` places a call. Claude Code calls are placed by transcript file (`tokenscope/claudecode.py:load_contexts`), since subagents share the parent's session id in the ledger.
- What was loaded comes from one shape, `tokenscope/claudecode.py:new_context`, filled by `load_contexts` in `claudecode.py`, `codex.py` and `opencode.py`; `tokenscope/composition.py:_hermes_state` reads the length of Hermes' stored system prompt.
- `tokenscope/composition.py:_place` gives each item the span of requests that carried it: until a recorded compaction or a drop below `tokenscope/composition.py:DROP`. A `lasting` item (system prompt) stays through both.
- `tokenscope/composition.py:_start` bounds the parts a source does not record, from first prompts.
- `tokenscope/composition.py:_pair` judges one pair for a cache break by `tokenscope/cachebust.py:lost_prefix`, with `tokenscope/cachebust.py:classify` or a recorded change for the cause. `tokenscope/composition.py:_runs` finds the stretches growth is read in.
- `tokenscope/composition.py:_never` names listings and definitions without a recorded use; Hermes only gives a count, from `tokenscope/cachebust.py:FINGERPRINT_FIELDS` (`tool_count`).
- `tokenscope/composition.py:_support` says per source and question what could be answered, and what is measured, estimated and not recorded (`tokenscope/composition.py:UNRECORDED`). Unavailable is `null` with a reason.
- JSON: `schemas/composition.json:tokenscope.composition.v1`.

## Connected to

- **owns:** the five definitions in [docs/composition.md](../../../composition.md) and the 5,000-token threshold.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [cache-analysis](cache-analysis.md), [claude-code](../ingest/claude-code.md), [codex](../ingest/codex.md), [opencode](../ingest/opencode.md), [loaders](../ledger/loaders.md), [measurement](measurement.md).
- **looks-like-but-is-not:** [profiler](profiler.md) and `waste` show re-read tokens as an upper bound over a window; `waste` tests unreferenced results from 20,000 tokens.

## If you change this

- **Hits:** [session-report](session-report.md) (`read_contexts`, `_place`, `_gap`), the standalone dashboard (`tokenscope/dashboard_data.py:composition`), the schema, `docs/composition.md` (it states the thresholds and the table of sources) and the inventory in `tests/test_measure_inventory.py:RAW`.
- **Does not hit:** `optimise`, `profile`, `waste` and the Hermes tabs do not read this module.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `composition` |
