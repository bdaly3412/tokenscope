---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: codex
description: Ingest OpenAI Codex session files, with a checkpoint
files: [tokenscope/codex.py]
tests: [tests/test_codex.py, tests/test_agent_profiling.py, tests/test_composition_sources.py, tests/test_history_config.py]
---

# codex

`codex.py` turns Codex session JSONL into usage events (agent `codex`) and prints the plan limits Codex recorded.

## Why this shape

Histories are large and forked or archived copies repeat responses, so unchanged files are skipped and ids come from the response, not the file.

## Shape

- `--codex-dir`, `CODEX_HOME`, `~/.codex` (`tokenscope/codex.py:default_dir`); `sessions/` and `archived_sessions/`, plain and `.zst` (`tokenscope/codex.py:session_files`).
- Lines are prefiltered by substring (`tokenscope/codex.py:KEEP`): a new record type is invisible until listed there.
- `token_usage_record` is preferred; older `token_count` lines count only before a file's first record, identified by cumulative total (`tokenscope/codex.py:_scan`).
- A fork's leading `token_count` lines that match its parent's are not counted, nor is a count that a copy of the session paired with a record (`tokenscope/codex.py:_file_events`). Those other files are found by the thread id in their name, so one file is not read in isolation.
- Codex `input_tokens` is taken as the total, not summed (`tokenscope/codex.py:FIELDS`).
- The setup of a call comes from the header, `turn_context` and `task_started` lines before it: `tokenscope/codex.py:_setup`.
- `.zst` needs Python 3.14, else counted `zst_unsupported` (`tokenscope/codex.py:ingest`).
- Checkpoint `codex-checkpoint.json` sits beside the agent ledger: path hash to size and mtime (`tokenscope/codex.py:_checkpoint_path`, `tokenscope/codex.py:_key`).
- It is saved only when not a dry run and there is no `--since` (`tokenscope/codex.py:ingest`). The hook passes `--since` after its first success (`tokenscope/hookrun.py:_child_command`), so later hook runs never advance it and re-read every file not already in it.
- The checkpoint is used only while the ledger notes a full read under the settings of now (`tokenscope/sdk.py:file_state`), so a deleted or older ledger is filled again.
- The running total is compared step by step with the calls (`tokenscope/codex.py:_step`); the difference is kept by `tokenscope/capture.py:save`. A checkpoint mark without `tokenscope/codex.py:CAPTURE` is read again.
- Report time, nothing stored: `tokenscope/codex.py:load_tool_results` and `tokenscope/codex.py:session_meta`, only for thread ids the ledger holds (`tokenscope/sources.py:agent_sessions`). With a window, rollouts last written over a day before it are not opened, unless a recent one holds a fork's copied lines.
- `tokenscope/codex.py:load_contexts` sizes base instructions, tools and listings for [composition](../reports/composition.md); a later `additional_tools` line adds to the prompt, it does not replace the first.
- A re-read fills stored rows through `tokenscope/claudecode.py:complete`.
- Limits are read at run time, never stored (`tokenscope/codex.py:load_limits`).

## Connected to

- **owns:** the checkpoint file and `codex` agent rows
- **owned-by:** `tokenscope ingest codex` (`tokenscope/codex.py:run`)
- **joins:** [health](../reports/health.md), [sdk-and-otel](sdk-and-otel.md), [hooks-and-init](hooks-and-init.md)
- **looks-like-but-is-not:** `tokenscope/sources.py:load_config` holds user-set limits; Codex's percentages are not those.

## If you change this

- **Hits:** the `event_id` recipe (`tokenscope/codex.py:_record_id`, `tokenscope/codex.py:_count_id`) re-inserts history. A parsing fix does not reach checkpointed files without `--full`. `tokenscope/init.py:collect` uses `default_dir`, `session_files` and positional `ingest`.
- **Does not hit:** file walking and line reading live in `tokenscope/claudecode.py:transcripts` and `tokenscope/claudecode.py:_lines`, not here; editing them changes [claude-code](claude-code.md) too. `plugins/codex/` only runs the hook.

## Surfaces

| Surface | Role |
|---|---|
| session files | reads |
| agent ledger, checkpoint | writes |
| CLI output | plan windows |
