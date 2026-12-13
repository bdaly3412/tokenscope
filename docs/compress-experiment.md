# Context compression experiments

`tokenscope compress-experiment plan|run|report|list` measures the **quality cost** of pruning, summarising or
compressing context, per task type, before you adopt any setting. It runs one task suite ([eval suite](eval.md)) under
several *arms*, paired and order-balanced, and compares each arm with a baseline. Everything is an **EXPERIMENT on this
machine; paired association, not proof; weighted proxy units, not money**.

TokenScope never edits Hermes config. An arm is applied by *your* task command, which receives the arm through its
environment: `TOKENSCOPE_ARM=<label>` plus the arm's own `env`.

## Experiment file

```json
{
  "experiment": "prune-trial",
  "suite": "suite.json",
  "baseline": "full",
  "arms": [
    {"label": "full", "env": {}},
    {"label": "prune-50", "env": {"MY_WRAPPER_PRUNE": "0.5"}, "kind": "prune"}
  ],
  "blocks": 3,
  "task_types": {"fix-parser": "code", "summarise-doc": "writing"},
  "margin": 0.05,
  "cooldown_s": 0
}
```

Strict: unknown keys, duplicate keys, `NaN`, files over 1 MiB and bad values are refused (exit 3) before anything runs.
`experiment` and arm labels are letters, digits, `_` and `-`. 2-6 arms; `baseline` must be one of them; `kind` is
`prune`, `summarise`, `compress` or `other`. `suite` is relative to the experiment file, no `..`, no absolute path. Arm
`env` is merged over the suite's `config.env` with the same checks as eval (NUL, names differing only by case);
`TOKENSCOPE_ARM` is always set and cannot be overridden. Every suite task needs an entry in `task_types`; a task
without one is grouped as `untyped` with a warning. `blocks` (default 3) is how many times the whole suite runs per arm;
`margin` (default 0.05) is the non-inferiority margin on pass rate; `cooldown_s` sleeps between arm-blocks.

## Plan

`compress-experiment plan FILE` prints, per block, the arm order (block *b* rotates the arm list by *b*, so two arms
alternate AB, BA, AB), the total attempts and how many are LLM attempts (tasks not declaring `"llm": false`). It runs
nothing and states that running spends model quota.

## Run

```
tokenscope compress-experiment run FILE [--confirm-spend] [--restart --force] [--show-output] [--home H]
```

Refuses (exit 3) unless `--confirm-spend` when any task is an LLM task. Each arm-block is one eval run
(`<experiment>.<arm>.b<n>`, label = arm) executed in-process. The experiment manifest
`<home>/tokenscope/compress/<experiment>.json` holds the experiment file sha256, the suite sha256, the schedule, run ids
and a status per run, and env **keys with the sha256 of each value** (as eval does; unsalted, so keep secrets out).
Never stored: prompts, responses, child output, env values.

**Resumable:** re-running skips arm-blocks whose eval manifest exists, and says so. An arm-block that crashed after
recording outcomes but before its manifest is refused loudly (`already exists`), never double counted. Changing the
experiment file blocks a plain resume. `--restart` refuses when manifests exist unless `--force`; with `--force` it starts a
new generation of run ids (`...b<n>.r<k>`), keeping the old eval runs.

## Report

`compress-experiment report ID [--resamples 2000] [--seed 0] [--json]`. Per arm and task type: attempts, pass rate
(Wilson 95%), cost per attempt (known attempts only, unknown counted), cost per verified success (**undefined** when
there are zero passes). For each non-baseline arm and task type:

- Attempts are **paired** by (block, task, attempt). Discordant counts (arm-only pass, baseline-only pass) are shown.
- Quality difference = arm pass rate - baseline pass rate over the pairs, with a seeded 95% bootstrap interval that
  resamples *tasks* (all of a task's pairs together).
- Cost change = mean paired difference in weighted units over pairs where both attempts have known cost, same bootstrap.
  Unknown cost is never 0; with no known pair, cost change is absent and nothing is recommended.

**Verdicts** (from the quality interval): `quality cost detected` when the upper bound is below 0; `non-inferior within
margin` when the lower bound is at least `-margin`; otherwise `inconclusive`. Fewer than 5 paired tasks: `too little
data`. **Recommendation, per task type only:** an arm is recommended for a type when it is non-inferior *and* the upper
bound of its cost change is below 0; otherwise `no recommendation for <type>`. There is never a global recommendation
across types. With several eligible arms the one with the lowest point cost change is named and all are listed.

`--json` has `schema: tokenscope.compress.v1`. Report always exits 0 for a readable experiment, 3 for bad input.
`list` shows experiments with status and completed arm-blocks.

## What it cannot tell you

- **The setting took effect.** TokenScope cannot verify that your command honoured the arm. Make the wrapper log it.
- **Cache effects.** Cache state differs across arms (cold vs warm); order balancing and `cooldown_s` reduce but do not
  remove it, and cost differences may partly be cache differences.
- **Cost attribution** is by time window (see [eval](eval.md)): run on an otherwise idle Hermes home.
- **Model drift.** Pin the model version for the whole experiment.
- **Causality, other task types, other models.** Few tasks give wide intervals; a non-inferior verdict at one margin
  is not proof of no quality loss.

## Worked example

`suite.json` has task `fix-parser` (`cmd`: `["python", "wrapper.py", "fix-parser"]`, `check`: your tests). `wrapper.py`:

```python
import os, subprocess, sys

arm = os.environ["TOKENSCOPE_ARM"]
ratio = os.environ.get("MY_WRAPPER_PRUNE", "0")
print(f"arm={arm} prune={ratio}", file=open("arm.log", "a"))   # proof the setting reached the run
# YOUR command: apply `ratio` however your setup supports it (config file, flag, proxy), then run the task
sys.exit(subprocess.call(["my-agent-task", sys.argv[1], "--prune", ratio]))  # placeholder, not a real tool
```

```
tokenscope compress-experiment plan prune-trial.json
tokenscope compress-experiment run prune-trial.json --confirm-spend
tokenscope compress-experiment report prune-trial
```
