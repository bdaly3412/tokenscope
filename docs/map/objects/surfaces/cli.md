---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: cli
description: The tokenscope command line: parser, dispatch, and the alert, doctor and version commands.
files: [tokenscope/cli.py, tokenscope/__init__.py, tokenscope/__main__.py, tokenscope/source_overlap.py]
tests: [tests/test_cli_help.py, tests/test_version_flag.py, tests/test_v2.py, tests/test_review_cli.py, tests/test_context_alert.py, tests/test_release_ready.py, tests/test_source_overlap.py]
---

# cli

One argparse program behind three entry points: the console script, `python -m tokenscope` and `hermes tokenscope`.

## Why this shape

Most commands are a lazy import of the module that owns them, so the parser is the shared surface. Hosts run it automatically (hooks, status line), so those paths stay cheap and quiet.

## Shape

- Entry points: `pyproject.toml:tokenscope.cli:main`, `tokenscope/__main__.py` (calls `tokenscope/cli.py:main`), and `__init__.py:_cli_run` for Hermes, which maps an empty or `help` argument list to `--help` and turns `SystemExit` into a return code.
- `tokenscope/cli.py:build_parser` declares every command; `tokenscope/cli.py:main` dispatches. `statusline` returns before the parser is built.
- `tokenscope/cli.py:_parse` makes a bad `hook` line exit 0 silently.
- `--db` reads one ledger for `tokenscope/cli.py:DB_COMMANDS`; `tokenscope/cli.py:DB_SCOPED` reports map it to a home; others (except `hook` and `context inspect`) exit 2, via `tokenscope/cli.py:_scope_to_db`.
- A command that shows usage runs inside `tokenscope/refresh.py:around`, which updates the ledgers first ([hooks-and-init](../ingest/hooks-and-init.md)); `tokenscope/cli.py:_dispatch` runs the command.
- The report names in `tokenscope/cli.py:V2` go through `tokenscope/cli.py:_v2`.
- `tokenscope/cli.py:_alert` writes `alert-settings.json` and rejects `soon >= now`.
- Without `--db`, `doctor` checks every ledger of the home (`tokenscope/cli.py:_doctor_home`); its top-level JSON describes one of them and `ledgers` all.
- `doctor` reports bounded read-only possible overlaps from `tokenscope/source_overlap.py`, within the ledger and across its home's ledgers; [pairs](../../../source-overlap.md). No deduplication. A new writer or event-ID prefix needs a row there.
- `doctor` alone of the `--db` commands finds a home without Hermes or `HERMES_HOME` (`tokenscope/cli.py:_doctor_db`, `--home`); the others use `tokenscope/cli.py:_default_db` and stop.
- `tokenscope/cli.py:_version` reads the installed distribution (`tokenscope/cli.py:DISTRIBUTIONS`), else the `version:` line of `plugin.yaml`.

## Connected to

- **owns:** `doctor`, `status`, `alert`, `handoff`, `task` wiring; `source_overlap.py` owns the read-only possible-overlap diagnostic for `doctor` and `health`.
- **owned-by:** none.
- **joins:** [context-alert](context-alert.md), [mcp](mcp.md), [standalone-dashboard](standalone-dashboard.md), [statusline](statusline.md), [hooks-and-init](../ingest/hooks-and-init.md).
- **looks-like-but-is-not:** the root `__init__.py:register` is the Hermes plugin entry, not `tokenscope/__init__.py`.

## If you change this

- **Hits:** command names and flags are called from outside: hook lines in `plugins/claude-code/hooks/hooks.json:tokenscope` and `plugins/codex/hooks/hooks.json:tokenscope`, the [shared skills](agent-plugins.md), users' `statusLine` and MCP settings, `scripts/check_dist.py:main`, and `tokenscope/mcpserver.py:handle` (imports `_version`). Some top-level help text is pinned by `tests/test_cli_help.py`. A new command that takes `--db` belongs in one of the two sets.
- **Does not hit:** the list in `__init__.py:register` is only help prose; a new command needs no change there to work. `--help` for `statusline` comes from its own parser in `tokenscope/statusline.py:main`, though flags are shared through `tokenscope/statusline.py:add_arguments`.

## Surfaces

| Surface | Role |
|---|---|
| Terminal, `hermes tokenscope` | reads; writes through ingest, record, alert, handoff and others |
| Claude Code, Codex | call it from hooks and skills |
