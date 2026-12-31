---
type: process
universe: live
status: verified
verified: 2026-12-26 514bcda
title: context-alert
description: From a finished main call to a one-time note on the next user message.
---

# context-alert

The next turn of the main chat is told its context is costly, once per level.

## Input → Movement → Output

The observer has recorded the prompt size of this session's last successful main call. Before the next model call, the hook compares that size and the idle gap with the thresholds and the saved state. It returns a note for Hermes to add, or nothing.

## Why this shape

Without saved levels every turn would repeat the warning; without fail-soft a ledger problem would break the chat. Using the recorded size means no extra counting or model call.

## Steps

1. `__init__.py:register` builds the hook with `tokenscope/alert.py:make_hook` and registers it for `pre_llm_call`; a failure here leaves the observer running.
2. `tokenscope/alert.py:is_hub` drops profile homes, child sessions, `cron` and `batch`. Gateway chats pass.
3. `tokenscope/alert.py:settings` reads the file beside the ledger; `enabled: false` stops here.
4. `tokenscope/alert.py:last_main` reads tokens and completion time, read-only. No row, no note.
5. Under `tokenscope/alert.py:_state_lock`, `tokenscope/alert.py:decide` picks `now`, `soon`, `idle` or nothing. Levels re-arm fully below 80% of `soon`; falling just below `soon` re-arms only `now`.
6. `tokenscope/alert.py:_save` writes the state atomically, keyed by `sid8`, before the note is returned.
7. On `now` with `auto_file`, `tokenscope/alert.py:_background` runs `tokenscope/handoff.py:write_auto`. The note says "Auto facts saved" before the write finishes, and even if it is refused.
8. `tokenscope/alert.py:message` returns the note asking the model to write `.hermes-handoff/LATEST.md`. Its idle text says ">1h" whatever `idle_s` is.

## If you change this

- **Hits:** `tokenscope/summary.py:limits` shares cap, soon and now with the meters, so dashboards, MCP and `context` move with them (other agents keep the same shares of their model's size: `tokenscope/summary.py:context_chats`); [context-alert doc](../../context-alert.md) restates the triggers.
- **Does not hit:** `tokenscope/summary.py:STALE_S` (when a meter calls a chat idle) is unrelated to `idle_s`. `tokenscope/observer.py:Observer` records calls and is not changed by alert rules. With `TOKENSCOPE_HOME` set, `tokenscope/cli.py:_alert` writes under it while the hook still reads Hermes' home.

## See

- Objects: [context-alert](../objects/surfaces/context-alert.md), [cli](../objects/surfaces/cli.md), [observer](../objects/ledger/observer.md)
