# Plugins for Claude Code and Codex

Status: **unreleased** (on `main`, not yet in a tagged release). The plugins need the `tokenscope` CLI from PyPI (`uv tool install tokenscope-ai` or `pipx install tokenscope-ai`) at a release that ships `tokenscope hook`.

A plugin keeps your TokenScope ledger fresh while you work and adds four skills: `usage` (what your agents used, across agents), `context-waste` (repeated reads, oversized tool results, context growth), `optimise` (recommendations with evidence and caveats) and `dashboard`. This repository is its own marketplace.

## Install

Claude Code:

```bash
claude plugin marketplace add bdaly3412/tokenscope
claude plugin install tokenscope@tokenscope
```

Codex (CLI 0.163 or newer):

```bash
codex plugin marketplace add bdaly3412/tokenscope
codex plugin add tokenscope@tokenscope
```

Codex skips plugin hooks until you trust them: run `/hooks` in the Codex CLI, review the three TokenScope hooks and trust them. After an update that changes a hook, Codex asks again. Skills work without trusting hooks.

## Update and uninstall

| | Claude Code | Codex |
| --- | --- | --- |
| Update | `claude plugin marketplace update tokenscope` then `claude plugin update tokenscope@tokenscope` | `codex plugin marketplace upgrade tokenscope` |
| Uninstall | `claude plugin uninstall tokenscope@tokenscope` | `codex plugin remove tokenscope@tokenscope` |
| Remove the marketplace | `claude plugin marketplace remove tokenscope` | `codex plugin marketplace remove tokenscope` |

Plugin versions follow the repository version, so an update arrives when a release bumps it.

## What the hooks do

Both plugins hook `SessionStart`, `Stop` and `SessionEnd` and run `tokenscope hook <agent>`, guarded so a missing CLI does nothing (`command -v tokenscope ... || true`; for Codex the fallback prints `{}`, which Codex requires on stdout).

`tokenscope hook claude-code|codex`:

- reads and discards at most 64 KiB of stdin and never waits for it;
- starts one detached `tokenscope ingest <agent> --since 2` (the first ever run has no `--since`, so existing history is ingested) and returns in well under a second, because a Claude Code `SessionEnd` hook has 1.5 s and Codex 3 s while the ingest takes seconds;
- runs at most one ingest per agent at a time and at most one per 60 s (state in `<home>/tokenscope/hooks/`: `<agent>.lock` with the child pid, ignored once the process is gone or after 10 minutes; `<agent>.stamp`);
- always exits 0, prints nothing for Claude Code and `{}` for Codex, and on an error writes one fixed-text line (time, agent, event, exception class) to a 50-line `hook.log`. It never exits 2, which would block `Stop` in Claude Code.

Ingestion is idempotent, so a skipped or repeated run loses nothing. `<home>` is resolved as for every other command (`TOKENSCOPE_HOME`, else the Hermes home).

## Privacy

Same as [claude-code.md](claude-code.md) and [codex.md](codex.md): the ingest reads local session files read-only and stores identifiers, model names, timestamps and token counts only. No prompts, replies, tool output, paths or commands are stored, and nothing leaves your machine. The hook itself discards its stdin.

## Do not double count

If you already send Claude Code (or Codex) telemetry to TokenScope through OTLP ([otel.md](otel.md)), do not also enable the plugin for that agent: the same calls would be recorded twice.

## What the plugins cannot see

Token counts are a proxy for use, not billing. Subscription plan limits are not visible (Codex session files carry its 5 h/weekly windows, Claude Code's do not). Claude Code transcripts have no latency. Hooks run only while the agent runs; a session that ended abnormally is picked up by the next ingest. The Codex transcript format is not a stable interface and may change.

## Layout and checks

`plugins/claude-code/` (`.claude-plugin/plugin.json`) and `plugins/codex/` (root `plugin.json`, the portable format; Codex CLI 0.163 installs it) each hold `hooks/hooks.json`, a README and `skills/`. The skills have one source, `plugins/shared-skills/`; `python scripts/sync_plugin_skills.py` copies them and a test fails on drift. Marketplaces: `.claude-plugin/marketplace.json` (Claude Code; Codex falls back to it) and `.agents/plugins/marketplace.json` (Codex, preferred when both exist). Check with `claude plugin validate plugins/claude-code --strict` and `claude plugin validate .`.

## Directories (not submitted)

- **Anthropic directory:** not submitted. The plugin passes `claude plugin validate --strict`; a submission would need an icon and the developer-portal flow, and that is a separate decision.
- **OpenAI public directory:** not submitted, and this plugin is not eligible: OpenAI states that plugins containing lifecycle hooks cannot be submitted and are not eligible for the public directory, and live capture needs the hooks. Install it from this marketplace. A hook-free, skills-only package would be a separate artifact.
