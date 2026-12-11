# Changelog

All notable changes to TokenScope. Dates are UTC. Versions follow [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-11

First public, self-installable release.

### Added
- One-command install: the repository root is now the Hermes plugin, so `hermes plugins install bdaly3412/tokenscope --enable` works directly.
- `hermes tokenscope <command>`: the reporting CLI is registered with Hermes, so no separate Python install is needed.
- `tokenscope alert on|off|status`, with `--auto-file on|off` and `--cap/--soon/--now` to fit your model's context window. It writes only `alert-settings.json`.
- The dashboard, desktop tab and `context` command read the same configurable meter cap.
- Opt-out marker: an empty `profiles/<name>/tokenscope/exclude` file leaves that profile out of every report.
- A clear message when no ledger exists yet, instead of empty reports.
- CI on Linux, macOS and Windows; `SECURITY.md`, `CONTRIBUTING.md` and `docs/evidence.md`.

### Changed
- Hermes home discovery is cross-platform: `TOKENSCOPE_HOME`, then `HERMES_HOME` (a profile home maps back to the root), then `%LOCALAPPDATA%/hermes`, then `~/.hermes`.
- The alert's safety-net auto file is **off by default**, so nothing is written into your repositories unless you opt in.
- The offline experiment library moved from `lab/` to `tokenscope/lab/`.
- `plugin.yaml` declares only the hooks the plugin registers.
- Minimum Python is now 3.11, matching Hermes v1.0 (3.10 lacked the SQLite error codes the busy-retry uses).
- README rewritten: a diagram, quick start, and setup for Hermes, Claude Code, Codex and other agents.

### Removed
- The hard-coded exclusion of one developer's pilot profile (replaced by the opt-out marker).

## [0.1.0] - 2026-12-04

- Observe-only ledger, reporting CLI, dashboard tab, desktop tab and context alert, validated in a three-day live pilot (2,214 of 2,214 calls captured). Manual-copy install only.

[0.2.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.2.0
[0.1.0]: https://github.com/bdaly3412/tokenscope/commits/main
