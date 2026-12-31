---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: opencode
description: Ingest the OpenCode SQLite session database
files: [tokenscope/opencode.py]
tests: [tests/test_opencode.py, tests/test_model_id.py, tests/test_agent_profiling.py, tests/test_composition_sources.py, tests/test_history_config.py]
---

# opencode

`opencode.py` reads OpenCode v2's `opencode*.db` and records one event per assistant message and per completed compaction (`auxiliary`), as agent `opencode`.

## Why this shape

Message JSON holds prompts and tool output, so SQL extracts only the mapped fields and content never enters Python.

## Shape

- `--opencode-dir`, `OPENCODE_DATA_DIR`, `XDG_DATA_HOME`, `~/.local/share/opencode`: `tokenscope/opencode.py:default_dir`.
- `tokenscope/opencode.py:databases` takes `opencode.db` and `opencode-*.db`, or a `.db` path given directly. Opened `mode=ro` (`tokenscope/opencode.py:_ro`).
- The allowlist of JSON paths is `tokenscope/opencode.py:_COLUMNS`; table `session_message`, else counted and skipped (`tokenscope/opencode.py:_rows`). v1 JSON files are not read.
- `tokenscope/opencode.py:_event`: id `oc-` + hash of session and message; input = input + cache read + cache write; output = output + reasoning; any missing part leaves the total unknown.
- `agent`, `variant` and the session's version are the setup of a call ([sdk-and-otel](sdk-and-otel.md)).
- Successful rows without a completion time are skipped as `in_progress`; errored rows are recorded as failures.
- `tokenscope ingest` reads every row; stored rows are only completed (`tokenscope/claudecode.py:complete`). The automatic update (`changed=True`) reads the sessions touched since a day before the last read (`tokenscope/opencode.py:_touched`), whole, because their totals are compared; and none when the database and its WAL match the checkpoint (`tokenscope/opencode.py:marks`).
- The session totals are compared with the calls (`tokenscope/opencode.py:_totals`, `tokenscope/opencode.py:_captured`); the difference is kept by `tokenscope/capture.py:save`.
- Report time, nothing stored: `tokenscope/opencode.py:load_tool_results` and `tokenscope/opencode.py:session_meta` read tool and text parts, `directory` and `parent_id`; `tokenscope/opencode.py:load_contexts` sizes the recorded instruction blocks for [composition](../reports/composition.md). `tokenscope/opencode.py:_uncovered` counts sessions with usage and no assistant message.

## Connected to

- **owns:** `opencode` agent rows
- **owned-by:** `tokenscope ingest opencode` (`tokenscope/opencode.py:run`)
- **joins:** [health](../reports/health.md), [sdk-and-otel](sdk-and-otel.md), [hooks-and-init](hooks-and-init.md)
- **looks-like-but-is-not:** Hermes `state.db`, also SQLite session data, is read by [loaders](../ledger/loaders.md).

## If you change this

- **Hits:** the `event_id` recipe re-inserts history. A new extracted field must be in `tokenscope/sdk.py:FIELDS` or validation rejects the event. `tokenscope/init.py:collect` uses `default_dir`, `databases` and positional `ingest`; `tokenscope/init.py:_agent` requires the path to be a directory, so `init` does not find a database file that `ingest` accepts.
- **Does not hit:** there is no OpenCode hook: `tokenscope/hookrun.py:AGENTS` is Claude Code and Codex only.

## Surfaces

| Surface | Role |
|---|---|
| `opencode*.db` | reads (SQLite may create `-shm`) |
| agent ledger | writes |
