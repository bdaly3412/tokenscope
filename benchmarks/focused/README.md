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

Results stay in `~/.local/share/tokenscope-focused/` (`FOCUSED_STATE` moves it): a TokenScope home of its own, so
`tokenscope eval list --home ~/.local/share/tokenscope-focused/home` shows the runs.

The agent keeps your normal settings, with edits limited to the task folder, commands sandboxed and the graders denied.

## Limits

- All 20 tasks are one-file Python fixes. They may be too easy for the model to show harm: the protocol says to replace
  them if more than 95% of runs pass.
- The full experiment needs at least 36 more tasks (56 in all, 86 planned). They are not written.
- Claude Code transcripts record no failed API calls, so those are not in the cost.
