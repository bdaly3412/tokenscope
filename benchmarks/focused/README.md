# #146 focused against broad agents: calibration

The first stage of the experiment in [the protocol](../../docs/experiment-protocols.md): 20 tasks, twice each, broad arm only. It
measures the pass rate, how often two runs of one task disagree and the cost spread, which fix the size of the full
experiment. **Nothing has been run.** These runs are never part of a comparison.

From a normal terminal where Claude Code is signed in (Linux or macOS):

```bash
python3 benchmarks/focused/calibrate.py                  # checks the graders, calls no model
python3 benchmarks/focused/calibrate.py --confirm-spend  # 2 probe runs, then 40 runs on your quota
```

It stops after the two probe runs if their cost cannot be read, or if the focused arm's first prompt is not at least 7,500
tokens smaller than the broad one.

| File | Holds |
|---|---|
| `tasks/*.task` | prompt, buggy start, two right answers, a plausible wrong one, hidden check |
| `tasks.py` | loading, grading and the grader checks |
| `run_task.py` | one attempt: a fresh folder, `claude -p`, then ingest of that session only |
| `calibrate.py` | grader checks, probe, the 40 runs, summary |

## Harder tasks: screening

The model passed all 40 calibration runs on 2026-12-31, so by the protocol the 20 tasks in `tasks/` are too easy to show
harm and are to be replaced. `screen/` holds the first six candidates: small projects of several files, a bug report that
gives only the symptom, and the rules written in the project's own documents.

```bash
python3 benchmarks/focused/calibrate.py --screen                  # checks their graders, calls no model
python3 benchmarks/focused/calibrate.py --screen --confirm-spend  # 12 runs on your quota
```

On 2026-12-31 the six passed all 12 runs (mean 80,959 weighted units and 6.5 calls a run), so they too are too easy to
show harm.

The summary (`screen-1-summary.json`) lists failures per task. The screen only decides what kind of task to write next;
its runs are part of no comparison. Calibration starts again, under a new `--run-id`, once 20 new tasks are written.

## The comparison: 144 runs

The screen passed everything too, so the owner chose a narrower claim: 36 small Python bug fixes, both arms, two blocks
(the [amendment](../../docs/experiment-protocols.md#amendment-2026-12-31-before-any-comparison-run)). `suite.json` and
`experiment.json` fix it, and `extra/` holds the 11 tasks added for it.

```bash
python3 benchmarks/focused/experiment.py                  # checks the graders and prints the plan, calls no model
python3 benchmarks/focused/experiment.py --confirm-spend  # 144 runs on your quota, then the report
```

Leave the terminal open: it prints little until the end, and waits ten minutes between arm-blocks so each starts with a
cold cache. The same command continues after a stop between arm-blocks; one cut off inside a block needs `--restart`,
which runs all 144 again. The summary is `experiment-summary.json`.

Run it from a checkout that nothing else changes until the end: every attempt loads the scripts, the tasks and TokenScope from there. If TokenScope's rules for
cost changed in between, the command starts no more runs. A Claude Code that updates itself during the runs ends them too, so turn that off first.

`experiment.json` declares what has to hold: in every pair the focused first prompt is smaller, by 7,500 tokens on average; one model; one
Claude Code version, so do not update it before the end; at most 3% of the runs stopped by a machine or provider fault. Model, version and
faults are judged after every 36 runs, the prompts after 72, and all of it at the end. If something fails or is unknown, no more runs
are started, the report says first that there is no result about the treatment and why, nothing is recommended, and the exit code is 1.

Results stay in `~/.local/share/tokenscope-focused/` (`FOCUSED_STATE` moves it): a TokenScope home of its own, so
`tokenscope eval list --home ~/.local/share/tokenscope-focused/home` shows the runs.

The agent keeps your normal settings, with edits limited to the task folder, commands sandboxed and the graders denied.

## Limits

- All 20 tasks in `tasks/` are one-file Python fixes, and too easy (see screening above).
- Claude Code transcripts record no failed API calls, so those are not in the cost.
