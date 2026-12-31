---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: mcp
description: MCP server over stdio exposing seven reports as tools.
files: [tokenscope/mcpserver.py]
tests: [tests/test_mcp.py]
---

# mcp

`tokenscope mcp`: hand-written JSON-RPC 2.0, newline-delimited, standard library only.

## Why this shape

The output goes into a model's context, so results are aggregates, scrubbed and size-capped, errors are fixed text, and stdout carries only protocol.

## Shape

- Seven tools in `tokenscope/mcpserver.py:TOOLS`, dispatched by `tokenscope/mcpserver.py:RUN`; arguments are checked by `tokenscope/mcpserver.py:_args`.
- Protocol versions: `tokenscope/mcpserver.py:SUPPORTED`. Methods: `tokenscope/mcpserver.py:handle`.
- Every payload passes `tokenscope/mcpserver.py:_scrub`; limits are `tokenscope/mcpserver.py:MAX_TEXT` and `tokenscope/mcpserver.py:MAX_LINE`.
- Before a call, `tokenscope/refresh.py:update` reads new agent files, so tools are annotated read-only only with `--no-ingest` or the variable at 0.
- Results are memoised per tool, arguments, ledger file stamps and minute: `tokenscope/mcpserver.py:call_tool`, `tokenscope/mcpserver.py:_stamp`.
- `tokenscope/mcpserver.py:run` points `sys.stdout` at stderr before serving.
- A tool about agents lists the four of `tokenscope/mcpserver.py:COMPARED`, then every agent recorded through the SDK: `tokenscope/mcpserver.py:_by_agent`. Only the four can be chosen (`tokenscope/mcpserver.py:AGENTS`).
- `tokenscope/mcpserver.py:explain_session` is [session-report](../reports/session-report.md) without file, project and profile names. It reads a whole session, so it returns the window of its data line itself.

## Connected to

- **owns:** tool schemas and text summaries.
- **owned-by:** [cli](cli.md).
- **joins:** the builders in `tokenscope/dashboard_data.py:waste` and neighbours ([hermes-tabs](hermes-tabs.md)), [loaders](../ledger/loaders.md).
- **looks-like-but-is-not:** MCP tool sizes in the `tools` report are measurements of other servers, not this one.

## If you change this

- **Hits:** MCP clients configured by users (tool names and schemas are the contract); `tests/test_mcp.py`. A new finding field that holds log text must survive `_scrub`; a new `worst` kind must be added to `tokenscope/mcpserver.py:WORST_KINDS` to be passed on.
- **Does not hit:** neither agent plugin registers this server (their manifests and hooks do not mention it); editing the [plugins](agent-plugins.md) does not change it. The dashboards do not use `_scrub`.

## Surfaces

| Surface | Role |
|---|---|
| MCP clients | read |
| Ledgers | read; written by the [automatic update](../ingest/hooks-and-init.md) |
