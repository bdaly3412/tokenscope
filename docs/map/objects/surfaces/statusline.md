---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: statusline
description: One-line status for Claude Code's statusLine setting.
files: [tokenscope/statusline.py]
tests: [tests/test_statusline.py]
---

# statusline

`tokenscope statusline` reads Claude Code's status JSON on stdin and prints one line.

## Why this shape

It runs on every prompt, so it must be fast, never fail and never show money. A slow or broken ledger gives the last value, marked `~`.

## Shape

- Input is bounded by `tokenscope/statusline.py:MAX_STDIN`; shown fields are context %, cache %, model and 24 h tokens: `tokenscope/statusline.py:render`.
- 24 h sum over all ledgers, in SQL: `tokenscope/statusline.py:SUM_24H`, `tokenscope/statusline.py:_sum_24h`; `+?` means unknown usage.
- Cache in `<home>/tokenscope/`: `tokenscope/statusline.py:CACHE`, `tokenscope/statusline.py:TTL`, `tokenscope/statusline.py:BUDGET`, `tokenscope/statusline.py:STALE`, all in `tokenscope/statusline.py:tokens_24h`.
- `tokenscope/statusline.py:run` returns 0 on every path; a bad flag prints `tokenscope` (`tokenscope/statusline.py:main`).
- `tokenscope/statusline.py:CONFIG` is what `--print-config` prints; nothing edits settings.

## Connected to

- **owns:** `statusline-cache.json`.
- **owned-by:** [cli](cli.md).
- **joins:** [loaders](../ledger/loaders.md) (`profile_dirs`), [ledger](../ledger/ledger.md) (`reader`).
- **looks-like-but-is-not:** the [context alert](context-alert.md); the `ctx` figure here is Claude Code's own.

## If you change this

- **Hits:** users' `settings.json` entries (the command string); `tokenscope/cli.py:main` has a fast path that calls `statusline.main`; renaming `requests` columns breaks `SUM_24H`; `docs/statusline.md`.
- **Does not hit:** agent plugins do not install it (their `hooks.json` run only `tokenscope hook`). Changing `tokenscope/summary.py:build` does not change the 24 h number.

## Surfaces

| Surface | Role |
|---|---|
| Claude Code status bar | reads |
| Ledgers | read only |
