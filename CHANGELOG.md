# Changelog

All notable changes to TokenScope. Dates are UTC. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-12

### Added
- Cache-bust diagnosis (opt-in, `tokenscope cachebust on`): per-request keyed hashes of the system prompt, tool set and message history, plus a tool-name diff, name the segment (`system_prompt`, `tool_set`, `history_rewrite`, `idle_ttl` or `unknown`) behind each cache rebuild. Cache markers are ignored where Hermes places them (key order and `cache_control` used as data are hashed), retries are compared with the state before them, and `idle_ttl` uses the shortest cache lifetime the request's markers asked for. The key id includes a hash-scheme version. `tokenscope cachebust [--json]` and `/api/plugins/tokenscope/cachebust` report it; `cachebust status` shows whether the hook is actually running; `cachebust off` deletes the key and the stored hashes, and a running Hermes stops its hook within 5 s (it never adopts a new key mid-run). Fingerprints use at most half the queue, get one write attempt, keep 10% of the disk budget free for request rows and have their own health counters. The ledger gains an additive `cache_fingerprints` table, created even when the ledger is at its disk budget; if that migration fails (disk full), the ledger still opens without it. No text is stored; hook cost is measured in `docs/cache-bust.md`.
- Release automation: pushing a `vX.Y.Z` tag runs `scripts/release_check.py` (tag, versions and changelog agree), the tests, a build with a signed provenance attestation, and publishes the GitHub release. See CONTRIBUTING.md, "Releasing".
- CI: SHA-pinned actions, lint (ruff, actionlint, zizmor), hash-locked dependencies for every CI and release install (`uv pip compile --generate-hashes`), Dependabot, and a single `ci-ok` check for branch protection.
- Releases also carry the signed provenance as `tokenscope-<version>.sigstore.json`; SECURITY.md explains how to verify a download.
- OpenSSF Scorecard runs weekly and on every push to `main`; its findings appear in code scanning and its score in the README.

### Fixed
- CI: the storage-envelope test gave the bounded expiry sweep a fixed 5 seconds, so a slow macOS runner failed it with rows still pending. It now allows one tick per pending batch (`core.PRUNE_BATCH`). A test stuck for 4 minutes now dumps every thread's stack, so an intermittent CI hang leaves evidence.
- Lint: removed unused imports and a dead variable; `ruff` (syntax and pyflakes rules) now passes.

## [0.2.1] - 2026-12-11

### Fixed
- Writer contention is no longer reported as an error when nothing was lost. When another process held a profile ledger's write lock (a gateway beside a CLI, or the previous plugin instance during a reload), the observer counted `write_errors` and `maintenance_errors` and logged "ledger busy; metadata may be lost", although every row was still saved. On the author's machine that came to 64 `write_errors` and 288 `maintenance_errors` across 25 profile ledgers, with 0 rows dropped. Now a busy counters-only flush is retried later, a busy housekeeping pass is counted as `maintenance_deferred`, and `write_errors` is counted for a busy ledger only when a row is actually dropped. This closes pilot incident 1, the hot-reload race: reloads already close the old observer through `on_unload`, and the shared ledger deduplicates by event ID.
- An idle observer now runs housekeeping once a minute instead of every second, so it no longer takes the shared write lock every second. Housekeeping still runs every second while rows are arriving, expired rows remain, or a reader keeps a large WAL (over an eighth of the disk budget) from being truncated; a small WAL pinned by an open dashboard no longer keeps the fast cadence. While idle, an expired row can be pruned up to a minute late.
- At shutdown, the observer now waits up to 2 seconds (always within the `close()` timeout) for another writer to release the lock, so its health counters, including `dropped`, are saved. Without this, a hot-reload overlap could discard them silently. If the lock is still held, it logs "health counters not saved". Shutdown never starts a write that its slowest recent busy write says would end past the deadline, and runs housekeeping only with time to spare, so `close()` stays within its timeout on a slow host. A GitHub macOS runner had exceeded it.

### Added
- Upgrade tests (`tests/test_upgrade.py`) freeze every ledger schema that has shipped (the 2026-12-01 baseline and the retention schema used through 0.2.0). They check that the current observer and readers keep every row, health counter and task binding, and that baseline rows get one full retention window from the upgrade.
- README: what `hermes plugins update` keeps, and how to move a copied or pinned install onto a tracked one.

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

[Unreleased]: https://github.com/bdaly3412/tokenscope/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.3.0
[0.2.1]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.2.1
[0.2.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.2.0
[0.1.0]: https://github.com/bdaly3412/tokenscope/commits/main
