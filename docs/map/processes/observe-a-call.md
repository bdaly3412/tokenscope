---
type: process
universe: live
status: verified
verified: 2026-12-26 514bcda
title: observe-a-call
description: One Hermes model call becomes one ledger row
---

# observe-a-call

A finished Hermes request is reduced to metadata on the agent's thread and written later by a background thread.

## Input → Movement → Output

Hermes calls `post_api_request`, `api_request_error` or `post_auxiliary_call` with a payload. The hook keeps validated ids, counts and timestamps and queues them. The writer thread inserts one row into the profile's ledger, plus a timing row when the hook reported it.

## Why this shape

Writing SQLite inside the hook would let a busy or full ledger stall or break the agent. Queuing the raw payload would keep prompts alive in memory and let Hermes mutate them before the write.

## Steps

1. `__init__.py:register` builds one `Observer` and registers a callback per `tokenscope/core.py:HOOKS`.
2. `tokenscope/observer.py:Observer.callback` calls `tokenscope/core.py:project`; an invalid payload counts `invalid`. The event id hashes hook, session, request id and start time, plus retry data for failed or auxiliary calls.
3. The row is queued without blocking; a full queue counts `dropped`.
4. `tokenscope/observer.py:Observer._run` takes it; `tokenscope/observer.py:Observer._persist` handles retries and failures.
5. `tokenscope/observer.py:Observer._write` opens the ledger lazily (`tokenscope/core.py:connect_writer`), runs `tokenscope/core.py:insert`, saves health counters, then `tokenscope/core.py:admit`.
6. `tokenscope/observer.py:Observer._maintain` later checkpoints and prunes (`tokenscope/core.py:maintain`).
7. With cache diagnosis enabled, `pre_api_request` also queues a keyed-hash row (`__init__.py:_register_cachebust`).

## If you change this

- **Hits:** a new field goes through `tokenscope/core.py:project`, the schema and `tokenscope/sdk.py:_row` (kept equal to it by `tests/test_sdk.py`). Changing the event-id key lets a replay across versions be stored twice.
- **Does not hit:** `tokenscope/sdk.py:validate` and the ingest adapters are not on this path. `tokenscope/core.py:record` is not what the plugin calls.

## See

- Objects: [observer](../objects/ledger/observer.md), [ledger](../objects/ledger/ledger.md)
