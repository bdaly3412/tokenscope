# Codex

`tokenscope ingest codex` reads OpenAI Codex session files (CLI, `codex exec` and the desktop app) read-only and records one usage row per model response as agent `codex`, so every report shows it as `agent:codex`.

```bash
tokenscope ingest codex                  # ~/.codex (or $CODEX_HOME), everything on disk, incremental
tokenscope ingest codex --dry-run --json # map and validate only; counts and plan windows
tokenscope ingest codex --since 7        # only calls from the last 7 days
tokenscope ingest codex --full           # ignore the checkpoint and re-read every file
```

## What is read

`sessions/**/*.jsonl` and `archived_sessions/*.jsonl` under the Codex home (`--codex-dir`, else `$CODEX_HOME`, else `~/.codex`). Compressed `*.jsonl.zst` files in either folder (Codex compresses older sessions where they are) are read only on Python 3.14+ (stdlib `compression.zstd`); on older Pythons they are counted as `zst_unsupported` and no dependency is added. Symlinks, junctions and anything resolving outside the directory are not followed (`skipped.link`). Only `session_meta`, `turn_context`, `token_usage_record`, `token_count` and `task_complete` lines are parsed; every other line is dropped on a substring test before JSON parsing.

## What reports read at report time

`optimise`, `tools`, `waste` and `profile` also read the rollout files of the sessions this home's `codex` ledger holds, from `$CODEX_HOME` (else `~/.codex`; a `--codex-dir` used at ingest is not remembered). Files are matched by the thread id at the end of their name. Nothing read here is stored.

| Rollout item | Used for |
| --- | --- |
| `response_item` `function_call`, `custom_tool_call`, `local_shell_call` | tool name (`call_id` joins it to its output); for shell tools the command family from the fixed allow-list |
| `response_item` `function_call_output`, `custom_tool_call_output`, `local_shell_call_output` | size in characters (tokens are estimated as chars/4); an output with no call line takes its own `name` |
| `token_usage_record`, `token_count` | how many model calls followed a result |
| `compacted`, `event_msg` `context_compacted` | compaction boundary |
| `session_meta.base_instructions`, `response_item` `additional_tools` and the `developer` and `user` messages with instructions or listings | [`composition`](composition.md): their sizes, and the names of tools and skills |
| `compacted.replacement_history` | [`composition`](composition.md): what the context held after a compaction |
| `session_meta.cwd` | [project](projects.md), `inferred` |
| `session_meta.source.subagent.thread_spawn.parent_thread_id`, else `parent_thread_id` of a subagent thread | the child session's parent. A fork (`forked_from_id`) is not a child |

An output whose size cannot be told is left out and makes tool attribution `partial`, never 0. Codex has no whole-file read tool, so R02 (repeated reads) does not apply.

**Checked on real sessions** (December 2026, one Linux machine, 49 uncompressed rollouts, structure and counts only):

| What | Seen on Codex CLI/Desktop |
| --- | --- |
| `custom_tool_call` (`exec`) and its output (a string, or `input_text`/`input_image` parts) | 0.163.0, 0.167.0-alpha.4.1, 0.178.0-alpha.5, 0.179.0-alpha.5.1, 0.179.0, 0.180.0 |
| `function_call` and `function_call_output`, a few outputs without a call line | 0.167.0-alpha.4.1, 0.178.0-alpha.5, 0.179.0-alpha.5.1, 0.179.0 |
| `session_meta.cwd` | all of the above |
| `source.subagent.thread_spawn.parent_thread_id` (6 threads, each parent present) | 0.178.0-alpha.5, 0.179.0 |
| usage records add up to the session's final `total_token_usage` | all 49 files |

**Not checked**, because none of those sessions holds one: `compacted` and `context_compacted`, `local_shell_call`, and any call named `shell`, `exec_command` or `shell_command`. Commands there ran inside the `exec` tool's script, which is not parsed, so real Codex results had **no command family**. Compressed rollouts were only used to check usage (below), so how their tool results and compactions read is not checked.

**Usage in compressed rollouts** (December 2026, same machine, 608 files from CLI 0.89 to 0.178, Python 3.14, counts only): all were readable. 590 keep a running total of their own. The ledger equals it in 541 and is lower in 13 forks, whose own total starts with the parent's use. It is higher in 36: in 23 Codex's total leaves out some usage records (22 of these sessions were compacted), in 11 it restarts part-way and the parts add up to the ledger, and 2 were left unexplained.

**Every total is explained when a file is read in order.** The same folder later held 675 files, 657 of them with a running total. Comparing each step of the total with the records since the step before leaves nothing over in any of them. Two cases that a comparison of the sums alone does not explain turned up: a last usage record written after the last total, and one file in which the total both restarts and leaves out a compaction. They are probably the two files above, which were not named at the time.

