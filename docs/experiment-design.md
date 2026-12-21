# Experiment design: what TokenScope's experiments can and cannot show

This note records how `tokenscope eval` and `tokenscope compress-experiment` analyse cost, and why. Every number in it
comes from a committed script. Two of them (attribution and the CCE re-analysis) need the pilot's private run files; the
simulation re-runs from the repo alone. Model calls used to produce it: **0**.

## The three things that decide whether a cost result is credible

1. **The cost belongs to the attempt** (attribution).
2. **The arm actually ran its treatment** (exposure).
3. **The interval is honest at the sample sizes people can afford** (paired analysis and power).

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

**Power.** At σ = 0.32 and 80% power (two-sided 5%), a 30% saving needs 9 tasks, 20% needs 18, 15% needs 33 and 10%
needs 75. For symmetric noise the simulation agrees: at 20 tasks the t test detects a true 20% saving 84-86% of the time. **Lopsided
noise lowers this.** When the arm adds variance (`arm_loops`, `arm_task`), 20 tasks detect a true 20% typical-cost saving only 54-55% of the time (t interval alone) and 30 tasks 65-73%, against
95% for symmetric noise at 30. The combined rule is lower still: 41-42% in `arm_loops` (where the total rises, so these are false recommendations)
and 41% to 53% in `arm_task`, at 20 and 30 tasks. Treat 18 tasks as a floor, not a guarantee, and plan for more when the arm
could add variance. These σ figures
are per task at one run per arm. More runs per task shrink only the run-to-run part of σ, never the task-by-arm part
(an arm that helps some tasks and hurts others). So the plan counts tasks and treats extra blocks as a bonus, not a
substitute. σ itself comes from 4 tasks: its 95% range is about 0.18-1.2. Replace it with your own after the first
run. `compress-experiment plan` prints all this before any quota is spent, and warns when the suite is underpowered
for `target_saving`.

**Price robustness.** Weighted units depend on assumed prices. When the token split is known, the report re-runs the
paired analysis at 12 price corners: cache read 0.025-0.1x, cache write 1.25-2x, output 4-5x of input. A verdict that
changes across corners reads `depends on price`. A recommendation needs `saves` at every corner. Token vectors whose
`input_tokens` is smaller than their own cache tokens (a source that reports input without cache) read `unreliable`.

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
  It is counted per arm, not per arm and task type, and recomputed from the live state.db at report time. If Hermes
  prunes old messages, a later report can differ.
- **Cache state carries across arms.** Order-balanced blocks and `cooldown_s` reduce this but do not remove it.
- **σ = 0.32 comes from 4 tasks on one machine and model.** Replace `sigma_prior` with your own A/A or pilot σ.
- **Weighted units are a proxy.** They are not provider billing or subscription quota. Price corners bound the proxy;
  they do not turn it into a bill.
- **Pass/fail is binary.** Partial credit (for example, 1 of 10 fail-to-pass tests) is not used yet.

## Reproduce

```bash
uv run python benchmarks/paired_intervals.py --reps 4000 --out benchmarks/reports/paired-intervals.json   # ~25 min
uv run python benchmarks/attribution_check.py <hermes home> <cce_ab/data/runs> --out benchmarks/reports/attribution-check.json
uv run python benchmarks/cce_pilot_reanalysis.py <cce_ab/data/runs> --out benchmarks/reports/cce-pilot-reanalysis.json
```

The last two need the pilot's run files and, for attribution, the ledgers and state.db of the home it ran on. The
committed reports hold the outputs. They contain token counts, run ids and timestamps, with no prompts, paths or content.
