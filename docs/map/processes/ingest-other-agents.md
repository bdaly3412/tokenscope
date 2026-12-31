---
type: process
universe: live
status: verified
verified: 2026-12-26 514bcda
title: ingest-other-agents
description: Other agents' usage is read and written to per-agent ledgers
---

# ingest-other-agents

Usage from Claude Code, Codex, OpenCode or OTLP is mapped to `tokenscope.usage.v1` events and recorded in one ledger per agent.

## Input → Movement → Output

A person runs `ingest` or `init`, a plugin hook spawns an ingest, or an exporter posts OTLP to the receiver. An adapter reads the source without changing it and maps each call to an event with a stable id. The SDK validates and inserts them, and reports show them as `agent:<name>`.

## Why this shape

Writing rows straight from an adapter would skip validation, retention and the disk budget. Random ids would double count on every rerun, since sources are re-read.

## Steps

1. Trigger: `tokenscope/cli.py:_ingest` (under a 10 s busy wait set by `tokenscope/cli.py:main`), `tokenscope/init.py:collect`, `tokenscope/hookrun.py:trigger`, or `tokenscope/otel.py:run_receiver`.
2. Read and map: `tokenscope/claudecode.py:ingest`, `tokenscope/codex.py:ingest`, `tokenscope/opencode.py:ingest`, `tokenscope/otel.py:ingest`.
3. `tokenscope/sdk.py:record_files` (OTLP: `tokenscope/sdk.py:record_many`) validates (`tokenscope/sdk.py:validate`), builds rows (`tokenscope/sdk.py:_row`) and inserts into `tokenscope/sdk.py:ledger_path`; repeats are no-ops.
4. Rows already stored are completed: Claude Code by `tokenscope/claudecode.py:_upgrade`, Codex and OpenCode by `tokenscope/claudecode.py:complete`.
5. Codex only: the checkpoint is saved after a successful write without `--since`.
6. `tokenscope/sources.py:profile_dirs` includes the agent ledger in reports.

## If you change this

- **Hits:** event-id recipes (re-inserts history), and `tokenscope/sdk.py:validate` for every source. A new adapter needs its id prefix in `tokenscope/sdk.py:FILE_IDS`: rows of files expire by call time, so a re-read never stores an expired one again.
- **A new agent** also needs `tokenscope/cli.py:_ingest` and its `ingest` subparser, `tokenscope/init.py:AGENTS` and `tokenscope/init.py:collect`, `tokenscope/share.py:AGENTS`, `tokenscope/optimise.py:NAMED_AGENTS` (unlisted agents show as `sdk`), `tokenscope/mcpserver.py:AGENTS` and `tokenscope/mcpserver.py:COMPARED`, a card for its module and a page in `docs/`.
- **Does not hit:** Hermes capture ([observe-a-call](observe-a-call.md)) shares only the ledger code. Tool results, projects and child sessions are not ingested; reports read the agents' files live (`tokenscope/claudecode.py:load_tool_results`, `tokenscope/sources.py:load_agent_tool_results`, `tokenscope/sources.py:load_sessions`).

## See

- Objects: [claude-code](../objects/ingest/claude-code.md), [codex](../objects/ingest/codex.md), [opencode](../objects/ingest/opencode.md), [sdk-and-otel](../objects/ingest/sdk-and-otel.md), [hooks-and-init](../objects/ingest/hooks-and-init.md)
