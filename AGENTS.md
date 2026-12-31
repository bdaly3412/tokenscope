# TokenScope

Local, read-only profiler for AI agent token usage, context waste and cache behaviour. Python 3.11+, standard library only at runtime. PyPI name `tokenscope-ai`; command and import `tokenscope`.

Read `CONTRIBUTING.md` before changing code. Its ground rules (observe only, unknown is not zero, no money claims, hooks never block) decide whether a change is accepted.

If `AGENTS.local.md` exists here, read it too: notes for this machine, not tracked.

## Map

Before changing code, open [docs/map/AGENTS.md](docs/map/AGENTS.md): which files own each part and what else a change hits.

| Path | Holds |
|---|---|
| `tokenscope/` | ledger, source readers, reports, CLI (`cli.py`), standalone dashboard (`tokenscope/web/`), offline lab (`tokenscope/lab/`) |
| `__init__.py`, `plugin.yaml` | Hermes plugin entry |
| `dashboard/`, `desktop/` | Hermes dashboard and desktop tabs; plain JavaScript, no build step |
| `plugins/` | Claude Code and Codex plugins; edit skills in `plugins/shared-skills/`, then run the sync script |
| `schemas/` | JSON Schemas for `--json` output, checked by `tests/test_json_schemas.py` |
| `tests/` | pytest suite; `requirements.txt` is hash-pinned |
| `ci/`, `.github/` | hash-pinned lint and release-build requirements; workflows and `ci_proof.py`, which decides what CI runs. Design: [docs/ci.md](docs/ci.md) |
| `scripts/` | release check, skill sync, package check, README table and Quick start checks, CI statistics, benchmarks of the CLI and dashboard |
| `benchmarks/` | experiment scripts and their JSON reports |
| `docs/` | design and evidence notes; start at `docs/README.md`. Code map in `docs/map/` |

## Checks

```bash
python -m pip install --require-hashes -r tests/requirements.txt
python -m pytest -q -n auto
python -m pip install --require-hashes -r ci/requirements/lint.txt
ruff check .
actionlint
zizmor --offline .github/workflows
python .github/ci_proof.py selftest
python scripts/sync_plugin_skills.py --check
```

Try a change on synthetic data: `python -m tokenscope demo --out <dir>`, then `python -m tokenscope today --home <dir>`.

## Traps

- `main` needs a pull request and a passing `ci-ok`. Changes under `.github/` go in their own pull request.
- A pull request runs a part of the matrix, chosen from the files it changes; `main` runs all of it after the merge. No workflow runs on macOS; do not add one. A local pass is not the whole answer.
- A test that opens a documentation file needs `@pytest.mark.docs`.
- A behaviour change needs a test and a line under `Unreleased` in `CHANGELOG.md`.
- Versions live in several files that must agree; see "Releasing" in `CONTRIBUTING.md`.

## Parallel agents

Git worktrees give each agent its own folder and branch. When more than one agent works here, every agent that writes uses its own worktree; the main checkout is not shared.

```bash
git fetch origin
git worktree add .claude/worktrees/<task> -b <type>/<task> origin/main
git worktree list
git worktree remove .claude/worktrees/<task>
```

- `.claude/` is ignored by Git, so worktrees there never show up as changes.
- One task per worktree and branch. Do not edit another agent's worktree or switch its branch.
- Give two agents tasks that touch different files. Worktrees isolate edits, not merge conflicts; `CHANGELOG.md` is the usual one.
- Remove a worktree after its branch is merged, and only if `git status` in it is clean.
