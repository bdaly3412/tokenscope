---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: export-share
description: Offline CSV/JSONL/OTLP export of ledger rows and a paste-safe summary.
files: [tokenscope/export.py, tokenscope/share.py]
tests: [tests/test_export.py, tests/test_share.py, tests/test_otel.py, tests/test_version_flag.py]
---

# export-share

`export` gives you your rows; `share` gives a summary that is safe to post in a public issue.

## Why this shape

`share` is built from an allowlist, never by redacting a fuller document, so no field that could hold a path or name is ever copied.

## Shape

- `export.py`: rows as CSV, JSONL or OTLP/JSON spans, no network: `tokenscope/export.py:load_rows`, `tokenscope/export.py:record`, `tokenscope/export.py:otlp`, `tokenscope/export.py:render`.
- Ids are short hashes unless `--include-session-ids`: `tokenscope/export.py:record`. Default rows are successful calls; `--all-outcomes` adds the rest.
- NULL stays null/empty; `weighted` is null unless input and output are known, and uses default weights with no multipliers: `tokenscope/export.py:record`.
- CSV strings a spreadsheet would run as formulas get a leading apostrophe: `tokenscope/export.py:_cell`.
- `tokenscope/export.py:write_atomic` is the shared safe writer: no overwrite without `--force`.
- `share.py`: versions, platform, per-agent row counts, coverage and per-finding rule/status/level/share: `tokenscope/share.py:build`, `tokenscope/share.py:SCHEMA`. It runs `optimise` over all sources; a failure is reported as an exception class name, an unreadable ledger as null.
- Neither has a file in `schemas/`.

## Connected to

- **owns:** export columns (`tokenscope/export.py:COLUMNS`), share schema.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [recommendations](recommendations.md), [loaders](../ledger/loaders.md), [sdk-and-otel](../ingest/sdk-and-otel.md).
- **looks-like-but-is-not:** `tokenscope/cli.py:_record` (`record` command) ingests events; `tokenscope/export.py:record` formats one row. `otel.py` receives OTLP; `export.otlp` emits it.

## If you change this

- **Hits:** `write_atomic`: also `report`, budgets, eval, compress-experiment, outcomes. Columns or OTLP attributes: users' downstream tools.
- **Does not hit:** `tokenscope report` HTML content (only its file write). OTLP ingest (`tokenscope/otel.py:run_ingest`). `share.py` is imported only by the CLI.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `export`, `share` |
