---
type: object
universe: live
status: verified
verified: 2026-12-30 db50333
title: tasks
description: One task across agents and ledgers - definitions, bindings, conflicts and whole cost.
files: [tokenscope/tasks.py]
tests: [tests/test_tasks.py, tests/test_deleted_callers.py]
---

# tasks

`task define|bind|unbind|show`: which recorded calls belong to a task, and what all of it cost.

## Why this shape

A ledger covers one profile or agent, a task several, so the store sits at the home beside the outcome store and needs no ledger schema change. Ties are worked out at read time, so a binding covers past and future calls.

## Shape

- `<home>/tokenscope/tasks.jsonl` is append-only; `tokenscope/tasks.py:Store` replays it. A torn line is counted and takes away the upper end; an unknown record is an error.
- Writes: `tokenscope/tasks.py:define`, `tokenscope/tasks.py:bind`, `tokenscope/tasks.py:unbind`, under the outcome store's kind of lock. A binding's id is a hash of its content.
- `tokenscope/tasks.py:claims` ties calls to tasks, explicit or inferred; the nearest statement counts. Bindings in the ledgers come from `tokenscope/tasks.py:ledger_bindings`.
- `tokenscope/tasks.py:report` rolls up subtasks. Calls that an unrelated task claims too are in no total.
- `tokenscope/tasks.py:_missing` lists why calls may be missing; coverage comes from `tokenscope/outcomes.py:join`. Deleted calls that a binding named are noted under the task (`tokenscope/core.py:TASK`).
- JSON: `schemas/task.json:tokenscope.task.v1`.

## Connected to

- **owns:** tasks.jsonl, the outcome labels `task_id` and `attempt` as read here.
- **owned-by:** none.
- **joins:** [gates-outcomes](gates-outcomes.md), [ledger](../ledger/ledger.md), [loaders](../ledger/loaders.md), [measurement](measurement.md), [sdk-and-otel](../ingest/sdk-and-otel.md).
- **looks-like-but-is-not:** `task inspect` and `task export` read one ledger (`tokenscope/core.py:inspect_task`). The `task` label of `eval` outcomes names a suite task.

## If you change this

- **Hits:** `tokenscope/sdk.py:define_task`, `tokenscope/sdk.py:bind_task`, `docs/v2-attribution.md`. Users' stores: keep old lines readable.
- **Does not hit:** `outcomes`, `check` and `optimise` do not read task bindings.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `task define`, `bind`, `unbind`, `show` |
| SDK callers | write |
