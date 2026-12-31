---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: loaders
description: Read-only loaders over every profile, agent ledger and state.db
files: [tokenscope/sources.py]
tests: [tests/test_v2.py, tests/test_tool_results_differential.py, tests/test_lexer_differential.py, tests/test_scan_cache.py, tests/test_sdk.py, tests/test_release_ready.py]
---

# loaders

`sources.py` is how reports find data: it walks the Hermes home, reads ledgers and `state.db` files, and returns plain dicts.

## Why this shape

Reports span profiles and SDK agents; one unreadable database must not break them, and prompt or reply text must never be returned.

## Shape

- Home: argument, `TOKENSCOPE_HOME`, `HERMES_HOME` (a profile maps to its root), Windows `LOCALAPPDATA`, `~/.hermes`: `tokenscope/sources.py:hermes_home`.
- `tokenscope/sources.py:profile_dirs` lists `default`, `profiles/*`, then `agent:<name>` from `tokenscope/agents/*`; a `tokenscope/exclude` file hides one (`tokenscope/sources.py:EXCLUDE_MARKER`).
- `agents=False` for Hermes-only reads: `tokenscope/sources.py:latest_main_by_profile`, `tokenscope/sources.py:_each_state`. `tokenscope/sources.py:latest_contexts` reads every ledger and passes over subagent calls (`tokenscope/sources.py:_main_chat`). So agent ledgers have no session metadata or tool results here.
- `tokenscope/sources.py:_load_requests` returns successful rows only; `tokenscope/sources.py:load_latency_rows` returns main calls including failures. Unreadable ledgers are skipped silently; a missing requested column raises.
- A row without a usable start time (`tokenscope/core.py:dated`; one later than the clock is not usable) is left out by every loader, so it is in no total; `tokenscope/health.py:trust` counts it.
- Days before `tokenscope/sources.py:ledger_start` are unknown, not zero.
- `tokenscope/sources.py:_load_tool_results` reads Hermes `state.db` (`messages`). It returns sizes, read path and command family, never content. Its docstring says `path` is a basename; the code returns the whole path argument.
- Commands are reduced to an allow-list (`tokenscope/sources.py:command_family`, `tokenscope/sources.py:FAMILIES`); it memoizes raw command text in process.
- Scan sharing is off by default (`tokenscope/sources.py:SCAN_TTL`). Long-lived callers set it and clear with `tokenscope/sources.py:scan_cache_clear`: `tokenscope/webdash.py`, `tokenscope/mcpserver.py`, `dashboard/plugin_api.py`. It is a module global, so restore it.
- `<home>/tokenscope/limits.json` is user config: `tokenscope/sources.py:load_config`.

## Connected to

- **owns:** profile discovery, the scan cache
- **owned-by:** every report
- **joins:** [ledger](ledger.md) through `tokenscope/core.py:reader`
- **looks-like-but-is-not:** `tokenscope/claudecode.py:load_tool_results` produces the same row shape from transcripts.
- `tokenscope/sources.py:load_outputs` is the one loader for every agent (CLI `waste`, `tools`, `profile`, `optimise`, `today`, `week`, `check`, `budgets suggest`, `whatif`, dashboard, MCP). `tokenscope/sources.py:reads_claude` decides when transcripts are read; `tokenscope/sources.py:output_coverage` says whose output was not.

## If you change this

- **Hits:** row shape changes reach report modules and `tokenscope/claudecode.py:load_tool_results`. Directory layout changes reach `tokenscope/sdk.py:ledger_path`. Tool-result output must still match the reference in `tests/test_tool_results_differential.py`, which also imports private helpers. Hermes `state.db` schema differences are handled here by column probing.
- **Does not hit:** writes and schema live in [ledger](ledger.md). `tokenscope/export.py:load_rows` (only with `all_outcomes`), `tokenscope/webdash.py`, `tokenscope/statusline.py`, `tokenscope/alert.py`, `tokenscope/diagnose.py` and `tokenscope/cachebust.py` run their own ledger SQL, so a filter changed here does not change theirs.

## Surfaces

| Surface | Role |
|---|---|
| ledgers, `state.db`, `limits.json` | reads only |
| CLI, dashboards, MCP | consume rows |
