# Experiment design: what TokenScope's experiments can and cannot show

This note records how `tokenscope eval` and `tokenscope compress-experiment` analyse cost, and why. Every number in it
comes from a committed script. Two of them (attribution and the CCE re-analysis) need the pilot's private run files; the
simulation re-runs from the repo alone. Model calls used to produce it: **0**.

## The three things that decide whether a cost result is credible

1. **The cost belongs to the attempt** (attribution).
2. **The arm actually ran its treatment** (exposure).
3. **The interval is honest at the sample sizes people can afford** (paired analysis and power).

A recommendation also says that quality held. Part 4 covers what that takes.

Before 2026-12-21 the harness had a weakness on each one. The 2026-12 CCE on/off pilot (4 real TokenScope engineering
tasks, 3 arms, pinned `claude-sonnet-5-5`, hidden-test acceptance; run files kept outside this repo) shows that
each weakness would have produced a wrong conclusion on real data.

### 1. Attribution: a sign flip on real data

The harness priced every ledger row whose start time fell inside the attempt's window, from every profile. On a working
machine that includes the agent driving the experiment and any other chat open at the time.
`benchmarks/attribution_check.py` re-prices the pilot's 12 attempt windows and compares each one with the pilot's
per-session ground truth:

| Attribution | Exact runs | Mean error | Worst error | Off → on cost ratio |
|---|---|---|---|---|
| Time window (before) | 5/12 | 26% | 134% | 1.35 |
| Scoped: drop sessions that started before the attempt | 9/12 | 12% | 124% | 1.21 |
| Scoped + the arm's own profile (`profiles`) | 12/12 | 0% | 0% | **0.95** (ground truth) |

The profile row works because the pilot's `on` and `onf` runs were sequential in one profile (`cce-ab-on`), so only
one arm wrote to it at a time. Concurrent arms need a profile each.

Time-window attribution would have reported that CCE makes runs 35% more expensive. In fact they were 5% cheaper (not
significant). Scoping is now the default. It removes sessions whose start time, or whose delegation ancestor's start
time, comes before the attempt. It cannot remove sessions that start *during* the attempt; only the profile restriction
handles those. Every eval manifest records `"attribution": "scoped-v1"`. Compress-experiment refuses to pair runs priced
by different methods or over different profile sets (an arm's own `profiles`, else the suite's `config.profiles` as
recorded when the experiment first ran).

### 2. Exposure: the "on" arm never used CCE

In the pilot's `on` arm (CCE available, skill says use it), the agent called CCE **0 times in 4 runs**. Only `onf` (a
forced search) used it, once per run. Without a check, `off` vs `on` is an A/A test labelled as a CCE test. Arms can now
declare an `exposure` marker: tool names and/or terminal command families, expected `present` (the treatment) or
`absent` (a clean control). The report counts, per arm, the attempts that show the marker among tool calls in their
window, scoped like cost: sessions older than the attempt are excluded, and with `profiles` only the arm's profiles
are read. Sessions that start *during* the attempt still count, so give each arm its own profile. A
comparison whose arm or baseline fails the check is never recommended. An `absent` check needs tool evidence (at least
80% of attempts with tool results), so a control is never passed on silence. Run through the real loader on the pilot's
state.db with per-arm profiles, the check gives `off` ok (0/4 with the marker, 4/4 covered), `on` **FAILED** (0/4) and
`onf` ok (4/4). That matches the pilot's own per-run CCE counts exactly.

### 3. Paired analysis and power

