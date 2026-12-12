## What and why

<!-- One or two sentences. Link the issue: Closes #N -->

## Evidence

<!-- Paste the real command output, e.g. the last line of `python -m pytest -q`. -->

## Checklist

- [ ] Tests cover the behaviour change, and `python -m pytest -q` passes locally.
- [ ] `ruff check .` passes.
- [ ] A line under `## [Unreleased]` in `CHANGELOG.md` (skip for docs-only or CI-only changes).
- [ ] The ground rules in `CONTRIBUTING.md` still hold: standard library only, observe only, unknown is not zero, no money claims, hooks never block.
- [ ] No prompt, response or tool text is stored, and no new file location is written (or `SECURITY.md` is updated).
