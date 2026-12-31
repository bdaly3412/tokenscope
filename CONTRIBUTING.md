# Contributing

Thanks for helping. Issues and pull requests are welcome.

## Ground rules

These keep TokenScope safe to install. Pull requests that break them will be asked to change:

1. **Standard library only** at runtime. Test-only dependencies (`pytest`, `fastapi`, `httpx`, `pytest-xdist`) are fine.
2. **Observe only.** Never modify a Hermes request, response, route or config, and make no model or network calls.
3. **Unknown is not zero.** A missing usage field stays `NULL` and is shown as unknown. The [rules every report keeps](#rules-every-report-keeps) follow from it.
4. **No money claims.** Numbers are a proxy, not billing; do not add dollar or savings figures.
5. **Hooks must not block.** Anything on the request path returns immediately; slow work goes to a background thread.
6. User-facing text addresses "you" or "the user", never a specific person.

### Rules every report keeps

`tests/test_invariants.py` checks these for every command, MCP tool and dashboard route. It finds them by itself, so a new one is tested from the start.

1. **No call vanishes.** The recorded calls are the calls in the report plus the calls it says it left out, with the reason.
2. **Reading again changes nothing.** The same files can be ingested any number of times, before and after rows expire, and the totals stay the same.
3. **Every surface agrees.** The command line, dashboard, MCP server and HTML report give the same answer for the same agent and window.
4. **Every agent is treated alike.** The same work gives the same result for Hermes, Claude Code, Codex and OpenCode, or the report says why not.
5. **"Not checked" is never "none".** When a source is missing, cannot be read or was not asked for, no report looks as if there was nothing in it.
6. **A count of rows is never more than the rows.**
7. **Different things stay different.** Two folders with the same name, or two profiles with the same session id, are not added together.
8. **A call dated later than the clock is in no period.** It is left out and named, like a call without a start time.

If a rule cannot hold for your report, add it to the table of that rule in the test, with the reason. A reason has to be one that you can also tell the user.

The test writes one made-up workload as the data of all four agents (`tests/synthetic_homes.py`). A failure names the seed. `TOKENSCOPE_INVARIANT_SEEDS=5 python -m pytest -q -n auto tests/test_invariants.py` adds five larger random homes.

### Measurement rules version

Stored results say under which version of the measurement rules they were made (`RULES` in `tokenscope/pricing.py`), and results of two versions are [not compared for cost](docs/measurement.md#stored-results). **Raise it by one when the same calls can give another number or verdict than before:**

- a token weight, or a threshold or assumed limit that `pricing.thresholds` lists; add a new one to that list;
- how a missing counter is bounded, which calls count as answers, or how calls are given to an attempt or a period;
- the statistics behind a verdict.

Then add an entry for the new number to `VERSIONS` in `tests/test_pricing.py`, and leave the old entries as they are. That test fails when a weight, a threshold or the price of a sample call changes without a new version. It cannot see the other cases, so check those yourself.

Do not raise it for a change of text, speed or layout, or for a new report. When a reader takes other token counts out of the same files, raise only its number in `READERS`. Several changes in one release need one new version. Say in `CHANGELOG.md` that older results are no longer compared for cost.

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
python -m pytest -q -n auto   # parallel, as in CI; drop -n auto to debug one test at a time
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

`main` is protected: changes land through a pull request, and the `ci-ok` check must pass. What runs depends on what you change:

- **Only documentation** (`*.md` in the root or `docs/`, images in `docs/img/`; added or edited, not deleted or renamed): lint and the tests that read documentation.
- **Code**: also every test on Linux with Python 3.11 and on Windows with 3.14, and the package check.
- **CI, dependencies, packaging, version files, or anything unclassified**: every supported system and Python (Linux on 3.11 to 3.14, Windows on 3.11, 3.13 and 3.14).

`main` always gets that last set after a merge, so check it there. A release runs it again before publishing.

A test must run on at least one of the cells or be named in `.github/ci-exempt.txt`. If a test opens a documentation file, mark it `@pytest.mark.docs`; it fails otherwise. [docs/ci.md](docs/ci.md) explains the design, how to change the matrix and what to do when a check fails. What `ci-ok` does and does not claim is written in `.github/ci_proof.py`.

No workflow runs on macOS, for pull requests or releases: GitHub's macOS runners often never pick up a job. Do not add a macOS job. macOS is therefore untested.

Workflow actions are pinned to commit SHAs, and every `pip install` in the workflows uses `--require-hashes` with a lock file compiled from a `.in` file with `uv pip compile --universal --generate-hashes` (the command is in each lock file's header). Dependabot proposes updates to both weekly. Changes to `.github/` go in their own pull request.

## Check JSON reports before tagging

From the repository root, run `python -m pytest -q tests/test_json_schemas.py tests/test_share.py`.
This covers unknown usage in `profile --json` and the `share` allowlist, including failed analysis.

<details>
<summary>Run both commands on demo data and an empty history</summary>

Run this Python snippet from the repository root. It checks the [profile](schemas/profile.json) and [share](schemas/share.json) schemas in a temporary directory. An empty history needs an initialised ledger. A missing ledger makes `profile` exit 3.

```python
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from tokenscope.core import connect_writer

sys.path.insert(0, "tests")
from test_json_schemas import SCHEMAS, check, write_demo

with tempfile.TemporaryDirectory() as tmp:
    demo, empty, claude = (Path(tmp) / name for name in ("demo", "empty", "claude"))
    claude.mkdir()
    write_demo(demo)
    connect_writer(empty / "tokenscope" / "ledger.sqlite3").close()
    for home in (demo, empty):
        for cmd, flags in (("profile", ["--json"]), ("share", ["--claude-dir", claude])):
            args = [sys.executable, "-m", "tokenscope", cmd, "--home", home, *flags]
            report = json.loads(subprocess.check_output(args))
            if check(SCHEMAS / f"{cmd}.json", report):
                raise SystemExit(f"{home.name} {cmd} failed schema validation")
            print(home.name, cmd, "OK")
```

Expect four `OK` results.

</details>

If `share` exposes private data, [report it privately](SECURITY.md#reporting-a-vulnerability). For other regressions, open an issue with the version or commit, a minimal synthetic reproducer, the command and the expected and actual results. Link the issue from the release PR if one is open.

## Releasing

Before you start, check that the last release's ledger survives the upgrade: in a new virtual environment, `pip install tokenscope-ai`, then `python scripts/upgrade_check.py --old <path to its tokenscope>`. It takes under a minute, uses synthetic data only and must report 0 problems. A `note` line is a difference the changelog already accounts for; after a release, empty `EXPLAINED` in the script.

1. On a branch, set the new version in `pyproject.toml`, `plugin.yaml`, `dashboard/manifest.json`, `plugins/claude-code/.claude-plugin/plugin.json`, `plugins/codex/plugin.json` and `.claude-plugin/marketplace.json`, and rename `## [Unreleased]` in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD` (add a fresh empty `## [Unreleased]` above it and update the links at the bottom). `python scripts/release_check.py vX.Y.Z` must print the version.
2. Merge the pull request once `ci-ok` passes.
3. Tag the merge commit on `main` and push the tag: `git tag -a vX.Y.Z -m "TokenScope X.Y.Z" <sha> && git push origin vX.Y.Z`.
4. The `release` workflow checks that the tag is on `main` and matches the versions and changelog, runs the tests on every supported system and Python, builds the sdist, wheel and plugin zip with a SHA256SUMS file using a hash-pinned toolchain, installs those files on Linux and Windows, signs a build-provenance attestation in a separate job that runs no build code (signing and publishing use the `release` environment, which only admits runs from `main` or a `v*` tag), then publishes the GitHub release with the changelog section as its notes. Only repository admins can create `v*` tags, and tags cannot be moved or deleted.
5. To publish or repair the release for an existing tag, run the workflow by hand from `main`: `gh workflow run release.yml -f tag=vX.Y.Z`. A re-run updates the notes, finishes a half-published draft, and adds missing assets; it never replaces a published asset, and it stops if `SHA256SUMS` is published but another asset is missing (delete that release, then re-run). Only the highest stable tag is marked Latest, so backfilling an older release is safe in any order.

6. Once PyPI has the new version, open a pull request that brings the README in step with it: run `python scripts/readme_sync.py --record` (it reads the published package and needs the network), remove what is now released from "New on main" (the whole section, its links and the † lines above the two tables, if nothing is left), search the README and `docs/` for the old version number and "on `main`", replace the sample outputs with what the released version prints (the finding under "What a finding looks like" already reads differently on `main`), and check the result with `python -m pytest -q tests/test_readme.py`. Then run the Quick start against the published package: in a new virtual environment, `pip install tokenscope-ai`, then `python scripts/quickstart_check.py <path to its tokenscope> --released`.
7. Retake the screenshots in `docs/img/` from synthetic data only: `python -m tokenscope demo --out ts-demo`, then `python -m tokenscope dashboard --home ts-demo`. Replace `dashboard-overview.png` and any other image whose layout changed, and check that no real name, path or usage is in the picture.

Check a downloaded asset with `gh attestation verify <file> --repo bdaly3412/tokenscope`.

