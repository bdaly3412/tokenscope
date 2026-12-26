# Contributing

Thanks for helping. Issues and pull requests are welcome.

## Ground rules

These keep TokenScope safe to install. Pull requests that break them will be asked to change:

1. **Standard library only** at runtime. Test-only dependencies (`pytest`, `fastapi`, `httpx`, `pytest-xdist`) are fine.
2. **Observe only.** Never modify a Hermes request, response, route or config, and make no model or network calls.
3. **Unknown is not zero.** A missing usage field stays `NULL` and is shown as unknown.
4. **No money claims.** Numbers are a proxy, not billing; do not add dollar or savings figures.
5. **Hooks must not block.** Anything on the request path returns immediately; slow work goes to a background thread.
6. User-facing text addresses "you" or "the user", never a specific person.

## Your first PR

1. Pick an issue labelled [good first issue](https://github.com/bdaly3412/tokenscope/labels/good%20first%20issue), or fix a typo or unclear sentence in the docs. Comment on the issue so nobody duplicates the work.
2. Fork the repo, clone your fork, and make a branch: `git clone https://github.com/<you>/tokenscope && cd tokenscope && git switch -c my-change`.
3. Install the test dependencies and run the tests before you change anything: `python -m pip install --require-hashes -r tests/requirements.txt && python -m pytest -q`.
4. Make a small change, add a test if behaviour changes, add a line to `CHANGELOG.md` under `Unreleased`, and run `python -m pytest -q` again.
5. Push the branch and open a pull request. `ci-ok` must pass before it can merge; a maintainer will review it.

## Setup

```bash
git clone https://github.com/bdaly3412/tokenscope && cd tokenscope
python -m pip install --require-hashes -r tests/requirements.txt
python -m pytest -q -n auto   # parallel; drop -n auto to debug one test at a time
python -m pip install --require-hashes -r ci/requirements/lint.txt && ruff check .
```

To check against a real Hermes install (Hermes v1.0+), set `TOKENSCOPE_HERMES_SOURCE` to the Hermes source folder and `TOKENSCOPE_HERMES_PYTHON` to its Python before running pytest; otherwise those tests skip. Also run:

```bash
hermes plugins validate .
```

## Layout

| Path | What |
| --- | --- |
| `__init__.py`, `plugin.yaml` | Hermes plugin entry: registers hooks, the context alert and `hermes tokenscope` |
| `tokenscope/` | Core ledger, observer, reports and the CLI (`python -m tokenscope`) |
| `dashboard/` | Dashboard tab: `manifest.json`, read-only API `plugin_api.py`, prebuilt `dist/` (no build step) |
| `desktop/plugin.js` | Desktop-app tab (plain ESM, no build step) |
| `plugins/` | Claude Code and Codex plugin packages (`claude-code/`, `codex/`) and the one source of their skills (`shared-skills/`, copied by `scripts/sync_plugin_skills.py`); marketplaces at `.claude-plugin/` and `.agents/plugins/`. Bump their versions with the others when releasing |
| `tests/` | `test_release_ready.py` guards the install layout |
| `docs/` | Design notes and evidence; see `docs/README.md` |
| `docs/map/` | Code map: before changing code, `docs/map/AGENTS.md` says which files own a part and what else moves |

## Pull requests

Keep them small and focused, add a test for any behaviour change, and add a line to `CHANGELOG.md` under an `Unreleased` heading.

`main` is protected: changes land through a pull request, and the `ci-ok` check must pass. It passes only when lint (ruff, actionlint, zizmor, version agreement), the test matrix (Linux on Python 3.11 to 3.14, Windows on 3.11, 3.13 and 3.14), the package checks and the test-coverage check all pass. The coverage check fails if a test ran on none of those cells and is not named in `.github/ci-exempt.txt`; what `ci-ok` does and does not claim is written in `.github/ci_proof.py`. macOS runs in the separate `macos` workflow, which does not block a merge (GitHub's macOS runners often never pick up a job); look at it after merging platform-sensitive changes. A release still requires the tests to pass on macOS. Workflow actions are pinned to commit SHAs, and every `pip install` in the workflows uses `--require-hashes` with a lock file compiled from a `.in` file with `uv pip compile --universal --generate-hashes` (the command is in each lock file's header). Dependabot proposes updates to both weekly. Changes to `.github/` go in their own pull request.

## Releasing

1. On a branch, set the new version in `pyproject.toml`, `plugin.yaml`, `dashboard/manifest.json`, `plugins/claude-code/.claude-plugin/plugin.json`, `plugins/codex/plugin.json` and `.claude-plugin/marketplace.json`, and rename `## [Unreleased]` in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD` (add a fresh empty `## [Unreleased]` above it and update the links at the bottom). `python scripts/release_check.py vX.Y.Z` must print the version.
2. Merge the pull request once `ci-ok` passes.
3. Tag the merge commit on `main` and push the tag: `git tag -a vX.Y.Z -m "TokenScope X.Y.Z" <sha> && git push origin vX.Y.Z`.
4. The `release` workflow checks that the tag is on `main` and matches the versions and changelog, runs the tests on Linux, Windows and macOS, builds the sdist, wheel and plugin zip with a SHA256SUMS file using a hash-pinned toolchain, signs a build-provenance attestation in a separate job that runs no build code (signing and publishing use the `release` environment, which only admits runs from `main` or a `v*` tag), then publishes the GitHub release with the changelog section as its notes. Only repository admins can create `v*` tags, and tags cannot be moved or deleted.
5. To publish or repair the release for an existing tag, run the workflow by hand from `main`: `gh workflow run release.yml -f tag=vX.Y.Z`. A re-run updates the notes, finishes a half-published draft, and adds missing assets; it never replaces a published asset, and it stops if `SHA256SUMS` is published but another asset is missing (delete that release, then re-run). Only the highest stable tag is marked Latest, so backfilling an older release is safe in any order.

Check a downloaded asset with `gh attestation verify <file> --repo bdaly3412/tokenscope`.

