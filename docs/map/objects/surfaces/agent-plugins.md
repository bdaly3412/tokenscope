---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: agent-plugins
description: Claude Code and Codex plugin packages: ingest hooks, skills and marketplaces.
files: [plugins, .claude-plugin, .agents, scripts/sync_plugin_skills.py]
tests: [tests/test_plugins.py, tests/test_release_ready.py]
---

# agent-plugins

Thin packages around the installed `tokenscope` CLI; they bundle no profiler.

## Why this shape

A hook must never break the host agent, so each command no-ops without the CLI. Both hosts need their own copy of the skills, so one source is copied by script.

## Shape

- Hooks on SessionStart, Stop and SessionEnd call `tokenscope hook`: `plugins/claude-code/hooks/hooks.json:SessionEnd`, `plugins/codex/hooks/hooks.json:command_windows`. Codex falls back to printing `{}`.
- Manifests: `plugins/claude-code/.claude-plugin/plugin.json:version`, `plugins/codex/plugin.json:version`.
- Marketplaces: `.claude-plugin/marketplace.json:./plugins/claude-code` (has a version) and `.agents/plugins/marketplace.json:./plugins/codex` (none).
- Skills: edit `plugins/shared-skills`, then `scripts/sync_plugin_skills.py:drift` writes both copies (`--check` only reports).

## Connected to

- **owns:** manifests, hook files, skills, marketplaces.
- **owned-by:** Claude Code and Codex install and run them.
- **joins:** [hooks-and-init](../ingest/hooks-and-init.md) (`tokenscope/hookrun.py:run`), [release](../../processes/release.md).
- **looks-like-but-is-not:** root `plugin.yaml` and `__init__.py` are the Hermes plugin. `tokenscope init` setup lives in [hooks-and-init](../ingest/hooks-and-init.md).

## If you change this

- **Hits:** users directly: marketplaces added without a tag follow the default branch (`docs/plugins.md:marketplace`), so a merge ships. Claude Code finds hook updates by version, and Codex asks users to re-trust changed hooks. Versions must match each other, not trail `pyproject.toml`, and equal `tests/test_plugins.py:PLUGIN_VERSION`. A renamed CLI command breaks skills and hooks against installed CLIs.
- **Does not hit:** `plugins/claude-code/skills` and `plugins/codex/skills` are generated; editing them alone fails `tests/test_plugins.py`. `scripts/release_check.py:versions` does not read these manifests.

## Surfaces

| Surface | Role |
|---|---|
| Claude Code, Codex | run hooks and skills |
| Ledgers | written by the CLI the hook starts |