Agent cost varies multiplicatively. Tasks differ several-fold in size, and repeats of one task vary by about 30%. The
pilot's σ of ln(cost ratio) per task pair is 0.32-0.34. The analysis unit is therefore the per-task log ratio
ln(arm / base), summarised as a geometric-mean ratio with a Student-t interval (`tokenscope/paired.py`, stdlib only).
The report also gives an exact sign-flip p (no normality assumption; with n tasks it can be no smaller than 2/2ⁿ, so
0.125 at the pilot's 4 tasks: it cannot reject there), the observed σ and the smallest saving the
experiment could detect.

`benchmarks/paired_intervals.py` (seeded, 4000 replicates per cell, 0 model calls) simulates pairs with the pilot's
noise under normal, heavy-tailed (t3) and right-skewed noise, where both arms draw the same noise. It compares 95%
intervals under the null (A/A):

| n tasks | Student-t on log ratio | Bootstrap of log ratio | Bootstrap of additive difference (old) |
|---|---|---|---|
| 4 | 94.9-96.1% | 79.7-80.1% | 79.3-79.6% |
| 12 | 95.1-95.8% | 89.6-91.1% | 89.4-90.3% |
| 30 | 94.5-95.3% | 92.7-93.2% | 92.3-93.0% |

The bootstraps' apparent extra power is that false-claim rate: about 10% two-sided at 12 tasks against 5% nominal. A
compression arm is now recommended only when **both** the additive total and the paired ratio show a saving, so that a
handful of large tasks cannot carry a "saves" verdict alone. Requiring both is an intersection-union rule. Its
false-claim rate cannot exceed that of the t interval; the cost is some power. The simulation also measures the
combined rule (`combined` in the report): under the null its false-claim rate is 1.1-6.5%, never above the t interval's.

**When the treatment changes the noise.** Two more shapes make the log ratio skewed: `arm_loops` (15% of the arm's
runs add an extra tool loop, mean +0.8 in ln cost; the geometric-mean ratio stays 1) and `arm_task` (the arm helps some tasks
and hurts others, plus 1.5x run noise). Coverage under the null, 4000 replicates:

| shape | n tasks | Student-t on log ratio | Bootstrap of log ratio | Bootstrap of additive difference, against the mean-cost ratio |
|---|---|---|---|---|
| arm_loops | 4 | 94.5% | 78.0% | 36.4% |
| arm_loops | 12 | 92.7% | 87.2% | 40.7% |
| arm_loops | 30 | 93.2% | 91.4% | 47.0% |
| arm_task | 4 | 95.2% | 80.3% | 79.2% |
| arm_task | 12 | 94.7% | 90.1% | 89.5% |
| arm_task | 30 | 95.2% | 93.6% | 92.8% |

The t interval holds 92.6-95.2% under lopsided noise (n = 4 to 30), a little under nominal when the arm has occasional
long runs.
It is not exactly nominal under all noise, and this simulation does not show robustness to every skew. The additive
column is not a like-for-like failure. It targets the *mean* cost ratio, a different quantity from the geometric-mean
ratio the t interval estimates. In `arm_loops` the two differ (geometric-mean 1.00, mean 1.42), and the arm's cost has
infinite variance, so a sample mean usually falls below the true mean and the interval misses it.

**The combined rule does not catch this.** Take `arm_loops` with a geometric-mean ratio of 0.8 (most runs are cheaper)
where the occasional long runs push the true *total* up to 1.135 times the base. The combined rule still says `saves`
in 42% of experiments at 12 tasks, 42% at 20 and 38% at 30 (the report's `combined` power, with `true_total_ratio`
1.135 on the row). Every one of those is a false recommendation about total spend. The additive guard does not fix it, because
the heavy tail makes the sample mean under-read. So the experiment's verdict is about the typical task. If the arm can
produce rare very long runs, look at the largest single-run costs by hand before acting on a `recommended`.

**Power, for cost alone.** At σ = 0.32 and 80% power (two-sided 5%), the t interval needs 9 tasks for a 30% saving, 18 for 20%, 33 for 15% and 75
for 10%. A recommendation also needs quality, which takes far more tasks: see [part 4](#4-quality-no-worse-and-both-at-once). For symmetric noise the simulation agrees: at 20 tasks the t test detects a true 20% saving 84-86% of the time. **Lopsided
noise lowers this.** When the arm adds variance (`arm_loops`, `arm_task`), 20 tasks detect a true 20% typical-cost saving only 54-55% of the time (t interval alone) and 30 tasks 65-73%, against
95% for symmetric noise at 30. The combined rule is lower still: 41-42% in `arm_loops` (where the total rises, so these are false recommendations)
and 41% to 53% in `arm_task`, at 20 and 30 tasks. Treat 18 tasks as a floor, not a guarantee, and plan for more when the arm
could add variance. These σ figures
are per task at one run per arm. More runs per task shrink only the run-to-run part of σ, never the task-by-arm part
(an arm that helps some tasks and hurts others). So the plan counts tasks and treats extra blocks as a bonus, not a
substitute. σ itself comes from 4 tasks: its 95% range is about 0.18-1.2. Replace it with your own after the first
run. `compress-experiment plan` prints all this before any quota is spent, and warns when the suite is underpowered
for `target_saving`.

**18 is too few if σ comes from the tasks.** When the arm helps some tasks and hurts others, a 20% saving on the typical
task is a smaller saving in total (15% at σ = 0.34, 5% at σ = 0.58), and a recommendation needs both. With all of σ = 0.34 between tasks, the combined
rule finds a 20% typical saving in 72-76% of simulated experiments at 30 tasks and 82-85% at 40. It finds a 10% one in only half of them at 200 tasks. If
σ is all run noise, two runs per task find the 20% saving at 40 tasks nearly always. The batching pilot could split the two: run noise 0.10 (95% range 0.08-0.14), between tasks 0.25.
So most of its spread was between tasks, but in 5 of 6 tasks the approval guard blocked only one arm, which may explain much of it. Its σ per task was 0.25 at
three runs (0.16-0.61).

**Price robustness.** Weighted units depend on assumed prices. When the token split is known, the report re-runs the
paired analysis at 12 price corners: cache read 0.025-0.1x, cache write 1.25-2x, output 4-5x of input. A verdict that
changes across corners reads `depends on price`. A recommendation needs `saves` at every corner. Token vectors whose
`input_tokens` is smaller than their own cache tokens (a source that reports input without cache) read `unreliable`.

### 4. Quality: "no worse", and both at once

`benchmarks/noninferiority_power.py` (seeded, 0 model calls) asks how many tasks show that an arm loses at most a margin of pass rate. The
cost noise in it is **measured** by the two pilots. Pass rates, and how often two runs of one task disagree, are **assumed** and varied: the pilots saw 0 of 18 and
1 of 4 pairs disagree, which fits almost any rate. Everything else is simulated.

**First, does the rule hold?** The arm is made worse by exactly the margin, so every "non-inferior" is false. It should happen in at most 2.5% of experiments.

| Rule | Claim about these tasks only | Claim about tasks like these |
|---|---|---|
| `interval95`, the verdict until this work | holds: at most 3.5% in any cell (2,000 replicates) | **does not hold**: up to 8.4%, and far more with few tasks |
| Student-t over tasks | not tested | does not hold: up to 8.7% |
| `added_t`: the same with one imaginary lost task added | not tested | does not hold: up to 4.6% (exact) |
| `guarded`: `added_t`, and an exact binomial bound on the share of tasks lost | not tested | holds: at most 2.5% (exact, one run per task), 2.4% in 324 cells (4,000 replicates) |

The old verdict counted *attempts*. If an arm breaks one task in twenty, a suite of 10 tasks misses it 60% of the time, and running those 10 tasks 8 times
gives 80 clean pairs and a false "non-inferior within margin" at 5 points, 60% of the time (exact, no simulation). At 10 points, 10 tasks x 4 runs
give 35%, 18 x 2 give 15% and 36 x 2 give 11%. No rule can keep this at 2.5% with fewer than 72 different tasks at 5 points, 36 at 10 or 23 at 15.
Repeats are what breaks it: with one run per task and at least that many tasks the old rule stayed at 3.2% or less, but then the arm order cannot be balanced.
The imaginary task alone was not enough. When an arm breaks tasks and gains none, an arm that lost exactly the margin passed 4.6% of the time at 95 tasks and 5
points, and 3.7% at 100 (4.0% at 10 points, 3.8% at 15). So `guarded` also takes the exact binomial bound on the share of tasks lost. Gains cancel losses in it,
except the largest one: if one lucky task could hide a broken one, the rate would be up to 2.8%. The exact rates cover every size up to 400 tasks, margins of 5 to 30 points and
up to 5% of tasks gained by chance, with one run per task. With 2 or 4 runs there is only the simulation.

**What it costs.** Mostly tasks where runs rarely disagree. With no task lost, 72 / 36 / 23 tasks still suffice. With one lost, 110 are needed at 5 points instead of 95, and
54 at 10 instead of 48. In the table below, two runs at 95% took 90 / 40 / 30 tasks before and at 90% 180 / 60 / 36. The last row hardly changes.

**Tasks needed for quality**, `guarded`, 80% power, an arm that is truly no worse, 1 / 2 / 4 runs per arm and task:

| Pass rate, runs that disagree | 5 points | 10 points | 15 points |
|---|---|---|---|
| 95%, 2% | 144 / 130 / 102 | 56 / 46 / 46 | 36 / 30 / 30 |
| 90%, 9% | 340 / 210 / 144 | 102 / 72 / 60 | 56 / 46 / 36 |
| 80%, 16% | over 394 / 340 / 180 | 156 / 102 / 66 | 72 / 56 / 46 |
| 80%, 26% | over 394 / over 394 / 266 | 234 / 130 / 86 | 114 / 66 / 46 |

What drives it: halving the margin takes two to four times the tasks, and disagreement comes next. A second run saves tasks but adds runs. An arm that is
truly 2 points worse needs about 1.5 to 1.7 times the tasks at 10 points. The harness needs two runs per arm to balance the order.

**Both conditions**, 20% typical saving, two runs per arm and task, 10 points:

| Tasks (runs) | Disagree 5% | 13% | 26% |
|---|---|---|---|
| 40 (160) | 34% | 28% | 18% |
| 60 (240) | 68% | 55% | 38% |
| 86 (344) | 95% | **84%** | 60% |
| 120 (480) | 98.5% | 94% | 80% |

This takes all of the CCE pilot's σ as between tasks; as run noise it changes the 13% column by at most 6 points. **Quality decides the size**, not cost: at 86 tasks a 20% saving is found 98-99% of the time.
The exception is σ at its cautious end (0.58, the 80% upper limit from 4 tasks): then the total saving is only 5% and no size up to 120 tasks finds both more
than 22% of the time. The simulation leaves out the price corners, which can only lower these figures. At 5 points, 120 tasks reach both at most 62% of the time, even with 5% disagreement.

**The old rule could not support "no worse on tasks like these" at a size people can afford**, because repeating the same
tasks does not lower its error, and at 160 tasks it was still up to 5.5%. For "no worse on these tasks" it could: 60 tasks x 2 runs reached both conditions 81% of the time in the middle case.
`compress-experiment report` now applies `guarded`, so its `non-inferior` verdict is the claim about tasks like these. The
protocols built on this are in [experiment-protocols.md](experiment-protocols.md).

## What the pilot says about CCE (reanalysis, `benchmarks/cce_pilot_reanalysis.py`)

| Comparison | Exposure | Cost ratio (95% t) | Sign-flip p | Quality (hidden tests) |
|---|---|---|---|---|
| off → on | **0/4** on-runs used CCE | 0.95 (0.56-1.62) | 0.88 | 1 arm-only pass, 0 base-only |
| off → onf | 4/4 | 0.87 (0.51-1.48) | 0.75 | no discordance |
| on → onf | 4/4 | 0.92 (0.53-1.58) | 0.63 | 0 arm-only, 1 base-only |

All three read **no detectable difference**. With 4 tasks the smallest detectable saving at the observed σ (0.33-0.34) is 49-50%
(47% at the default σ of 0.32). At σ = 0.32, a 20% effect needs 18 tasks and 10% needs 75. These are feasibility results, not evidence about CCE. The pilot's own note
says the same.

## Limits that remain

- **Exposure is a marker, not proof of mechanism.** A CCE call shows the tool ran, not that its output shaped the work.
  It is captured during each attempt and checked per arm and task type.
- **Cache state carries across arms.** Order-balanced blocks and `cooldown_s` reduce this but do not remove it.
- **σ = 0.32 comes from 4 tasks on one machine and model.** Replace `sigma_prior` with your own A/A or pilot σ.
- **Weighted units are a proxy.** They are not provider billing or subscription quota. Price corners bound the proxy;
  they do not turn it into a bill.
- **The quality verdict speaks for tasks like the ones run** (part 4) only as far as they are a fair sample of such tasks. Tasks
  that share one idea count as one.
- **Pass/fail is binary.** Partial credit (for example, 1 of 10 fail-to-pass tests) is not used yet.

## Reproduce

```bash
uv run python benchmarks/paired_intervals.py --reps 4000 --out benchmarks/reports/paired-intervals.json   # ~25 min
python benchmarks/noninferiority_power.py --out benchmarks/reports/noninferiority-power.json   # ~20 CPU-minutes, 4 min on 6 cores
uv run python benchmarks/attribution_check.py <hermes home> <cce_ab/data/runs> --out benchmarks/reports/attribution-check.json
uv run python benchmarks/cce_pilot_reanalysis.py <cce_ab/data/runs> --out benchmarks/reports/cce-pilot-reanalysis.json
```

The two pilot scripts need the pilot's run files and, for attribution, the ledgers and state.db of the home it ran on. The
committed reports hold the outputs. They contain token counts, run ids and timestamps, with no prompts, paths or content.
