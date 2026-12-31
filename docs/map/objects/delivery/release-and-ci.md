---
type: object
universe: live
status: verified
verified: 2026-12-30 2eb0975
title: release-and-ci
description: CI gate, release workflow, packaging metadata and the version and package checks.
files: [.github, ci, pyproject.toml, plugin.yaml, scripts/release_check.py, scripts/check_dist.py, scripts/readme_sync.py, scripts/quickstart_check.py, scripts/released.json]
tests: [tests/test_release_check.py, tests/test_release_ready.py, tests/test_version_flag.py, tests/test_plugins.py, tests/test_readme.py]
---

# release-and-ci

What must be green to merge, and what a `v*` tag publishes. Flow: [release process](../../processes/release.md).

## Why this shape

One required check (`ci-ok`) lets the matrix change without editing the ruleset. A pull request runs only what its files need, so the gate works out the plan again and compares. Reasons and numbers: [ci.md](../../../ci.md).

## Shape

- Plan: `.github/ci_proof.py:tier_of` puts each file in `docs`, `code` or `full`; `.github/ci_proof.py:FULL` and `.github/ci_proof.py:CODE` list the cells for both workflows.
- Gate: `.github/workflows/tests.yml:ci-ok` needs check, test, package. `.github/ci_proof.py:job_errors`, `.github/ci_proof.py:report_errors`.
- Workflow rules: `.github/ci_proof.py:tests_errors`, `.github/ci_proof.py:release_errors`, each with mutants (`.github/ci_proof.py:TESTS_MUTANTS`).
- `tests/conftest.py:pytest_collection_modifyitems` shards; `tests/conftest.py:_only_docs_tests_read_docs` guards the `docs` mark.
- Coverage: every test ran on a cell or is listed in `.github/ci-exempt.txt:tests.test_dashboard_render` and siblings.
- No workflow runs on macOS (a standing rule, see `CONTRIBUTING.md`); a macOS-only fault is not caught.
- Versions: `scripts/release_check.py:versions` reads three files, `scripts/release_check.py:check` adds the changelog section.
- `scripts/check_dist.py:main` installs the wheel or sdist clean. `release.yml` runs it on the files it will publish.
- `scripts/readme_sync.py:render` writes the README's source table from `tokenscope/sources.py:SUPPORT` and marks what `scripts/released.json` lacks; `--record` rewrites that file from PyPI after a release.
- `scripts/quickstart_check.py:main` runs the README's Quick start; `check_dist` calls it on the built package.
- `pyproject.toml:tokenscope-ai` has no `[build-system]` on purpose (Hermes install).
- `plugin.yaml:provides_hooks` is the Hermes manifest.

## Connected to

- **owns:** workflows, packaging metadata, release checks.
- **owned-by:** repository rulesets and environments on GitHub.
- **joins:** [agent-plugins](../surfaces/agent-plugins.md), [demo-and-pilot](demo-and-pilot.md) (`check_dist` runs the demo).

## If you change this

- **Hits:** `.github/` changes go in their own PR (`CONTRIBUTING.md:.github/`). Editing a workflow can break `selftest`; a new job needs a decision in `job_errors`; a new top-level folder gets the full plan until `CODE_FILE` names it. Renaming an exempt test means editing `ci-exempt.txt`. Actions are SHA-pinned; `pip install` uses hash-locked files (`ci/requirements`, `tests/requirements.txt`), regenerated from their `.in`. `release.yml` takes `release_check.py`, the cells and the build toolchain from `main`, also for old tags; tests use the tag's own pins, and `main`'s only when the tag has no hash-locked file.
- **Does not hit:** `dashboard/manifest.json` is version-checked here but owned by [hermes-tabs](../surfaces/hermes-tabs.md). `ci_proof.py versions` does not check plugin manifests; tests do.

## Surfaces

| Surface | Role |
|---|---|
| GitHub Actions, PyPI, GitHub releases | run and publish |
| Hermes, pip, uv, pipx | read the metadata |
