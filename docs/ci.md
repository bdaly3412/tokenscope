# CI and releases: what runs, and what a green check proves

The rules are code: [`.github/ci_proof.py`](../.github/ci_proof.py). This page says why they are what they are.

## What runs

| Plan | When | Jobs |
|---|---|---|
| `docs` | a pull request to `main` that only adds or edits documentation files | `check`, `ci-ok` |
| `code` | a pull request to `main` that also changes known code folders | `check`; tests on Linux 3.11 and Windows 3.14 (two shards); package on Linux 3.14; `ci-ok` |
| `full` | every push to `main`, every Monday, a manual run, a pull request to another branch, and any pull request that touches CI, dependencies, packaging, version files or a path nobody has classified | `check`; tests on Linux 3.11 to 3.14 and Windows 3.11, 3.13 and 3.14 (two shards each); package on both systems with 3.11 and 3.14; `ci-ok` |
| release | a `v*` tag | the `full` cells on the tagged commit, the built files installed on both systems, then signing and publishing |

`check` decides the plan, lints, checks the workflows and runs the tests that read documentation. Nothing else starts until it passes.

Outside pull requests, `TOKENSCOPE_INVARIANT_SEEDS` makes `tests/test_invariants.py` check five larger random homes beside its small one. They can fail on `main` where the pull request passed; the failure names the seed, and the same variable repeats it locally.

To ask for the full plan on a branch: `gh workflow run tests.yml --ref <branch>`.

## What a green `ci-ok` means

It means the plan for this change ran and passed. The job's summary page names the plan and lists what was not run.

| Case | What the gate does |
|---|---|
| ran and passed | needed for every job in the plan |
| not needed for this change | allowed only if the gate, working from the commit itself, gets the same plan |
| deferred (a cell only `full` has) | allowed, and listed in the summary; runs on `main` after the merge and before a release |
| skipped, cancelled or missing although planned | fails |
| failed | fails |

A `code` pull request can therefore merge and then fail on `main` on a cell it did not run. Look at `main` after merging; a release cannot be published while one of those cells fails, because it runs them all again.

GitHub treats a skipped required check as passed. That is why `ci-ok` always runs and compares results with the plan, and why the workflow has no path filters, which would leave the check pending for ever.

## How a change is classified

The diff comes from the merge commit GitHub makes for the pull request, so titles, labels, commit messages and the branch's own history play no part. Each changed file is judged alone and the largest plan wins.

A pull request to another branch gets the full plan. Its check stays on the commit when the pull request is later pointed at `main`, where the same commit is a larger change.

- A documentation file is `*.md` in the root or under `docs/`, or an image in `docs/img/`. It must be a regular file that was added or edited. A deletion, a rename, a link or a mode change is not a documentation change. Nor is a name that Windows cannot check out, because no Windows job would notice.
- Markdown under `plugins/` is shipped to users, so it is code.
- A file that matches no rule gets the full plan. So does a diff that is empty or cannot be read.

Some tests read documentation. They are marked `@pytest.mark.docs` and run in `check` for every change. `tests/conftest.py` watches every file the tests open and fails an unmarked test that opens a documentation file, so the list cannot go stale. It does not see files opened by a subprocess.

## Why this shape

Measured on GitHub's records of December 2026 and on a local machine pinned to 2 cores with 4 threads, like a hosted runner.

- **Each run asked for 14 of the 20 jobs GitHub's Free plan runs at once.** With four pull requests open on 30 December the workflow reached 20, single jobs waited up to 6 minutes, and runs took 22 to 31 minutes. No job failed for lack of a Linux or Windows runner; all 74 that did were macOS.
- **The suite ran on one of four cores.** Four workers cut 274 s to 94 s locally. Five to eight gained at most 4 s, three took 111 s, and `--dist loadfile` took 123 s because one file holds 40% of the work.
- **Most cells repeated each other.** In 19 attempts with a failed Linux or Windows test job, the `code` cells would have caught 13. In four of the others one Windows cell ran into the old 12-minute limit. The last two were a single cell each: one passed when re-run on the same commit, one on the next commit.
- **3.11 and 3.14 are both needed.** 3.11 is the oldest supported. One test needs `compression.zstd`, which is new in 3.14, and a 3.14-only `argparse` change has broken the CLI before.
- **Windows is split in two** because it is two to three times slower than Linux. The rest of the waiting is disk sync, so its temporary files go to `RUNNER_TEMP`.

