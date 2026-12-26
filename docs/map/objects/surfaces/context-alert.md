---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: context-alert
description: Warns the main Hermes chat that its context is costly, and writes a machine-made handoff file.
files: [tokenscope/alert.py, tokenscope/handoff.py]
tests: [tests/test_context_alert.py, tests/test_alert_handoff_hardening.py, tests/test_handoff_safe_io.py, tests/test_release_ready.py]
---

# context-alert

`alert` is the `pre_llm_call` hook; `handoff` is the no-model safety-net file. Flow: [context-alert process](../../processes/context-alert.md).

## Why this shape

The hook is on the request path: it never raises, waits briefly for its lock and pushes file work to a thread. It stores no raw session id. The handoff never runs git, so repository config cannot execute code.

## Shape

- Defaults and keys: `tokenscope/alert.py:DEFAULTS`; a wrong type or non-positive value falls back (`tokenscope/alert.py:settings`).
- Who is warned: `tokenscope/alert.py:is_hub`. Levels: `tokenscope/alert.py:decide`.
- State: `alert-state.json`, capped at `tokenscope/alert.py:MAX_STATE`, locked by `tokenscope/alert.py:_state_lock` (writes unlocked after `tokenscope/alert.py:LOCK_WAIT`).
- `tokenscope/handoff.py:write_auto` refuses home and filesystem roots and linked output, keeps `tokenscope/handoff.py:KEEP` files.
- `tokenscope/handoff.py:_exclude` adds the folder to `.git/info/exclude` only when `.git` is a real directory, so not in a linked worktree.

## Connected to

- **owns:** `alert-settings.json`, `alert-state.json`, `.hermes-handoff/auto-*.md`.
- **owned-by:** `__init__.py:register` registers the hook.
- **joins:** [cli](cli.md) (`alert`, `handoff`), [ledger](../ledger/ledger.md).
- **looks-like-but-is-not:** `tokenscope/context.py:FixtureContext` is a test fixture hook, not this alert.

## If you change this

- **Hits:** thresholds and settings keys reach the meters and recommendations through `tokenscope/summary.py:limits` (`tokenscope/dashboard_data.py:context_rec`). `alert` imports lock helpers `tokenscope/outcomes.py:_try_lock` and `sid8`. Hermes consumes the returned `context` and provides `resolve_agent_cwd`. `plugin.yaml:pre_llm_call` declares the hook. [context-alert doc](../../../context-alert.md) restates the rules.
- **Does not hit:** `tokenscope/summary.py:CAP` is only the default; the live value is the settings file. The model writes `LATEST.md`, no code here does. `tokenscope/statusline.py:render` shows its own context percentage from Claude Code.

## Surfaces

| Surface | Role |
|---|---|
| Hermes chat | receives the note |
| Ledger | read only |
| Chat folder | writes the handoff file |
