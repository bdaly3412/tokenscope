---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: observer
description: Hermes plugin entry and the background writer thread
files: [__init__.py, tokenscope/observer.py]
tests: [tests/test_core_observer.py, tests/test_retention.py, tests/test_pilot_storage.py, tests/test_latency.py, tests/test_cachebust.py, tests/test_upgrade.py, tests/test_release_ready.py, tests/test_core_hermes_integration.py]
---

# observer

The Hermes plugin (`__init__.py`) registers hooks; `Observer` turns their payloads into ledger rows on its own thread.

## Why this shape

A hook runs on the agent's thread, so it must never wait for SQLite or raise. It projects, enqueues and returns; anything that cannot be written is dropped and counted.

## Shape

- Entry: `__init__.py:register` writes to `<hermes home>/tokenscope/ledger.sqlite3`, one hook per `tokenscope/core.py:HOOKS`, and closes the worker on unload and at exit.
- Optional parts are each guarded so they cannot stop the observer: fingerprints (`__init__.py:_register_cachebust`), the `pre_llm_call` alert, the CLI command (`__init__.py:_cli_run`).
- `tokenscope/observer.py:Observer.callback` keeps only the output of `tokenscope/core.py:project`, never payload objects; a full queue counts `dropped`.
- Only the writer thread (`tokenscope/observer.py:Observer._run`) opens SQLite. The lock in `tokenscope/observer.py:Observer.__init__` guards counters, error texts and the enqueue/stop handoff, and is shared with hook threads.
- `tokenscope/observer.py:Observer._write` puts row, pending health counters and last error texts in one transaction. Duplicates are only counted.
- `tokenscope/observer.py:Observer._persist` retries a busy ledger, and a full one once if the write-ahead log can be emptied; `LedgerTooNew` stops recording for the process.
- Fingerprints use at most half the queue, get one attempt and `fingerprint_*` counters (`tokenscope/observer.py:Observer.fingerprint_callback`). `observer.py` imports nothing from `cachebust`.
- Housekeeping every second while busy, else every minute (`tokenscope/observer.py:MAINTAIN_IDLE_S`). At most hourly, and before rows expire, it updates the [history](../reports/history.md): `tokenscope/observer.py:Observer._roll_history`.
- `tokenscope/observer.py:Observer.close` is bounded; queued rows can be lost on timeout or process death.
- A bad queue, size, retention or retry setting disables recording with a warning (`tokenscope/observer.py:Observer.__init__`).
- `TOKENSCOPE_CONTEXT_FIXTURE_PORT` adds two test-fixture hooks in `__init__.py:register`.

## Connected to

- **owns:** the queue, writer thread, health counters
- **owned-by:** the Hermes plugin loader (`plugin.yaml:provides_hooks`)
- **joins:** [ledger](ledger.md), [observe-a-call](../../processes/observe-a-call.md)
- **looks-like-but-is-not:** [hooks-and-init](../ingest/hooks-and-init.md) is the Claude Code/Codex hook; it spawns an ingest and never uses `Observer`.

## If you change this

- **Hits:** a new hook needs `tokenscope/core.py:HOOKS` or its own registration, plus `plugin.yaml:provides_hooks`. Counter names are stored in `observer_health` and read by `tokenscope status`/`doctor` (`tokenscope/cli.py`). The repository root is the installed plugin, so relative imports in `__init__.py` must keep working.
- **Does not hit:** `tokenscope/core.py:record` is a synchronous writer (imports and tests) that bypasses the queue and counters. New SDK and ingest rows go through `tokenscope/sdk.py:record_many`.

## Surfaces

| Surface | Role |
|---|---|
| Hermes hooks | feed it |
| `ledger.sqlite3` | writes |
| `cachebust-status.json` | written at registration |
