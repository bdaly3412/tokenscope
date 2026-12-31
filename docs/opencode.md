# OpenCode

`tokenscope ingest opencode` reads OpenCode's local session database (OpenCode v2) read-only and records one usage row per assistant message and per completed compaction as agent `opencode`, so every report shows it as `agent:opencode` alongside Claude Code and Codex.

```bash
tokenscope ingest opencode                  # everything in the database
tokenscope ingest opencode --dry-run --json # map and validate only; counts
tokenscope ingest opencode --since 7        # only calls from the last 7 days
```

## What is read

`opencode.db` and any per-release-channel `opencode-<channel>.db` files directly under the OpenCode data directory (`--opencode-dir`, else `$OPENCODE_DATA_DIR`, else `$XDG_DATA_HOME/opencode`, else `~/.local/share/opencode`). `--opencode-dir` may also point at the database file itself. Each database is opened with SQLite's read-only mode: the database file is never modified (SQLite may still create its `-shm` sidecar if OpenCode keeps the database in WAL mode). For usage, the `session_message` table's `assistant` and `compaction` rows are read (and `session_v2` token totals only to tell whether a session has usage but no assistant message), and the SQL itself extracts only the mapped fields (timestamps, token counts, identifiers, error type and status) with `json_extract`, so prompt, reply, tool and error text never leaves the database file. OpenCode v1.x stored sessions as JSON files and has no such database; an install without a `session_message` table is counted as `no_session_message_table` and contributes nothing. A compaction is its own model call and is recorded as `auxiliary`; one that is not `completed` waits for a later run, and one without token counts is only a boundary. A message with neither token counts nor an error is counted as `no_usage`; a message without a completion time (still streaming or cut off) is counted as `in_progress` and left for a later run. A session with output tokens of its own and no assistant message is counted as `session_usage_without_messages`: a format this reader does not know, or messages that are gone.

## What reports read at report time

`optimise`, `tools`, `waste` and `profile` also read the sessions this home's `opencode` ledger holds, from `$OPENCODE_DATA_DIR` (else the XDG directory; a `--opencode-dir` used at ingest is not remembered). Tool parts and the session directory are loaded into memory for one report and never stored.

| OpenCode data | Used for |
| --- | --- |
| `session_part` rows of type `tool`, and `type: "tool"` items in an assistant message's `content` | tool name, call id, size of `state.output` or of the text in `state.content` (the error message for a failed tool), in characters; tokens are estimated as chars/4 |
| `session_part` rows of type `text`, and text in `content` | whether a large result was referred to later |
| `instruction_state`, `instruction_blob` and `system` messages | [`composition`](composition.md): sizes of the recorded instructions, and the names of skills, MCP servers and tools behind `execute` |
| `state.input` of `read` (`path` or `filePath`) and `shell` or `bash` (`command`) | R02 repeated reads; the command family from the fixed allow-list |
| `session_message` order, rows of type `compaction` | model calls after a result, compaction boundary |
| `session_v2` or `session`: `directory`, `parent_id` | [project](projects.md) (`inferred`) and the child session's parent |

A missing table or column leaves that capability unavailable; an output whose size cannot be told makes tool attribution `partial`, never 0.

**Checked on a real database** (December 2026, one Linux machine, OpenCode 2.6.6 and 2.6.7, 13 sessions, structure and counts only): tool and text parts are in `session_part` (`content` was an empty list in all 213 assistant messages); tools include `shell` (`state.input.command`) and `read` (`path`); output is text in `state.content`, errors are in `state.error.message`; `session_v2` has `directory` and `parent_id` (2 child sessions); one automatic compaction with its own token counts.

**Not checked**, because the database holds none: image or file parts in tool output, a failed or manual compaction, an errored assistant message, per-channel databases, and the `session` table.

**Session totals can be larger than the recorded rows.** OpenCode adds every request to the totals in `session_v2`, also requests it stores no message for. `ingest` compares the two and keeps the difference per session ([what follows from it](measurement.md#calls-that-were-never-recorded)); `tokenscope health` shows it. On the database above the totals held more in 10 of 13 sessions: 2% of the cache-read and 4% of the output tokens that they count. In 8 of the 10 the difference has the shape of one small request without a stored message: a short prompt with the first user message, 7 to 21 output tokens and no reasoning. That fits the request that names a session, and the two child sessions, which start from a prompt of the agent, matched exactly. The other two sessions hold 99% of the missing output. In one of them the cache read equals the cached prefix of a stored step, as if that step was requested again and its first answer was not stored. The other is **unexplained**. OpenCode does not record what these requests were, so none of these causes is confirmed.

## What is never stored

Prompts, replies, tool calls and their output, error messages, titles, directories and paths. Rows hold identifiers (model, provider, session id), timestamps, token counts and the setup below.

## Running it again

An [automatic update](commands.md#automatic-update) reads only sessions with a message or a total that changed since a day before the last read (`time_created`, `time_updated`), and nothing when the database file has not changed; `tokenscope ingest opencode` reads them all. A database without those columns is always read whole.

Calls are kept for [90 days, counted from the call](sdk.md#calls-read-from-an-agents-own-files), so running it again changes no total.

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
| `agent`, `model.variant` | setup: `mode`, `effort` |
| `session_v2.version` | setup: `agent_version`, the version that started the session |
| row `type` | `compaction` is `kind` `auxiliary`, without finish reason or first-token time |
| `time.created` (milliseconds) | `started_at` |
| `time.completed`, else `time.streamed` | `ended_at` |
| `time.firstToken` | `first_chunk_at` |
| `finish` | `finish_reason` |
| `error.type`, `error.status` | outcome `failure` with `error_type` and `status_code` |

`event_id` is `oc-` + a hash of the session and message id, so re-ingesting counts a message once, even when the same message appears in both `opencode.db` and a channel database. Values that break the ledger rules are skipped as `rejected_invalid`.

## Keeping the ledger fresh

Once ingested, reports first read what is new ([automatic update](commands.md#automatic-update)). In scripts, run `tokenscope ingest opencode`. `tokenscope hook` covers Claude Code and Codex only. OpenCode can run plugins on events such as `session.idle` ([plugin docs](https://opencode.ai/docs/plugins)), but TokenScope ships no OpenCode plugin and none has been tested.