Not adopted:

- *Path filters*: they leave required checks pending.
- *A merge queue*: only for repositories owned by an organisation.
- *Reusing test results from `main` in a release*: it would save ten jobs per release, and make the release depend on another run's records.
- *Reusing the pull request's package in a release*: files must not cross from code anyone can propose into a signed release.
- *Caching bootstrap results between tests*: most of the test time is repeated resampling with identical input. The repetition is in the product, so that is where to fix it.
- *A macOS job, even an optional one*: 74 jobs in 36 runs never got a macOS runner. macOS is untested; do not claim otherwise.

## Changing it

- **Python or platform support**: edit `FULL` and `CODE` in `ci_proof.py`. Both workflows take their matrices from there. The selftest fails if they disagree with the classifiers in `pyproject.toml`, or if `code` loses a system or the oldest or newest Python.
- **Number of workers, timeouts, order of steps**: edit the workflow. The selftest reads its structure, not its text. It rejects anything that could hide a failure: a step that can be skipped, a pytest option that can leave tests out, another shell, a pipe or `||`, extra permissions, an action that is not pinned to a commit.
- **A new job**: `ci_proof.py` fails until `job_errors` says what its result means.
- **A new rule**: add a broken workflow to the `MUTANTS` lists that the rule must reject.
- **A test that can run nowhere in CI**: name it in `.github/ci-exempt.txt`. If it needs a cell that only `full` has, write `full-only: <test>`; it must then run there.
- **pytest settings**: `pyproject.toml` may set only `faulthandler_timeout`, and `tests/conftest.py` is the only `conftest.py`. Anything else could leave tests out unseen, so the selftest rejects it.

Run `python .github/ci_proof.py selftest` before pushing (it needs `ci/requirements/lint.txt`).

A pull request can edit these rules, because GitHub takes the workflow from the pull request. Test code can do as much: it runs in the process that writes the report. Changes under `.github/`, `ci/` and `tests/` need a reviewer who reads them. The gate is there to catch mistakes, not a hostile author. The reports are downloaded outside the checkout, so that a committed link cannot replace the gate script.

## When something fails

- **`check`**: lint, a broken CI rule or a documentation test. The log says which.
- **`test`**: the log ends with the failed tests. To repeat a shard: `python -m pytest -n 4 --shard 1of2`. For one test, drop both options. Their names and messages are also annotations on the run, the first ten of each job, which can be read without signing in. They are written as the tests fail, so a job stopped at its time limit has them too.
- **`ci-ok` alone**: a test ran nowhere, a report is missing, or a job did not follow the plan. The error names it.
- **No runner, a lost runner, a failed download**: infrastructure. The job has no failed test. Re-run the failed jobs.

Durations and the slowest tests are in the run summary. For the trend, `python scripts/ci_stats.py --runs 40` reports wall clock, runner time, waiting and failures from GitHub's records. Compare before and after with the same command.

## Releases

A tag runs these jobs; each needs the ones before it.

1. `verify`: the tag is on `main`, and versions and changelog agree.
2. `test` (every `full` cell, on the tagged commit) and `build`.
3. `package`: installs the files that `build` made, not a rebuild.
4. `attest`: checks the files against the checksum `build` reported, then signs.
5. `publish` and `pypi`: check them again. They hold their own permission and environment, and run no repository code.
6. `quickstart`: after the upload, runs the README's Quick start against the latest `tokenscope-ai` on PyPI, skipping commands marked †. It installs that package without a hash and holds no permission. `package` has already run every Quick start command against the built files.

The test and package jobs run repository code and could replace an artifact, but not another job's output. That is why every job that builds, signs or publishes compares what it downloads with a checksum from the output of the job that made it.

If an infrastructure failure stops a release, use "re-run failed jobs": it keeps the files already built. A new run builds a new sdist with different bytes, and the workflow refuses to put those next to published ones. A failure in `test`, `package` or `verify` is about the release itself: fix it on `main` and tag a new version.
