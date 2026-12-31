---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: ledger
description: The SQLite ledger: schema, writes, retention, task attribution
files: [tokenscope/core.py]
tests: [tests/test_core.py, tests/test_ledger_properties.py, tests/test_upgrade.py, tests/test_retention.py, tests/test_review_core.py, tests/test_pilot_storage.py, tests/test_model_id.py]
---

# ledger

The ledger is one SQLite file per profile or agent (`tokenscope/ledger.sqlite3`); `core.py` is its schema and writer.

## Why this shape

Hermes hooks, CLI ingests and older releases share the file, so writes are short, idempotent and bounded on disk, and schema changes are additive.

## Shape

- One row per event; a repeated `event_id` is ignored: `tokenscope/core.py:insert`. Hermes ids and checks: `tokenscope/core.py:project`; unknown: NULL. `input_tokens` is the total prompt (`tokenscope/core.py:_usage`).
- Version is `PRAGMA user_version` (`tokenscope/core.py:LEDGER_SCHEMA_VERSION`), steps in `tokenscope/core.py:UPGRADE_STEPS`. Released ones are frozen. `tokenscope/core.py:_upgrade` re-reads the version under the write lock.
- A writer refuses a newer ledger (`tokenscope/core.py:LedgerTooNew`); `tokenscope/core.py:reader` opens read-only, checks no version and yields None for no file.
- `requests_started` is deliberately not a numbered step, and is skipped if over budget: `tokenscope/core.py:ensure_request_index`.
- Stream timing is a side table (`tokenscope/core.py:REQUEST_TIMING`), so older positional inserts still work.
- `tokenscope/core.py:insert_setup` stores each distinct setup once, in `setups`, and counts its calls. Delete calls through `tokenscope/core.py:prune`.
- Writes use `tokenscope/core.py:writer_transaction` and wait only `tokenscope/core.py:WRITER_TIMEOUT` when busy.
- Call `tokenscope/core.py:admit` inside the transaction, after the writes; it raises `tokenscope/core.py:LedgerFull` and rolls back. Migrations in `tokenscope/core.py:connect_writer` skip it on purpose.
- Retention counts from receipt time, not call time (`tokenscope/core.py:insert`); `tokenscope/core.py:maintain` prunes a batch per call, keeping request rows under `tokenscope/core.py:study_mode`. Calls from agents' files expire by their own time: `tokenscope/sdk.py:record_files`.
- Size limit and retention: variable, else the ledger's, else default (`tokenscope/core.py:ledger_setting`).
- Tasks are computed at read time (`tokenscope/core.py:ATTRIBUTED`); `tokenscope/core.py:bind_task` therefore applies to past rows too.

## Connected to

- **owns:** `requests`, `task_bindings`, `observer_health`, `request_receipts`, `ledger_retention`, `cache_fingerprints`, `request_timing`, `setups`, `ledger_meta`
- **owned-by:** the profile or agent directory holding the file
- **joins:** [observer](observer.md), [sdk-and-otel](../ingest/sdk-and-otel.md), [loaders](loaders.md)
- **looks-like-but-is-not:** `tokenscope/sources.py:load_requests` reads ledgers but is not the schema.

## If you change this

- **Hits:** a schema change needs a new step, a version bump and a frozen-schema test in `tests/test_upgrade.py`. A new `requests` column goes in a side list like `tokenscope/core.py:SPLIT_COLUMNS`, not `REQUEST_COLUMNS`: `tokenscope/core.py:insert` adds it only when the column exists, so a failed migration does not stop recording. Set it in `tokenscope/core.py:project` and `tokenscope/sdk.py:_row` (and `tokenscope/sdk.py:validate`). Readers never migrate and demo ledgers use only `tokenscope/core.py:SCHEMA`, so read it with `row.get` and check narrow column lists (`tokenscope/attrib.py:WASTE_COLUMNS`, `tokenscope/roundtrip.py:COLUMNS`). Update `docs/core.md` and version pins. Renames reach SQL in `tokenscope/core.py:ATTRIBUTED`, `tokenscope/core.py:TOTALS`, `tokenscope/demo.py:INSERT`, `tokenscope/sources.py`, `tokenscope/diagnose.py`, `tokenscope/export.py`, `tokenscope/alert.py`, `tokenscope/statusline.py`, `tokenscope/webdash.py`, `tokenscope/cachebust.py`, `tokenscope/cli.py`, `tokenscope/pilot_check.py`, `tokenscope/claudecode.py:_UPGRADE` and `scripts/tokenscope_pilot.py`.
- **Does not hit:** `tokenscope/demo.py:INSERT` names its own columns, so a new nullable column needs no edit there. Hermes `state.db` is a different database ([loaders](loaders.md)).

## Surfaces

| Surface | Role |
|---|---|
| Hermes observer, SDK/ingest | writes |
| `bind_task` callers, SDK `task_id` | write `task_bindings` |
| reports, dashboards, statusline, alert | read |
