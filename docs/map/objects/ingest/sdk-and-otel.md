---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: sdk-and-otel
description: The usage.v1 write path for agents, and OTLP/JSON input
files: [tokenscope/sdk.py, tokenscope/otel.py]
tests: [tests/test_sdk.py, tests/test_otel.py, tests/test_integrity.py, tests/test_model_id.py, tests/test_history_config.py]
---

# sdk-and-otel

`sdk.py` is the one door into agent ledgers (`tokenscope.usage.v1`); `otel.py` maps OTLP/JSON spans and Claude Code logs onto it.

## Why this shape

Every non-Hermes source is validated by the same rules and lands in the same `requests` table, so reports need no per-source code.

## Shape

- `tokenscope/sdk.py:validate`: unknown keys are rejected (`tokenscope/sdk.py:FIELDS`), identifiers only, token and split consistency in `tokenscope/sdk.py:_check_consistent`; errors never echo values.
- `tokenscope/sdk.py:_row` must build the same tuple as `tokenscope/core.py:project`.
- `tokenscope/sdk.py:record_many`: one transaction per agent, so a later failure keeps earlier agents; then best-effort pruning.
- `tokenscope/sdk.py:record_files` is the way in for calls read from an agent's files: kept by call time (`tokenscope/sdk.py:FILE_DAYS`), older ones never stored, those `--since` leaves out noted per session, deleted only after `tokenscope/history.py:roll`, the oldest evicted when the ledger is full. Its notes are the `files` entry of `ledger_meta` (`tokenscope/sdk.py:file_meta`); those from before schema 5 are not trusted, because 0.10.0 may have written since (`tokenscope/sdk.py:FILE_SCHEMA`). Its `read` part says when a folder (as a hash, `tokenscope/sdk.py:folder_id`) was last read in full. `tokenscope/sdk.py:FILE_IDS` tells these rows from live ones by event id prefix.
- The setup of a call (`tokenscope/core.py:SETUP_FIELDS` and `project`) becomes `row.setup`. For agents' files `tokenscope/sdk.py:setup_word` decides what is kept as it is and what as a keyed hash; the key is `setup.key` beside the ledger (`tokenscope/sdk.py:setup_key`).
- An answered request that a transcript, OTLP or an SDK event already recorded for the agent is not stored again: `tokenscope/sdk.py:_drop_twins`.
- `tokenscope/sdk.py:track` wraps a caller's code: it re-raises the caller's exception and only logs recording failures.
- An event's `task_id` goes in the `hermes_task_id` column plus a `task_bindings` row, so the ledger's view reads it as explicit. `tokenscope/sdk.py:define_task` and `tokenscope/sdk.py:bind_task` call [tasks](../reports/tasks.md).
- OTLP reads allowlisted attributes only (`tokenscope/otel.py:SPAN_KEYS`, `tokenscope/otel.py:LOG_KEYS`); JSON, no protobuf.
- Span agent is `--agent` or `service.name` (`tokenscope/otel.py:ingest`); logs default to `claude-code` (`tokenscope/otel.py:map_log`). Log time is treated as request end.
- Receiver: loopback only (`tokenscope/otel.py:Server`), refuses `Origin`, serialises writes with a lock, at most `tokenscope/otel.py:MAX_HANDLERS` requests (`tokenscope/otel.py:_Handler`).
- `tokenscope record` and the receiver keep the 50 ms busy wait; only `tokenscope ingest` raises it (`tokenscope/cli.py:main`).

## Connected to

- **owns:** `<home>/tokenscope/agents/<agent>/tokenscope/ledger.sqlite3` (`tokenscope/sdk.py:ledger_path`)
- **owned-by:** SDK users, `tokenscope record` (`tokenscope/cli.py:_record`), `ingest otlp`, `otlp-receiver`
- **joins:** [ledger](../ledger/ledger.md), [claude-code](claude-code.md), [codex](codex.md), [opencode](opencode.md)
- **looks-like-but-is-not:** the Hermes observer writes profile ledgers and does not use `sdk`.

## If you change this

- **Hits:** `validate` changes reach the three transcript adapters (through `record_files`), OTLP and `tokenscope/cli.py:_record`. The event schema is a public contract (`docs/sdk.md:tokenscope.usage.v1`). Span attribute names are shared with `tokenscope/export.py`, whose output `tokenscope/otel.py:map_span` reads back. ID and number validators are shared with Hermes rows (`tokenscope/core.py:identifier`, `tokenscope/core.py:model_id`).
- **Does not hit:** `tokenscope/core.py:project` does not call `validate`, so a new rule here does not apply to Hermes rows. `tokenscope/export.py` does not change by editing the mapping in `otel.py`.

## Surfaces

| Surface | Role |
|---|---|
| Python callers, stdin/files, HTTP exporters | send events |
| agent ledgers | written |
