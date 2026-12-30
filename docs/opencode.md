# OpenCode

`tokenscope ingest opencode` reads OpenCode's local session database (OpenCode v2) read-only and records one usage row per assistant message as agent `opencode`, so every report shows it as `agent:opencode` alongside Claude Code and Codex.

```bash
tokenscope ingest opencode                  # everything in the database
tokenscope ingest opencode --dry-run --json # map and validate only; counts
tokenscope ingest opencode --since 7        # only calls from the last 7 days
```

## What is read

`opencode.db` and any per-release-channel `opencode-<channel>.db` files directly under the OpenCode data directory (`--opencode-dir`, else `$OPENCODE_DATA_DIR`, else `$XDG_DATA_HOME/opencode`, else `~/.local/share/opencode`). `--opencode-dir` may also point at the database file itself. Each database is opened with SQLite's read-only mode: the database file is never modified (SQLite may still create its `-shm` sidecar if OpenCode keeps the database in WAL mode). Only the `session_message` table's `assistant` rows are read, and the SQL itself extracts only the mapped fields (timestamps, token counts, identifiers, error type and status) with `json_extract`, so prompt, reply, tool and error text never leaves the database file. OpenCode v1.x stored sessions as JSON files and has no such database; an install without a `session_message` table is counted as `no_session_message_table` and contributes nothing. A message with neither token counts nor an error is counted as `no_usage`; a message without a completion time (still streaming or cut off) is counted as `in_progress` and left for a later run.

## What reports read at report time

`optimise`, and `tools`, `waste` and `profile` with `--source all`, also read the sessions this home's `opencode` ledger holds, from `$OPENCODE_DATA_DIR` (else the XDG directory; a `--opencode-dir` used at ingest is not remembered). Tool parts and the session directory are loaded into memory for one report and never stored.

| OpenCode data | Used for |
| --- | --- |
| `type: "tool"` items in an assistant message's `content`, and `session_part` rows of type `tool` | tool name, call id, size of `state.output` or of the text in `state.content` (the error message for a failed tool), in characters; tokens are estimated as chars/4 |
| `state.input` of `read` (`filePath` or `path`) and `bash` (`command`) | R02 repeated reads; the command family from the fixed allow-list |
| `session_message` order, rows of type `compaction` | model calls after a result, compaction boundary |
| `session_v2` or `session`: `directory`, `parent_id` | project (base name, `inferred`) and the child session's parent |

None of this is **checked against a real OpenCode database**: the table names follow the schema the tests already use, and the tool parts, `parent_id` and compaction rows are read defensively. A missing table or column leaves that capability unavailable; an output whose size cannot be told makes tool attribution `partial`, never 0.

## What is never stored

Prompts, replies, tool calls and their output, error messages, titles, directories and paths. Rows hold identifiers (model, provider, session id), timestamps and token counts.

## Running it again

A message already stored is completed, never rewritten: a count the row did not know is filled and `output_tokens` can only grow; a known value is never lowered or erased, and where two copies disagree the stored one stays (`upgraded` counts changed rows).

## Field mapping

| OpenCode field (`session_message.data`) | TokenScope field |
| --- | --- |
| `tokens.input` + `tokens.cache.read` + `tokens.cache.write` | `input_tokens` (total prompt; OpenCode's `input` is the non-cached part, so the parts are added; any missing part keeps the total unknown) |
| `tokens.cache.read` | `cached_input_tokens` |
| `tokens.cache.write` | `cache_write_tokens` (absent stays unknown, never 0) |
| `tokens.output` + `tokens.reasoning` | `output_tokens` (OpenCode's `output` is the visible part only, so reasoning is added; either part missing keeps the total unknown) |
| `tokens.reasoning` | `reasoning_tokens` (subset of output) |
| `model.providerID`, `model.id` | `provider`, `model` |
| `session_id` | `session_id` |
| `time.created` (milliseconds) | `started_at` |
| `time.completed`, else `time.streamed` | `ended_at` |
| `time.firstToken` | `first_chunk_at` |
| `finish` | `finish_reason` |
| `error.type`, `error.status` | outcome `failure` with `error_type` and `status_code` |

`event_id` is `oc-` + a hash of the session and message id, so re-ingesting counts a message once, even when the same message appears in both `opencode.db` and a channel database. Values that break the ledger rules are skipped as `rejected_invalid`.
