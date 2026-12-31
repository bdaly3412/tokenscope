---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: hooks-and-init
description: Non-blocking agent hook ingest, the automatic update before a report, and first-run `init`
files: [tokenscope/hookrun.py, tokenscope/refresh.py, tokenscope/init.py]
tests: [tests/test_hookrun.py, tests/test_refresh.py, tests/test_stale_verdicts.py, tests/test_check_waits.py, tests/test_init.py, tests/test_plugins.py, tests/test_share.py]
---

# hooks-and-init

`hookrun.py` is `tokenscope hook <agent>` (start one background ingest); `refresh.py` reads new files before a report, the dashboard or an MCP tool shows usage ([rules](../../../commands.md#automatic-update)); `init.py` is `tokenscope init` (detect, ingest, show one finding).

## Why this shape

A hook must never slow or fail its host: it exits 0, waits for nothing, and starts no overlapping ingests.

## Shape

- `tokenscope/hookrun.py:run` reads at most 64 KiB of stdin, prints `{}` for Codex, always returns 0; `tokenscope/cli.py:_parse` also silences bad arguments.
- State in `<hermes home>/tokenscope/hooks/` (`tokenscope/hookrun.py:_state_dir`): `<agent>.lock` (child pid), `.lock.guard` (OS file lock), `.stamp`, `.ok`, `hook.log`.
- `tokenscope/hookrun.py:_acquire` checks and takes the lock under the guard; `tokenscope/hookrun.py:_hand_over` gives it to the child; `tokenscope/hookrun.py:_release` removes it, also under the guard, only if owned or dead, and retries: Windows refuses to delete an open file.
- One start per 60 s, or per hour until a first success (`tokenscope/hookrun.py:trigger`). `--since` covers days since `.ok`, at least 2 (`tokenscope/hookrun.py:_since_days`). The child drops it until the ledger notes a full read (`tokenscope/sdk.py:file_state`).
- The child loads this package by path, not `sys.path`, because the cwd may be hostile (`tokenscope/hookrun.py:_BOOTSTRAP`).
- The child keeps the short busy wait (`tokenscope/hookrun.py:run_ingest`); agent data dirs come from environment defaults.
- `tokenscope/refresh.py:update` lists the files, and starts a child under the same lock only when some changed. It waits up to `tokenscope/refresh.py:LIMIT`, then leaves the child to finish; `<agent>.auto` holds the result. Never raises. `tokenscope/refresh.py:decides` names commands that wait `WAIT`, not in a hook (`tokenscope/refresh.py:in_a_hook`).
- It reads an agent only if the ledger was filled from the folder in use now (`tokenscope/sdk.py:last_read`), so a demo or copied home stays as it is. A ledger without that note is matched by its sessions (`tokenscope/refresh.py:_sessions`).
- Which commands do it: `tokenscope/refresh.py:applies`, from `tokenscope/refresh.py:REPORTS`.
- A command that judges, exits by the data or keeps a result must ask `tokenscope/refresh.py:behind` first: those agents' newest usage is missing.
- `tokenscope/init.py:collect` runs each agent isolated, then `tokenscope/init.py:first_finding` calls `optimise.build`. `tokenscope/init.py:settle_studies` ends a study in every ledger on `TOKENSCOPE_STUDY=0`; a hook's child never does (`person=False`). It keeps the 50 ms busy wait, unlike `tokenscope ingest`.

## Connected to

- **owns:** the hooks state directory, the `tokenscope.init.v1` JSON (`tokenscope/init.py:SCHEMA`)
- **owned-by:** `plugins/claude-code/hooks/hooks.json:SessionStart`, `plugins/codex/hooks/hooks.json:SessionStart` (also Stop and SessionEnd)
- **joins:** [claude-code](claude-code.md), [codex](codex.md), [opencode](opencode.md)
- **looks-like-but-is-not:** Hermes hooks are in-process, in [observer](../ledger/observer.md).

## If you change this

- **Hits:** the `hook` command line is called by installed plugins that update separately, so keep `tokenscope hook <agent> --event X` working (`tests/test_plugins.py`). A new report command belongs in `REPORTS`, or in the docs table as a deliberate no; if it gives a verdict, in the verdict tables (`tests/test_stale_verdicts.py`). A new hook agent needs `tokenscope/hookrun.py:AGENTS`, the CLI choices and a plugin. `init` depends on each adapter's discovery and `ingest` signature; `tokenscope/share.py` imports `tokenscope/init.py:_count`.
- **Does not hit:** `plugin.yaml:provides_hooks` and `__init__.py:register` are Hermes, not this. Parsing fixes belong in the adapters.

## Surfaces

| Surface | Role |
|---|---|
| Claude Code / Codex plugins | call `hook` |
| user terminal | runs `init`; reports update first |
| agent ledgers | written by the adapters |
