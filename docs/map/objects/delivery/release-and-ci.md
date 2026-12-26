---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: release-and-ci
description: CI gate, release workflow, packaging metadata and the version and package checks.
files: [.github, ci, pyproject.toml, plugin.yaml, scripts/release_check.py, scripts/check_dist.py]
tests: [tests/test_release_check.py, tests/test_release_ready.py, tests/test_version_flag.py, tests/test_plugins.py]
---

# release-and-ci

What must be green to merge, and what a `v*` tag publishes. Flow: [release process](../../processes/release.md).

## Why this shape

One required check (`ci-ok`) lets the matrix change without editing the ruleset, and it proves its own claims. Release signing runs apart from build code.

## Shape

- Gate: `.github/workflows/tests.yml:ci-ok` needs lint, pytest, coverage, package. `.github/ci_proof.py:gate`, `.github/ci_proof.py:selftest`, `.github/ci_proof.py:workflow_errors`, `.github/ci_proof.py:MUTANTS`.
- Coverage: every test ran on a cell or is listed in `.github/ci-exempt.txt:tests.test_dashboard_render` and siblings.
- macOS is advisory on PRs (`.github/workflows/macos.yml:Advisory`) but required by `.github/workflows/release.yml:macos-latest`.
- Versions: `scripts/release_check.py:versions` reads three files, `scripts/release_check.py:check` adds the changelog section.
- `scripts/check_dist.py:main` installs the wheel or sdist clean. It runs in `tests.yml` and `macos.yml`, not in `release.yml`.
- `pyproject.toml:tokenscope-ai` has no `[build-system]` on purpose (Hermes install).
- `plugin.yaml:provides_hooks` is the Hermes manifest.

## Connected to

- **owns:** workflows, packaging metadata, release checks.
- **owned-by:** repository rulesets and environments on GitHub.
- **joins:** [agent-plugins](../surfaces/agent-plugins.md), [demo-and-pilot](demo-and-pilot.md) (`check_dist` runs the demo).

## If you change this

- **Hits:** `.github/` changes go in their own PR (`CONTRIBUTING.md:.github/`). Editing `tests.yml` can break `selftest` mutants; a new job joins `ci-ok`'s `needs`; a matrix change changes the report count in `coverage reports 7`. Renaming an exempt test means editing `ci-exempt.txt`. Actions are SHA-pinned; `pip install` uses hash-locked files (`ci/requirements`, `tests/requirements.txt`), regenerated from their `.in`. `release.yml` takes `release_check.py` and the build toolchain from `main`, also for old tags; tests use the tag's own pins, and `main`'s only when the tag has no hash-locked file.
- **Does not hit:** `dashboard/manifest.json` is version-checked here but owned by [hermes-tabs](../surfaces/hermes-tabs.md). `ci_proof.py versions` does not check plugin manifests; tests do.

## Surfaces

| Surface | Role |
|---|---|
| GitHub Actions, PyPI, GitHub releases | run and publish |
| Hermes, pip, uv, pipx | read the metadata |
