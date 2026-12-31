---
type: object
universe: live
status: verified
verified: 2026-12-31 81709bb
title: session-report
description: Why one session was heavy, and two sessions side by side (`tokenscope session`).
files: [tokenscope/session.py]
tests: [tests/test_session.py, tests/test_json_schemas.py, tests/test_invariants.py]
---

# session-report

`tokenscope session ID`. Not `sessions` (the list) nor `profile --session` (one row per call).

## Why this shape

It has almost no calculation of its own, so it cannot disagree with the list, the dashboard or `composition`. It reads the records of the asked sessions only, so a home with 10,000 sessions answers in under a second.

## Shape

- `tokenscope/session.py:find` turns what the user typed into one (profile, session id) or raises `tokenscope/session.py:Unclear` with the candidates; exit 3.
- `tokenscope/session.py:load` reads the rows of these sessions and their children (`tokenscope/sources.py:load_session_attempts`), and their contexts (`tokenscope/composition.py:read_contexts`).
- Usage and rebuild count are `tokenscope/breakdown.py:session_entry`, the entry of `sessions` and the dashboard.
- `tokenscope/session.py:_growth` compares neighbouring calls of one context only. What entered is an estimate, null where the agent's files could not be read.
- `tokenscope/session.py:_children`: Claude Code subagents are inside the session and its total; children of Hermes, Codex and OpenCode are sessions of their own and are not. `tokenscope/session.py:_family` finds them.
- Files read again and the first thing to look at are `tokenscope/attrib.py:repeated_reads`, `tokenscope/attrib.py:waste_report` and `tokenscope/summary.py:first_action`.
- JSON: `schemas/session.json:tokenscope.session.v1`.

## Connected to

- **joins:** [usage-reports](usage-reports.md), [composition](composition.md), [loaders](../ledger/loaders.md), [measurement](measurement.md).
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).

## If you change this

- **Hits:** the schema, `docs/session.md`, and `tests/synthetic_homes.py:Home.ask`, which asks the command about every session.
- **Also hits:** the MCP tool `explain_session` (`tokenscope/mcpserver.py:explain_session`), which passes on every field but the names of files, projects and profiles.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `session` |
| [mcp](../surfaces/mcp.md) | `explain_session` |
