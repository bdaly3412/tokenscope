---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: claude-code
description: Ingest Claude Code transcripts and derive their tool results
files: [tokenscope/claudecode.py, tokenscope/fanout.py]
tests: [tests/test_claudecode.py, tests/test_review_split.py, tests/test_integrity.py, tests/test_composition.py, tests/test_composition_sources.py, tests/test_history_config.py, tests/test_fanout.py]
---

# claude-code

`claudecode.py` turns Claude Code transcript files into usage events (agent `claude-code`) and, separately, into in-memory tool results.

## Why this shape

One response spans several transcript lines, may appear in several files and may still be streaming. Transcripts are untrusted and private: only counts, ids and timestamps are stored.

## Shape

- Directory: `--claude-dir`, `CLAUDE_CONFIG_DIR`, `~/.claude`: `tokenscope/claudecode.py:default_dir`. Links and escapes are not followed (`tokenscope/claudecode.py:transcripts`).
- Key is `requestId` plus `message.id`, giving `cc-…` ids (`tokenscope/claudecode.py:_event`); repeats merge across files (`tokenscope/claudecode.py:_merge`).
- A response copied into another session's file belongs to the session `forkedFrom` names, or to none when copies disagree: `tokenscope/claudecode.py:_owner`.
- Input total is the sum of three parts, unknown if any is missing; a 5m/1h split that does not add up is dropped (`tokenscope/claudecode.py:_final`).
- The newest response of a file modified within `tokenscope/claudecode.py:IN_PROGRESS` (120 s) is deferred (`tokenscope/claudecode.py:ingest`).
- `ON CONFLICT DO NOTHING` cannot complete a row stored mid-stream, so `tokenscope/claudecode.py:_UPGRADE` fills unknowns and raises `output_tokens` directly in SQL (`tokenscope/claudecode.py:_upgrade`).
- How Claude Code was set up at each response: `tokenscope/claudecode.py:_Setup`, from an allowlist; names and texts stay in memory.
- `tokenscope ingest` reads every transcript. The automatic update (`changed=True`) skips files that match `claude-code-checkpoint.json`; a file with a deferred response is never in it.
- `tokenscope/claudecode.py:complete` and `tokenscope/claudecode.py:combine` complete stored Codex and OpenCode rows; `tokenscope/claudecode.py:session_meta` gives a session's project.
- `tokenscope/claudecode.py:load_tool_results` runs at report time, stores nothing; a subagent is its own session `<sessionId>:<agentId>`. `tokenscope/claudecode.py:load_contexts` (for [composition](../reports/composition.md)) maps responses to contexts and lists what was loaded, with the system prompt and tools of each recorded request. Both read one transcript at a time, in several processes when started from the command line (`tokenscope/fanout.py:each`).

## Connected to

- **owns:** `<home>/tokenscope/agents/claude-code/tokenscope/ledger.sqlite3` rows from transcripts
- **owned-by:** `tokenscope ingest claude-code` (`tokenscope/claudecode.py:run`)
- **joins:** [sdk-and-otel](sdk-and-otel.md), [hooks-and-init](hooks-and-init.md), [loaders](../ledger/loaders.md)
- **looks-like-but-is-not:** OTLP Claude Code logs (`tokenscope/otel.py:map_log`) write the same agent with other event ids; `tokenscope/sdk.py:record_many` matches the two on the request id (`docs/claude-code.md:OTLP`).

## If you change this

- **Hits:** the helpers `_int`, `_lines`, `_s`, `_epoch` and `transcripts` are imported by [codex](codex.md) (`_int` also by [opencode](opencode.md)). Changing the `event_id` recipe re-inserts stored history. New `requests` token columns need `tokenscope/claudecode.py:_UPGRADE`. `tokenscope/init.py:collect` calls `ingest` positionally. The tool-result shape (used through `tokenscope/sources.py:load_outputs`) is shared with `tokenscope/sources.py:_load_tool_results`.
- **Does not hit:** `tokenscope/sources.py:_load_tool_results` is Hermes `state.db` only; transcript parsing is not there. `plugins/claude-code/` only runs the hook.

## Surfaces

| Surface | Role |
|---|---|
| transcripts `*.jsonl` | reads |
| agent ledger | writes |
| optimise, profile, CLI reports | consume tool results |