`ingest` makes this comparison for every file it reads ([what follows from it](measurement.md#calls-that-were-never-recorded)). The rules: a total that falls has started again from 0; a request that compacts the session may be recorded and not be in the total; a fork's first total holds its parent's use; an unchanged total says nothing. If the total moved by more than the records account for, the rest is a known gap. A file with a finished turn and no usage at all is a gap of unknown size (1 of the 675).

## What is never stored

Prompts, replies, tool calls and their output, reasoning, instructions, `cwd`, git data, file names and paths, account and user ids. Rows hold identifiers (model, provider, session and turn ids), timestamps, token counts and the setup below. The checkpoint holds a SHA-256 of each file path plus size and mtime, never the path. What a session's total holds beyond its recorded calls is kept as token counts, two times and a hash of the session id.

## Field mapping

| Codex field | TokenScope field |
| --- | --- |
| `token_usage_record.usage.input_tokens` | `input_tokens` (total prompt, cache reads and writes included) |
| `usage.cached_input_tokens` | `cached_input_tokens` (subset of input) |
| `usage.cache_write_input_tokens` | `cache_write_tokens` (absent stays unknown, never 0) |
| `usage.output_tokens` | `output_tokens` |
| `usage.reasoning_output_tokens` | `reasoning_tokens` (subset of output) |
| `payload.model`, else the latest `turn_context.model` | `model` |
| `thread_id` (else `session_id`), `turn_id` | `session_id`, `turn_id` |
| `session_meta.model_provider` (else `openai`) | `provider` |
| line timestamp | `started_at` |
| `session_meta.cli_version` | setup: `agent_version` |
| `turn_context.effort`, `approval_policy`, `sandbox_policy.type`, `collaboration_mode.mode` | setup: `effort`, `permission_mode`, `sandbox`, `mode` |
| `task_started.model_context_window` | setup: `context_window` |

[History](history.md#is-my-configuration-more-efficient) uses the setup. A word that is not one of Codex's own is stored as a keyed hash. `AGENTS.md` is not tracked: Codex records your own and the project's as one text.

`event_id` is `cx-` + a hash of thread id and response id, so re-ingesting counts a response once. Files from older builds have no `token_usage_record`; `token_count` events (`info.last_token_usage`) are used there, and where the record just before one has no usable usage; repeated emissions with an unchanged cumulative total are dropped, and the id is a hash of the session and the cumulative total. A response is never counted from both sources: a `token_count` line is taken to describe the record just before it (true of all 1,146 such lines in the 41 real files checked). Values that break the ledger rules (for example cached above input) are skipped as `rejected_invalid`.

Copies and forks are matched across files:

- A fork's file starts with its own header and then holds its parent's lines. Records keep the parent's ids. The leading `token_count` lines that also appear, in order, in the parent's file are the parent's calls and are not counted again (`skipped.fork_replay`). The parent is found by its thread id in the file name, from `forked_from_id`, `parent_thread_id` or the copied `session_meta`.
- A `token_count` that another copy of the session holds beside a `token_usage_record` is that record's call.

If the parent's file is gone, or is a `.zst` this Python cannot read, the copied lines are counted under the fork. Rows stored by an earlier version are not removed. This handling is tested on synthetic files. Six real subagent threads (0.178.0-alpha.5 and 0.179.0) are forks that copy the parent's header and none of its usage lines; an ingest that included the compressed sessions skipped 97 copied lines (`fork_replay`); those were not checked one by one.

Subagent threads (`session_meta.source` is an object) are recorded as `main` under their own thread id and counted as `subagent_threads`. Turns that ended in an error carry no usage; they are counted as `failed_turns` (and `usage_limit_turns` for `usage_limit_exceeded`) and never recorded as zero rows.

## Incremental runs

A response already stored is completed, never rewritten: a counter the row did not know is filled and `output_tokens` can only grow; a known value is never lowered or erased, and where two copies disagree the stored one stays (`upgraded` counts changed rows). A file read before is read again only when it changed, or with `--full`.

A file whose size and mtime match the checkpoint (`<home>/tokenscope/agents/codex/tokenscope/codex-checkpoint.json`) is skipped. A grown file is re-read; idempotent ids make that safe. The checkpoint is written after a successful record only, and not on `--dry-run` or `--since`. It is not used, and every file is read, when the ledger was deleted, comes from an earlier version, or was filled under another retention time or byte limit. Files read before their totals were compared are read once more. Calls are kept for [90 days, counted from the call](sdk.md#calls-read-from-an-agents-own-files).

## Plan windows

The output also shows the newest `rate_limits` snapshot Codex wrote (5h and weekly windows, percent used, reset time, plan type). These are percentages **reported by Codex**, not TokenScope measurements; they are read by `tokenscope ingest codex` and never stored. A window whose reset time has passed is marked stale.

## Not visible

- Per-tool token cost: Codex records usage per response, not per tool call. Tool figures are estimated from output sizes.
- Failed calls: a failed turn carries no usage and is not recorded as a call.
- Dollar cost, plan quota and remaining capacity.
- Cache writes. Codex sends 0 with every answer, or nothing. Token totals show the 0; cache rebuild counts and limits on them are unknown, and [`cachebust`](cache-bust.md) judges a break by what was read.

## Compatibility

The session format is internal to Codex and version-sensitive. Observed: Codex CLI 0.163.0 through 0.180.0. Unknown shapes are skipped and counted, not guessed: usage fields under other names count as `no_usage`, and a file with a finished turn and no recognised usage line counts as `turns_without_usage_file`. Not confirmed: whether `reasoning_output_tokens` is included in `output_tokens` for every model (it is a subset in all data inspected, and rows violating this are rejected).
