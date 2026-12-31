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
    {"label": "prune-50", "env": {"MY_WRAPPER_PRUNE": "0.5"}, "kind": "prune",
     "exposure": {"tools": ["prune_context"], "expect": "present"}}
  ],
  "blocks": 3,
  "task_types": {"fix-parser": "code", "summarise-doc": "writing"},
  "margin": 0.05,
  "cooldown_s": 0,
  "sigma_prior": 0.32,
  "target_saving": 0.2
}
```

Strict: unknown keys, duplicate keys, `NaN`, files over 1 MiB and bad values are refused (exit 3) before anything runs.
`experiment` and arm labels are letters, digits, `_` and `-`. 2-6 arms; `baseline` must be one of them; `kind` is
`prune`, `summarise`, `compress`, `batch` or `other`. `suite` is relative to the experiment file, no `..`, no absolute path. Arm
`env` is merged over the suite's `config.env` with the same checks as eval (NUL, names differing only by case);
`TOKENSCOPE_ARM` is always set, cannot be overridden, and takes part in the case-clash check (a suite `config.env`
naming it in any case is refused). Every suite task needs an entry in `task_types`; a task
without one is grouped as `untyped` with a warning. `blocks` (default twice the number of arms) is how many times the whole suite runs per arm; `plan` and `run` warn when it is
not a multiple of the number of arms (the arm order is then not fully balanced);
`margin` (default 0.05) is the non-inferiority margin on pass rate; `cooldown_s` sleeps between arm-blocks, also when a stopped experiment goes on: then what is
left of it since the last finished attempt.

Optional, for cost power and treatment checks (see [experiment design](experiment-design.md)):

- `sigma_prior` (default 0.32): the spread (σ) of ln(arm cost / baseline cost) per task. The default was measured in the
  2026-12 CCE pilot with 4 tasks. Replace it with the `sd_log_ratio` from your own report as soon as you have one.
- `target_saving` (default 0.2): the smallest cost saving worth finding. `plan` uses it to say whether the suite is large
  enough.
- Arm `exposure`: `{"tools": [...], "families": [...], "expect": "present" | "absent"}`. Tool names and terminal command
  families (`cce`, `git`, ...) whose presence in an attempt's time window shows that the arm's treatment actually happened
  (`present`), or that a control stayed clean (`absent`).
- `conditions`, `model`, `agent_version`, `max_fault_share`: what the runs have to show before the experiment says anything about an
  arm ([below](#conditions)).

## Conditions

```json
"model": "claude-sonnet-5-6",
"agent_version": {"cmd": ["claude", "--version"], "expect": "same"},
"max_fault_share": 0.03,
"conditions": [
  {"arm": "focused", "measure": "first_prompt_tokens", "per": "pair", "below_baseline_by": 1},
  {"arm": "focused", "measure": "first_prompt_tokens", "per": "average", "below_baseline_by": 7500}
]
```

All of them are optional. The values come from the eval manifests, for every scheduled attempt that calls a model.

| Key of a condition | Value |
|---|---|
| `arm` | the arm it is about; the baseline only with `at_least` or `at_most` |
| `measure` | `first_prompt_tokens`, `calls` or `compressions` (Hermes only; unknown for other agents) |
| `per` | `pair` (each attempt against its partner in the baseline), `attempt`, or `average` |
| the bound, one of | `below_baseline_by` (a number) or `below_baseline_share` (0.3 is 30% fewer), for `pair` and `average`; `at_least` or `at_most`, for `attempt` and `average` |
| `share` | how many of the pairs or attempts have to meet it; 1, the default, is every one |

- `model`: the model id of every recorded call, or `"same"` for one model whichever it is. `[1m]` at the end makes no difference.
- `agent_version`: `cmd` is run before every attempt that calls a model, in the suite's folder, and the first line it prints is recorded. `expect` is
  that line, or `"same"`. A command that fails is tried three times. `run` starts nothing when the version cannot be read or is not the one
  declared or started with.
- `max_fault_share`: the most attempts that a machine or provider fault may have stopped before the agent's first answer: the command could not start,
  or failed without one answered call ([`fault`](eval.md#cost-per-attempt)). A fault after the first answer counts as failed work.

Each is judged over all attempts, and a condition on an arm per task type too:

- **met**, **failed**, or **unknown** when a value is missing: a size that was not recorded, calls that were lost, a run that is not
  there. Known values that already fail it make it failed.
- Only `met` can lead to a recommendation. Otherwise the report begins with `no result about the treatment` and why, recommends
  nothing for that arm and task type, and exits 4 (`no_result`, `conditions` and `conditions_not_met` in JSON). A condition on the
  baseline, a model, a version or the faults speaks for every arm.
- `run` judges them between arm-blocks too: the last three after every one, a condition on an arm when all arms have run the
  block. When no arm can be recommended any more, it does not start the remaining runs and exits 4. A share is counted against the whole
  experiment, and an average has to miss its bound by more than its spread, so a near miss goes on. The look reads what is
  declared here, never whether an attempt passed or what it cost.
- `plan` prints them. They are part of the file, so they cannot change after the first run without `--restart`.

A file without any of these works as before.

## Plan

`compress-experiment plan FILE` prints, per block, the arm order (block *b* rotates the arm list by *b*, so two arms
alternate AB, BA, AB), the total attempts and how many are LLM attempts (tasks not declaring `"llm": false`). It runs
nothing and states that running spends model quota. It also prints how many *different* tasks each task type needs before
a result can show non-inferiority at the configured margin (72 at the default 0.05, 36 at 0.10, 23 at 0.15) and the paired
attempts per arm that go with them. That is the floor for a run with no lost pass; losses need more
([sizes](experiment-design.md#4-quality-no-worse-and-both-at-once)). Repeats cannot replace tasks.

It also prints **cost power**: the smallest cost saving the suite can detect with 80% power at `sigma_prior`, and how
many tasks `target_saving` needs. When the suite has fewer tasks than that, `plan` warns that it is underpowered.
`sigma_prior` is the spread of the per-task log ratio *at your number of blocks*: take it from a report run with the
same blocks. More runs per task shrink only the run-to-run part of that spread, never the part where the arm helps some
tasks more than others. The plan therefore counts tasks, and shows the optimistic figure (all spread is run noise) on a
second line. `plan` also warns when no
treatment arm declares `exposure`.

## Run

```
tokenscope compress-experiment run FILE [--confirm-spend] [--restart --force] [--show-output] [--home H]
```

Refuses (exit 3) unless `--confirm-spend` when any task is an LLM task. Each arm-block is one eval run
(`<experiment>.<arm>.b<n>`, label = arm) executed in-process. The experiment manifest
`<home>/tokenscope/compress/<experiment>.json` holds the experiment file sha256, the suite sha256, the schedule, run ids
and a status per run, and env **keys with the sha256 of each value** (as eval does; unsalted, so keep secrets out).
Never stored: prompts, responses, child output, env values.

**Resumable:** re-running skips an arm-block only when its eval manifest exists **and** matches: same suite hash, label
equal to the arm, and the same env keys and value hashes (suite `config.env` + arm `env` + `TOKENSCOPE_ARM`). A mismatch
(for example an arm `env` edited after a run) exits 3 and is never reported as complete. `run` also starts nothing when the finished
runs were priced under other [rules](measurement.md#stored-results) than this version of TokenScope has: finish an experiment with the version
it began with. If the experiment manifest is
missing but eval manifests for its run ids exist, `run` refuses unless `--force`. Skips are announced. An arm-block that crashed after
recording outcomes but before its manifest is refused loudly (`already exists`), never double counted. Changing the
experiment file blocks a plain resume. `--restart` refuses when manifests exist unless `--force`; with `--force` it starts a
new generation of run ids (skipping any id that already owns recorded outcomes) (`...b<n>.r<k>`), keeping the old eval runs.

**One copy at a time:** while an experiment runs, a second `run` of it in the same home exits 3 before any attempt and names the process that
runs it. The running process holds a lock on `<experiment>.lock` beside the manifest. The system drops it when that process ends, also when it
is killed; the file stays and may be ignored. An attempt that was under way when the process was killed can go on for a while: let it end
before you start again. `list` and `report` work while the experiment runs. Other experiments are not held back.

## Report

`compress-experiment report ID [--resamples 2000] [--seed 0] [--json]`. Per arm and task type: attempts, pass rate
(Wilson 95%), cost per attempt (known attempts only, unknown counted), cost per verified success (**undefined** when
there are zero passes). `models` lists the models seen, and `per_attempt` holds the means of calls, tokens, wall time, the part of it the check took (`check_s`),
first and largest prompt and recorded compressions; `null` when an attempt did not record one. `cost_per_attempt_bounds` and `cost_per_success_bounds` cover every attempt; the text shows the
range when a cost is not complete. For each non-baseline arm and task type:

- Attempts are **paired** by (block, task, attempt). Discordant counts (arm-only pass, baseline-only pass) are shown.
- Quality difference = arm pass rate - baseline pass rate over the pairs. Its 95% interval (`interval95`) is the **hull**
  (the wider of each end) of a seeded bootstrap that resamples *tasks* (all of a task's pairs together) and the Newcombe
  (1998, method 10) interval for a paired difference of proportions computed from the discordant counts. **It is an interval
  for these tasks.** With few tasks and many repeats it is too narrow for tasks like them.
- **Quality bound** (`quality_bound`), which decides "no worse". The lower of two 95% bounds: a Student-t interval over the
  per-task differences in pass rate, with one added task in which the arm loses everything, and the exact binomial bound on the
  share of tasks lost, where gains cancel losses except the largest gain. An arm that is worse by exactly the margin passes at most
  2.5% of the time. It speaks for tasks like the ones run.
  It also takes at least `tasks_for_quality` different tasks, ln(0.025) / ln(1 - margin), rounded up. Repeating the same
  tasks does not help: an arm that breaks one task in twenty stayed inside a 5-point `interval95` on 10 tasks x 8 runs 60%
  of the time ([why](experiment-design.md#4-quality-no-worse-and-both-at-once)).
- Cost change = mean paired difference in weighted units over pairs where both attempts have known cost, with a seeded
  bootstrap over tasks. Unknown cost is never 0. The report shows known pairs/total pairs and known tasks/total tasks;
  with no known pair, cost change is absent.
- **Cost ratio** (`cost_ratio`). The task is the unit. For each task, the log of (sum of arm units / sum of baseline
  units) over its known-cost pairs. These are summarised as a geometric-mean ratio with a Student-t 95% interval, an exact
  sign-flip p, and the observed `sd_log_ratio`. The verdict is `saves`, `costs more` or `no detectable difference`. The
  report also gives `detectable_saving` (the smallest saving this many tasks could detect) and `tasks_needed` for
  `target_saving`. When attempts carry the token split, `price_corners` repeats the analysis at 12 price assumptions
  (cache read 0.025-0.1x, cache write 1.25-2x, output 4-5x of input). It reads `depends on price` when the verdict changes
  across them. Why a ratio and not the cost change above: agent cost varies multiplicatively between runs, and
  `benchmarks/paired_intervals.py` shows that the additive bootstrap under-covers at small n.
- **Exposure** (`exposure`, per arm that declares one): how many of the arm's attempts show the marker in their own
  tool results (`with_marker`), and how many have any tool results at all (`covered`). Results are scoped like cost,
  and with arm `profiles` only those profiles are read. Attempts of tasks declared `llm: false` are not counted (they never call a model). `present` passes at 80% or more. `absent` needs evidence, not
  silence: at least 80% covered and at most 20% with the marker. `exposure_by_task_type` gives the same counts and
  threshold check for each declared arm and task type. A comparison where the arm or baseline fails either the overall
  or the task-type check lists that arm in `exposure_failed` and is **never recommended**; exposure in one type cannot
  supply evidence for another. A type with no eligible attempts fails its check. Family names are checked against the known
  families at load time, so a misspelt `absent` marker cannot pass vacuously. Exposure is captured immediately after each LLM attempt in
  its eval manifest (only marker/coverage booleans and a declaration hash, never tool rows or content). The report does
  not read live tool history for exposure, so pruning it or resuming a completed run cannot change the result. An unreadable existing
  history (including session metadata) makes the observation unknown, not absent. Older or invalid observations report
  `missing_evidence`, unknown counts and a failed exposure check; a plain resume refuses before running any pending child.
  Use `--restart --force` to capture fresh evidence. A concurrent session starting inside an attempt can still supply a marker;
  give each arm its own profile.
- Runs priced by an older attribution method (eval manifests without `"attribution": "scoped-v1"`), or over a different
  profile set from the arm's `profiles` (else the suite's `config.profiles` at the first run), are listed under invalid runs. They are not paired, because that would mix
  methods across arms. `run` refuses to resume over them; use `--restart --force`.
- **One set of prices.** If the multipliers in `limits.json` changed between the runs, for example before you resumed, every run is priced again with
  one set, and a `pricing:` line says so. Runs made under other weights, thresholds, measurement rules or reader versions, or older runs whose
  tokens do not show their price, leave the cost without a direction (`priced_differently`) and nothing is recommended; quality is judged all the same
  ([stored results](measurement.md#stored-results)).
- Runs whose eval manifest is missing, or whose suite hash, label or environment (the arm's stored env hashes and the `TOKENSCOPE_ARM` hash) differs from the
  experiment manifest, are listed (`missing_runs`, `invalid_runs`) and left out. The per-arm cells include attempts left unpaired by that, and the
  text report says so.
- **Every scheduled pair counts.** `unpaired_attempts` is the number of scheduled pairs of a comparison that are not
  there, because a run of the arm or the baseline is missing, invalid or lost an attempt. They may have been the ones
  against the result, so with one of them the figures describe the other pairs only: the quality verdict and the cost
  ratio verdict are `inconclusive` (or `too little data`), in both directions, and the
  arm is **never recommended**. A run of a third arm is in no pair of the comparison and does not affect it. `run` again
  fills in runs that never started; runs that are invalid, or recorded outcomes and then lost their manifest, need
  `--restart --force`.

**Verdicts:** `quality cost detected` when the upper end of `interval95` is below 0; otherwise `non-inferior within
margin` when the type has at least `tasks_for_quality` tasks and `quality_bound` is at least `-margin`; otherwise, with
a scheduled pair missing, or when no attempt passed in either arm (an arm cannot do worse than that), `inconclusive`. Fewer than 10 paired tasks or fewer than 30 paired attempts: `too little
data`. **Recommendation, per task type only:** an arm is recommended for a type when it is non-inferior, the upper
bound of its cost change is below 0, its cost ratio verdict is `saves` (the typical task is cheaper too, not only the
total), the ratio also says `saves` at every price corner when the token split is known (`depends on price` and `unreliable` do
not qualify), *and* every scheduled pair is there and the cost of every paired attempt is known, over at least 10 tasks, **and** both arms were recorded by the
same kind of source, **and** no declared exposure check failed overall or for this task type, **and** every declared condition on it is met. A pair of unknown cost may have been the dear one, so one of
them makes the cost ratio verdict `inconclusive` (`unknown_pairs`). An attempt with use that its source counted and
[stored no call for](measurement.md#calls-that-were-never-recorded) has an unknown cost too, however small the gap (`capture_gap_attempts`). Otherwise `no recommendation for <type>`. There is never a global recommendation
across types. With several eligible arms the one with the lowest cost ratio is named and all are listed.

`--resamples` must be 100-100000 (exit 3 otherwise). A malformed manifest exits 3. `--json` has `schema: tokenscope.compress.v1`. Report exits 0 for a readable experiment, 4 when a declared condition is not met, 3 for bad input.
`list` shows experiments with status and completed arm-blocks.

## What it cannot tell you

- **The setting took effect**, unless you declare `exposure` or `conditions`. Even then they check a marker (a tool or command
  family, or a measured value), not the internal setting; make the wrapper log it too. The 2026-12 CCE pilot shows why this matters: its "on"
  arm never called CCE in any of its 4 runs, so it was an A/A comparison by accident.
- **Cache effects.** Cache state differs across arms (cold vs warm); order balancing and `cooldown_s` reduce but do not
  remove it, and cost differences may partly be cache differences.
- **Cost attribution** is by time window, minus sessions that started before the attempt (see [eval](eval.md)). Give
  each arm its own Hermes profile and name it in the arm's `"profiles": ["cce-off"]`. On the 2026-12 CCE pilot,
  time-window attribution without that turned a 5% saving into a reported 35% increase.
- **Model drift.** Pin the model version for the whole experiment, and declare `model`. A pair whose attempts have no model in common is counted in
  `other_models`, and with any such pair the arm is not recommended. Kind `other` is exempt: there the model may be what you compare.
- **Causality, other task types, other models.** A non-inferior verdict speaks for tasks like the ones run, only if they
  are a fair sample of them; at one margin it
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
