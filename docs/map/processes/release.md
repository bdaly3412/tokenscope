---
type: process
universe: live
status: verified
verified: 2026-12-30 2eb0975
title: release
description: From a version bump to a GitHub release and a PyPI upload.
---

# release

A tag on `main` turns one commit into attested files on GitHub and PyPI.

## Input → Movement → Output

A merged pull request carries the new version and changelog section. A `v*` tag (or a manual run from `main`) verifies, tests, builds, signs and publishes. The result is a GitHub release and, for `tokenscope-ai`, the same wheel and sdist on PyPI.

## Why this shape

Published bytes are never replaced, so checksums users recorded stay true; a shortcut that rebuilds and re-uploads would break them.

## Steps

1. Bump the three files that must be equal (`pyproject.toml:version`, `plugin.yaml:version`, `dashboard/manifest.json:version`) and the plugin trio (`.claude-plugin/marketplace.json:version`, both `plugin.json`).
2. Also bump `tests/test_plugins.py:PLUGIN_VERSION` and `docs/catalog-submission.md:version`, which tests enforce and [CONTRIBUTING](../../../CONTRIBUTING.md) does not list.
3. Rename the changelog heading; `scripts/release_check.py:check` needs a non-empty `## [X.Y.Z]` section.
4. Merge after `.github/workflows/tests.yml:ci-ok`. Agent plugin and Hermes installs that track `main` get the change now.
5. Tag the merge commit and push. `.github/workflows/release.yml:verify` checks tag format, ancestry on `main`, versions and notes, using `main`'s checker.
6. `.github/workflows/release.yml:test` runs every cell of `.github/ci_proof.py:FULL`; `build` makes sdist, wheel, plugin zip and `SHA256SUMS`; `package` installs them.
7. `.github/workflows/release.yml:attest` signs what `build` reported; `publish` creates or completes the release and fails on a partial one.
8. `.github/workflows/release.yml:pypi` uploads only files matching the release checksums, then re-reads the index. Re-run a failed upload job, not the whole workflow (`.github/workflows/release.yml:--failed`).
9. After PyPI has the version, `scripts/readme_sync.py:record` and new demo screenshots go in a follow-up pull request ([CONTRIBUTING](../../../CONTRIBUTING.md)).

## If you change this

- **Hits:** `release.yml` and [release-and-ci](../objects/delivery/release-and-ci.md); the `release`, `pypi` and `testpypi` environments and PyPI Trusted Publisher name this workflow, outside the repo. A prerelease version passes `release_check` but the `int` comparison in `tests/test_release_ready.py:test_versions_agree` cannot parse it.
- **Does not hit:** `release_check.py` does not check the plugin trio. `tokenscope/core.py:LEDGER_SCHEMA_VERSION` is unrelated to the release version.

## See

- Objects: [release-and-ci](../objects/delivery/release-and-ci.md), [agent-plugins](../objects/surfaces/agent-plugins.md)
