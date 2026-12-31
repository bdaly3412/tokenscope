# Protocols: batching, compression, focused agents

Three experiments, fixed before any data: [#144](https://github.com/bdaly3412/tokenscope/issues/144) batching,
[#145](https://github.com/bdaly3412/tokenscope/issues/145) context compression and
[#146](https://github.com/bdaly3412/tokenscope/issues/146) focused against broad agents. **None has been run. Every run spends model
quota and needs the owner's approval.** #146 was amended before its comparison (below). Where the sizes come from: [experiment design](experiment-design.md#4-quality-no-worse-and-both-at-once).

**Decide** marks a choice for the owner, with a recommendation. Once the first run of an experiment starts, its protocol does not
change; a correction is a new experiment with a new name.

## Summary

| | #146 focused | #144 batching | #145 compression |
|---|---|---|---|
| Worth running at full size? | **Yes, first** | **Not yet.** Run the 48-run gate; the last pilot changed nothing | **Not yet.** Check recorded sessions first (0 runs); each run is long |
| Before it | calibration, 40 runs, shared by all three | calibration and the gate | calibration on long tasks, a break-even check |
| Full size | 86 tasks x 2 arms x 2 runs = **344 runs** | 344 runs | 344 runs |
| Input tokens, if tasks are as small as the pilot's | about 11 million, 85% cache reads, plus the broad arm's extra prefix | about 11 million | does not apply: about 1,100 million, assumed below |

Token figures use the batching pilot's **measured** mean per run: 33,000 input tokens (28,000 cache reads, 4,700 cache writes), 840
output tokens, 13,200 weighted units, 22 seconds. The CCE pilot's real engineering tasks took 174,000 weighted units and 17 calls per run,
13 times as much: 344 such runs are about 60 million units instead of 4.5 million.

## Rules for all three

**Claim.** "On tasks like these, the arm is no worse by more than the margin, *and* cheaper." Both must be shown, each at 2.5%
one-sided, so the pair needs no further correction. Anything else is reported as not shown.

**Decide: what the claim is about.** *Tasks like these* needs at least 36 different tasks at a 10-point margin, 86 in practice. *These
tasks only* is cheaper (60 tasks x 2 runs, 240 runs) and the shipped verdict is valid for it, but the result says nothing about the next task.
Recommended: tasks like these.

**Decide: margin.** Recommended: **10 points** of pass rate. At a pass rate of 85% and a 20% saving per attempt, accepted tasks stop
being cheaper once the arm loses 17 points (20% of 85). 10 points keeps 41% of that room. It is still a real loss, 1 task in 10, and a
failed task also costs a person's time, which nothing here records. 5 points is a better promise and needs about 266 tasks, 1,064 runs.
15 points needs 50 tasks, 200 runs, and leaves almost no room.

**Decide: smallest saving worth finding.** Recommended: 20% for the typical task (`target_saving` 0.2).

**Tasks.** 86 different tasks of **one task type**, because verdicts are per type.

- The grader is a script fixed before the first run. The agent never sees it. It makes no model calls, because calls made
  during the check are charged to the attempt.
- Before any run, each grader rejects the untouched task, a plausible wrong answer and an edited test, and accepts two different right answers.
- The work is not a repeat of one template with other names. Tasks that share one idea count as one task.
- Neither arm is ruled out by design: every task can be done with the tools of both arms.

**Calibration (40 runs, shared).** 20 of the tasks, twice each, baseline arm only. It gives the pass rate, how often two runs
disagree and the run-to-run cost spread, none of which is known today. These runs are never part of a comparison. Then fix the size:

| Two runs of one task disagree | Tasks | Runs |
|---|---|---|
| up to 5% | 66 | 264 |
| up to 13% (planned) | 86 | 344 |
| up to 26% | 130 | 520 |
| more | stop: the tasks are too unsteady | |

20 pairs measure this roughly (3 disagreements in 20 are compatible with 5% to 36%), so when in doubt take the next row. If the baseline
passes more than 95%, the tasks are too easy to show harm: replace them first.

**Decide: model and agent.** One pinned model and one agent version, for calibration and all arms. Recommended: the model used for this kind of
work every day. The agent is a trade-off, because the result only speaks for the agent it ran on:

- *The agent used every day* gives an answer that applies to that work. If that is Claude Code or Codex, failed calls and compressions are not
  recorded here (`failed_calls` misses them and `compressions` is `null`), so that part of the evidence has to be added or left unknown first.
- *Hermes* records both, but the result then speaks for Hermes. The arms of #145 and the `profiles` below are written for it and need
  another form elsewhere.

**Order and cache.** `blocks: 2`, so arm order is AB then BA; `repeats: 1`. `cooldown_s: 600` lets a five-minute cache expire between
arm-blocks, so each starts cold and is warm inside. One run at a time, each arm in its own profile (`profiles`, Hermes) or configuration, nothing else running in them.

**Primary outcomes.**

1. *Quality*: per task, the arm's pass rate minus the baseline's. The `guarded` rule: the lower end of a Student-t interval over tasks
   with one added task in which the arm loses everything, and the exact binomial bound on the share of tasks lost, must both be within
   the margin. The second was added on 2026-12-31, before any comparison run. Computed by `quality_bound()` in `compressexp.py` and applied by the report's `non-inferior` verdict (`quality_bound` in JSON).
2. *Cost*: `cost_ratio` and `cost_change` of `compress-experiment report`, weighted units per attempt, failed attempts included. Both must be
   below no change, and the ratio at every price corner.

**Also reported, without a verdict:** weighted units per accepted task per arm, fresh input, cache reads, cache writes, output, calls, failed calls,
wall time without the check, prompt sizes, compressions, models, exposure.

**Exclusions.** None after the fact. A failed, timed-out or refused run counts as a failure and its cost counts. An attempt of unknown cost
leaves the cost result open, as the report already does. Only a fault that hit the machine or the provider, and stopped the agent before its first
answer, allows a rerun. Decide it without looking at pass or fail, rerun the block in **both** arms, and list it.

**Stop rules.**

- Stop if attempts used another model, if more than 3% of runs hit such a fault, or if a grader proves wrong. The experiment is then void.
  The first two are declared in the experiment file (`model`, `max_fault_share`) and judged after every arm-block. A wrong grader is found by hand.
- One look, after block 1 (172 runs): stop for harm if the arm has passed at least 9 fewer tasks than the baseline (10 points). With no harm this
  happens in about 0.5% of simulated experiments; with a true 10-point loss in about half (`early_stop` in the report).
- No early stop for success, no added tasks and no second analysis.

**What each result means.**

| Quality | Cost | Conclusion |
|---|---|---|
| no worse | cheaper | adopt for this task type, model and agent |
| no worse | not shown | null result: a 20% typical saving would have been found about 99% of the time, a 10% one only 28%, if the CCE pilot's spread holds and comes from the tasks |
| not shown | cheaper | do not adopt. "Not shown" is not "worse": report the interval |
| worse (interval below 0) | any | do not adopt; report cost per accepted task |
| both arms pass nearly everything | any | "no loss seen on tasks this easy", not "quality is unharmed" |

If the exposure check fails, there is no result about the treatment, whatever the figures say. The report applies this to every
[declared condition](compress-experiment.md#conditions): one that fails, or cannot be judged, means no result and no recommendation.

## #146 Focused against broad agents

**Question.** Does loading fewer tools, skills and instructions give comparable outcomes with lower total use? This varies what is *loaded*,
not who does the work. Handing a task to a separate agent is the other axis in [counterfactual-design.md](counterfactual-design.md) and is not tested here.

**Arms.** `broad` (baseline): the normal full profile. `focused`: the same model, prompt and task, with only the tools, skills and instructions this task
type needs, chosen once for the type and not per task.

**Exposure.** `first_prompt_tokens` in the eval manifests: in every pair the focused arm's first prompt is smaller, and by at least 7,500 tokens
on average. Both are `conditions` in its [experiment file](../benchmarks/focused/experiment.json), with one model, one agent version and the 3% limit on faults. For information: which left-out tools the broad arm really called.

**Why 7,500.** Arithmetic, not a measurement: with everything read from cache, an extra prefix costs 0.1 units per token and call. For runs of the
batching pilot's size (13,200 units, 4.4 calls), about 7,500 extra tokens make the focused arm 20% cheaper if it behaves the same. For
the CCE pilot's size it takes about 26,000. **Measure both profiles' first prompt before asking for quota**; below this the saving cannot reach 20%.

**Size.** 86 tasks, 344 runs. At the planned disagreement and the CCE pilot's cost spread, both conditions are met 84% of the time if the arm is truly
harmless and 20% cheaper. If tasks are as unsteady as 26%, 60%.

**Tokens.** About 11 million input and 0.3 million output on small tasks. Each extra 10,000 tokens of broad prefix adds about 7.6 million cache reads.

**Worth running: yes.** The cost side is nearly arithmetic, so the open question is quality, which is what this size answers.

**Fixed on 2026-12-30, before any run** (the recommendations above; the owner approved starting #146):

| Choice | Value |
|---|---|
| Claim | tasks like these |
| Margin, smallest saving | 10 points, 20% |
| Agent, model | Claude Code, `claude-sonnet-5-6`; the version of the first calibration run |
| `broad` | the owner's normal setup |
| `focused` | `--tools Read,Edit,Write,Bash,Glob,Grep --strict-mcp-config --disable-slash-commands` |

The calibration tasks, graders and command are in [benchmarks/focused](../benchmarks/focused/README.md). Claude Code records no failed calls
in transcripts, so they are not in the cost.

### Amendment, 2026-12-31, before any comparison run

The calibration passed 40 of 40 runs. Six harder multi-file tasks then passed 12 of 12, at 80,959 weighted units and 6.5 calls a run
against 47,249 and 4.3. None of these runs is part of the comparison. The owner chose a smaller experiment with a narrower claim
instead of much larger tasks. Where this differs from the text above, this applies:

| Choice | Value |
|---|---|
| Claim | on **small Python bug fixes that the model nearly always solves**, `focused` is no worse by 10 points and cheaper |
| Tasks | 36: the 20 calibration tasks, five of the six screened (`refunds` shares its idea with `allocate`) and 11 more |
| Size | 36 tasks x 2 arms x 2 blocks = **144 runs**; the replacement rule for a baseline above 95% is dropped |
| Verdicts | the report of `compress-experiment` (its quality rule is now the `guarded` rule) and its cost verdicts |
| Early stop | none |
| Exposure | every pair: the focused first prompt is smaller, by 7,500 tokens on average (`conditions` in `experiment.json`; without it the report gives no result and recommends nothing) |
| Agent version | the one installed when the first comparison run starts, the same for every run (`agent_version` in `experiment.json`) |
| Faults | more than 3% of the 144 runs (5 or more) stop it (`max_fault_share` in `experiment.json`) |

The conditions, the model, the agent version and the fault limit were added to `experiment.json` on 2026-12-31, **before any comparison
run was made**, so the file's hash changed before it fixed anything. They are also judged between arm-blocks, never from passes or cost:
model, version and faults after every 36 runs, the first prompts after 72. If they cannot be met any more, for example because the
focused arm did not load less, the remaining runs are not started.

Even one fault leaves the cost and the first prompt of its run unknown, so nothing can be recommended then. A single run cannot be
repeated; `--restart` runs all 144 again.

It does **not** show that quality holds on harder work: large codebases, long tasks, or tasks that need skills or connected tools.
36 is the smallest number that can show "no worse" at this margin, and only if `focused` loses no attempt that `broad` passed. One
lost attempt more leaves quality not shown.

## #144 Tool batching

**Question.** Does batching equivalent tool operations reduce cumulative context exposure without reducing quality?

**What the pilot showed.** Asking for batching took 80 calls to 78. In the one task where calls halved, cost fell 10%. On such small tasks a
removed call saves about 635 units of 13,200, so a 20% saving would need 4 of 4.4 calls gone. **On those tasks a full run could not succeed.**

**Arms.** **Decide:** `sequential` (baseline: "one tool call per turn") against `batch` ("combine independent steps"). Recommended,
because it creates a real difference in calls. It answers whether batching *works*, not whether asking for it helps a normal agent; the pilot tested
the second. Both arms run where the approval guard does not refuse inline scripts; otherwise the guard is part of the treatment, as in the pilot.

**Tasks.** Independent steps known from the start, at least 10 calls in the baseline arm, and a prompt large enough to matter. Not the pilot's tasks.

**Gate first (48 runs).** 12 tasks x 2 arms x 2 runs, `"kind": "batch"`. Look only at calls per attempt and refused commands. Go on only if the batch arm
makes at least 30% fewer calls on average, fewer in at least 10 of 12 tasks, and no more refused commands. Gate runs are not reused.

**Exposure.** The same 30% in the full run. The report's own `batched` check passes on any drop, however small, so the experiment file,
which is written with the tasks, declares:

```json
{
  "conditions": [{"arm": "batch", "measure": "calls", "per": "average", "below_baseline_share": 0.3}],
  "model": "same",
  "agent_version": {"cmd": ["hermes", "--version"], "expect": "same"},
  "max_fault_share": 0.03
}
```

Not enforced, so applied by hand at the gate: fewer calls in at least 10 of 12 tasks, and no more refused commands. Conditions are
judged per pair or on average, not per task, and refused commands are not recorded.

**Size and tokens.** 344 runs. On tasks of the pilot's size 11 million input tokens, but tasks with 10 or more calls will use several times that; take the
figure from the gate. If the gate suggests a saving near 10% and not 20%, do not run: 200 tasks would find it only half the time if the spread is between tasks.

**Worth running: the gate, yes; the rest only if it passes.** A failed gate is a publishable null: asking does not change behaviour.

## #145 Context compression

**Question.** Does compression reduce total use per successful task after counting the compression itself and the rebuilt cache?

**Arms.** `off` (baseline): no compression below the model's limit. `on`: Hermes `compression.threshold_tokens` at one fixed value. **Decide** the
value; recommended: half the median prompt size at which the baseline tasks end. The two settings live in two profiles.

**Exposure.** `compressions` in the eval manifests: at least 1 in 80% of `on` attempts and 0 in every `off` attempt. The report
shows the average; per-attempt counts are in the manifests. Compression calls are ledger rows, so their cost is already in the attempt.
The experiment file, which is written with the tasks, declares:

```json
{
  "conditions": [
    {"arm": "on", "measure": "compressions", "per": "attempt", "at_least": 1, "share": 0.8},
    {"arm": "off", "measure": "compressions", "per": "attempt", "at_most": 0}
  ],
  "model": "same",
  "agent_version": {"cmd": ["hermes", "--version"], "expect": "same"},
  "max_fault_share": 0.03
}
```

`model` counts every recorded call, so the model that writes the summary has to be the same one. If it is another, leave `model` out and
check the models in the report by hand. Compressions are recorded for Hermes only: with another agent the condition stays unknown.

**When it can pay.** Compressing B tokens to A, with a summary of S output tokens, pays off after n later calls, where
n = (5S + rB + 1.15A) / (0.1 (B - A)); r is 0.1 if the summary call reads the session's cache and 1 if it does not. For B 100,000, A 30,000,
S 2,000 (assumed) that is 8 or 21 calls. Tasks that end sooner can only lose, so every task needs at least twice that many calls after the first compression.

**Before asking for quota (0 runs).** `tokenscope compress-audit` on recorded sessions gives B, A and how often the cache was rebuilt. If normal
sessions end before the break-even point, stop there and report that.

**Tasks.** Long ones whose later steps need facts from early on; otherwise losing them cannot show. Calibrate on these, not on small tasks.

**Size and tokens.** 344 runs. **Assumed**, not measured: 40 calls at 80,000 tokens each is 3.2 million input tokens per run, about 1,100 million in all.

**Worth running: not at that volume yet.** Do the audit, then calibrate. If quota is the limit, 60 long tasks as a "these tasks only"
experiment (240 runs) is the honest smaller version. All open compression bugs in the 1.0 tracker come first.

## What the harness cannot do yet

| Needed | State | Where |
|---|---|---|
| Per-task differences in the report | the verdict treats tasks as the sample, but each task's own difference is not shown | `compressexp.py:_compare` |
| Balanced order with one run per task | order changes per block, never per task, so 2 runs per arm is the minimum | `compressexp.py:schedule` |
| Conditions per task, or on refused commands | declared per pair, per attempt or as an average of first prompt, calls and compressions; the per-task part of the gate of #144 is read by hand | `compressexp.py:_judge` |
| Retries apart from failures | one count of failed calls; none from Claude Code or Codex transcripts | `evalharness.py:window_cost` |
| Refused or failed tool calls | not recorded; the pilot counted them from its own transcripts | `evalharness.py:run_suite` |
| An interval for cost per accepted task and for wall time | per arm, one figure each | `compressexp.py:_cell`, `_workflow` |
| Rerunning one pair after a machine fault | faults are told apart from failed work (`fault` per attempt); only `--restart` of everything | `compressexp.py:run_experiment` |
| Faults after the first answer | count as failed work, as the exclusion rule above says; a timeout without a recorded call is unknown | `evalharness.py:fault` |
| A wrong grader | found by hand, stop by hand | |
| Partial credit | pass or fail only | `evalharness.py:attempt` |
| Cache state at the start of an attempt | only totals per attempt | `evalharness.py:_evidence` |

Recorded since this review: time the check took, models, first and largest prompt, compressions, agent version, faults. Declared and
enforced since: exposure from first prompt, calls and compressions, one model, one agent version, the limit on faults.
