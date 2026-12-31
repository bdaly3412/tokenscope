---
type: object
universe: live
status: verified
verified: 2026-12-30 db50333
title: finding-lifecycle
description: Ties experiments to an optimise finding, gives its state and next command, and watches verified improvements.
files: [tokenscope/findings.py]
tests: [tests/test_findings.py]
---

# finding-lifecycle

What was tried against one finding, what came of it, and whether a verified improvement still holds.

## Why this shape

The parts existed: findings, three kinds of experiment, one claim test. This connects them and decides nothing itself, so a verdict here can never differ from the command that gives it.

## Shape

- The log, `<home>/tokenscope/findings.jsonl`: append-only link, date and result lines with a checksum. `tokenscope/findings.py:load` returns the links and why the log is damaged, if it is; then every verdict is withheld.
- Recording: `tokenscope/findings.py:discover` finds the id in a report, `tokenscope/findings.py:link` writes it, `tokenscope/findings.py:conclude` writes the result when an experiment is stopped.
- Verdict to state: `tokenscope/findings.py:_period_state`, `tokenscope/findings.py:_eval`, `tokenscope/findings.py:_paired`.
- Still holding: `tokenscope/experiment.py:monitor` against numbers kept by `tokenscope/experiment.py:kept` (the ledger prunes them), at the prices kept with them. A suite is monitored by running it again: `tokenscope/findings.py:_suites`.
- `tokenscope/findings.py:attach` puts `lifecycle` on each finding of `tokenscope/optimise.py:build`.
- Ids: `tokenscope/optimise.py:_fid` over rule and key, then project, then `tokenscope/optimise.py:_subject`.

## Connected to

- **owns:** findings.jsonl, finding states, the next command.
- **owned-by:** [answer-a-report](../../processes/answer-a-report.md).
- **joins:** [recommendations](../reports/recommendations.md), [eval-and-experiments](eval-and-experiments.md), [gates-outcomes](../reports/gates-outcomes.md) (its file lock).
- **looks-like-but-is-not:** a finding's `status` and `evidence_level` come from its rule and never change here.

## If you change this

- **Hits:** an id or what it is made of: recorded links stop matching. A verdict string of `experiment report`: `_period_state`. A key of `window_metrics` that `compare` reads: results already recorded lack it, and `tokenscope/experiment.py:thaw` must refuse them. JSON: `schemas/recommendations.json`.
- **Does not hit:** `share` and the dashboard, which never read the log; experiments that are linked to no finding.

## Surfaces

| Surface | Role |
|---|---|
| [cli](../surfaces/cli.md) | `optimise --status`, `--explain`; `experiment start --finding`, `link`, `stop` |
