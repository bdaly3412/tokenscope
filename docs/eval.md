# Regression eval harness

`tokenscope eval run|compare|list` runs a fixed task suite against one configuration, then compares two runs on pass
rate, cost, wall time and time to first chunk, so a model, prompt or routing change can gate CI. Everything is a
**measured difference on this machine, association not proof**; weighted units are a proxy, not billing.

## Suite file

```json
{
  "suite": "smoke",
  "config": {"label": "baseline", "env": {"MODEL": "model-a"}},
  "tasks": [
    {"id": "fix-parser", "cmd": ["python", "agent_task.py"], "check": ["python", "-m", "pytest", "-q"],
     "cwd": "work", "timeout_s": 600, "repeats": 5, "llm": true}
  ]
}
```

Unknown keys are rejected at every level. `suite`, `config.label`, task `id`s are identifiers (letters, digits, `_.:/@+-`).
`cmd`/`check` are argv lists (never a shell; NUL characters are rejected). `cwd` must be a relative path inside the suite
directory (absolute paths and `..` are rejected) and is resolved against the suite file. A relative `argv[0]` containing a
separator is resolved by the OS against the parent's cwd, not the task's `cwd`. `timeout_s` (default 600) applies to
`cmd` and to `check` separately. `repeats` (default 1) is the number of attempts. `llm: false` declares that the task
makes no model calls (its cost is then 0 by declaration).

An attempt **passes** when `check` exits 0 (run only if `cmd` exited 0), or when `cmd` exits 0 and there is no `check`.
A timeout is a failure with reason `timeout`; reasons are `passed`, `cmd_failed`, `check_failed`, `timeout`, `cannot_run`.
A timeout kills the child and, best effort, its descendants: on POSIX the child runs in its own session and the process
group is killed; on Windows `taskkill /T /F` is used. A descendant that escapes (daemonised, own group) survives, and its
LLM calls would land in the next attempt's time window and be attributed to it, inflating that attempt's cost. The same
applies to descendants a command leaves running after it exits normally: they are never killed. Run ids are file names
(`[A-Za-z0-9][A-Za-z0-9_.@+-]*`, no `..`, not ending in `.json`); on Windows `R1` and `r1` name the same manifest.

**Windows:** `.cmd`/`.bat` shims (`npx`, `npm`, ...) are not found without a shell and give `cannot_run`; use the full path
or `["cmd", "/c", "npx", ...]` explicitly. Environment names are case-insensitive there, so `config.env` keys that differ
only by case (`Path` vs `PATH`) are rejected.

## Run

```
tokenscope eval run SUITE [--label L] [--run-id ID] [--home H] [--json] [--show-output]
```

Attempts run one at a time (task order, then repeats). `--label` overrides `config.label`. Child stdout/stderr go to
`DEVNULL` (`--show-output` passes them to your terminal; they are never stored). `run` exits 0 when the suite ran to
completion, whatever passed; 3 on a bad suite or unusable store.

**Stored:** per attempt, one outcome in the [outcome store](outcomes.md) (id `<run>.<task>.<n>`, kind `eval`, labels
`suite`, `run`, `task`, `attempt`, `config`, plus the attempt's time window), so `tokenscope outcomes --group-by label:config`
works on eval data; and a manifest `<home>/tokenscope/eval/<run_id>.json` with the suite name, the suite sha256 (canonical
JSON without `config`), the label, env **keys with the sha256 of each value** (unsalted: a low-entropy value can be confirmed by guessing, so do not put secrets in `config.env`), times, and per attempt: task, attempt, pass,
reason, exit codes, the seconds the check took (`check_s`, part of the wall time), and the cost block. It also says [how the run was priced](#prices), with the model names in your `multipliers`. **Never stored:** prompts, responses, child output (but the first line of a declared version command), env values.

## Cost per attempt

The ledger rows (all profiles, every kind, successful calls) whose `started_at` lies in `[attempt start, attempt end]` are
joined to the attempt and weighted with the existing proxy (`diagnose.DEFAULT_WEIGHTS` and your `multipliers`).

- **No rows in the window: cost is unknown** (`null`), not 0, unless the task has `"llm": false`.
- **Calls of that time expired since: cost is unknown**, also when some are left.
- **Any row without reported usage: cost is unknown** and the rows are counted (`unknown_calls`).
- Failed calls in the window are counted (`failed_calls`) and priced when they reported usage.
- `weighted_bounds` is the least and the most the attempt can have used (`null` = no upper end). `compare` uses it.
- Use of the window's sessions that their source counted and [stored no call for](measurement.md#calls-that-were-never-recorded) widens `weighted_bounds`
  upwards (`capture_gap`: the most it can be). The manifest keeps the capture state of the profiles (`capture`), and `compare` prints it.
- `models`, `first_prompt_tokens`, `peak_prompt_tokens` (main calls) and `compressions` (recorded compression calls) show how the attempt ran.
  `null` is unknown: an unreported size, no calls, or (for compressions) any agent but Hermes.
- `by_model` holds the units of each model before its multiplier, so that a run can be [priced again](#prices). Per manifest, `pricing` says with
  which weights, multipliers, thresholds and versions it was priced.
- `fault` (beside the cost, for tasks that call a model): `true` when the machine or the provider stopped the attempt before the agent's first
  answer, that is, its command could not start, or failed without an answered call. `null` when that cannot be told: calls may be
  missing, or it timed out without one. A fault still counts as a failed attempt. `agent_version` is there when a
  [compression experiment](compress-experiment.md#conditions) declares how to read it.
- Token totals are given for known attempts only; TTFC samples come from recorded `first_chunk_at`.

**Scoping.** Rows of a session that started before the attempt (or was delegated from one) cannot belong to it and are
left out (`excluded_calls`). The usual source is the agent driving the experiment. Rows whose session start is unknown
stay in on the time window alone (`unscoped_calls`). To count only some profiles' ledgers, set `config.profiles`
(`["eval-arm"]`) or pass it per arm in `compress-experiment`. Running the arm in a dedicated profile and naming it here is
the strongest guard, and the manifest records it (`profiles`).

**Caveat:** without `profiles`, attribution is still by time. Sessions that start *during* an attempt, for example a
chat you open in another window, are counted towards it. Measured on the 2026-12 CCE pilot (12 real attempts,
`benchmarks/attribution_check.py`), per-attempt cost matched the per-session ground truth exactly in:

| Attribution | Exact runs | Mean error | Worst error | Reported off → on cost |
|---|---|---|---|---|
| Time window only (before) | 5/12 | 26% | 134% | ×1.35 (CCE costs more) |
| Scoped (default now) | 9/12 | 12% | 124% | ×1.21 |
| Scoped + `profiles` | 12/12 | 0% | 0% | ×0.95 (the ground truth) |

With time-window attribution, the direction of the result flipped. Use `profiles`, or run on an otherwise idle home.

**Known limit:** a call with no recorded session start (the sources that do not write Hermes' `state.db`, or damaged
metadata) counts towards the attempt's least cost too, so another agent's calls can support a verdict. Check
`unscoped_calls` in the manifest before trusting one.

## Compare

```
tokenscope eval compare BASE HEAD [--json] [--strict] [--allow-suite-change] [--home H]
```

`BASE`/`HEAD` are run ids (under `--home`) or manifest paths; an argument is a path only if it contains a separator or
ends in `.json`. Run ids are file names: `[A-Za-z0-9][A-Za-z0-9_.@+-]{0,127}`, no `..`, so `feat/x` is refused (exit 3).
A malformed manifest is also exit 3, never 1. Runs with different suite hashes are refused (exit 3)
unless `--allow-suite-change`.

| Metric | Method |
|---|---|
| `pass_rate` | difference head - base with a Newcombe 95% interval (`anomalies.newcombe`) |
| `cost_per_accepted` | everything the run used, rejected attempts included, per accepted attempt |
| `cost_per_attempt` | the same per attempt; the median, mean change and interval describe the attempts of known cost |
| `wall_time_s` | bootstrap 90% interval (`experiment.bootstrap`) on attempt durations; medians shown |
| `ttfc_s` | same, on time-to-first-chunk samples; `not measured` without them, inconclusive when a streamed answer has none |

Both cost verdicts follow the claim rules in [measurement.md](measurement.md). Every attempt is a unit, whether or not its
cost is known, and `change_pct_bounds` is the range the change must lie in. An attempt of unknown cost has no upper end, so
one of them on the cheaper side makes the metric inconclusive.

### Prices

A run stores its cost in weighted units, so a multiplier changed in `limits.json` between two runs must not read as a changed cost.
`compare` follows [the rule for stored results](measurement.md#stored-results), and `pricing` in the JSON (a `pricing:` line in the text) says which case it is:

| `pricing.status` | Cost |
|---|---|
| `same` | compared as stored |
| `priced again` | the multipliers differed: both runs were priced again with those of one run, HEAD's if it says what every model costs. The figures shown are the new ones |
| `priced differently` | other token weights, thresholds, measurement rules or reader: `inconclusive`, with what differs |
| `not recorded` | a run from before the prices were stored, whose tokens do not show them: `inconclusive`, and the figures as stored |

For the last two, make the runs again to get a verdict. Pass rate and times are compared in every case, and the exit code stays 0, or 4 with `--strict`.

`overall` is one word for the comparison: `regression` if any metric regressed, else what `pass_rate` and
`cost_per_accepted` say. Cheaper attempts alone are not an improvement, because fewer of them may have been accepted.

Verdict per metric: **regression** / **improvement** when the interval excludes 0 and the change is material (pass rate
10 points; cost, wall time, TTFC 10% of the base mean); **no detectable change** otherwise (this includes a statistically clear change below the materiality threshold); **inconclusive** when either
side has fewer than 10 samples, missing numbers could overturn the change, the costs were [not priced alike](#prices), the two runs were recorded by different kinds of
source (transcripts never show failed calls), or the estimate is material but its interval spans 0. Per-task pass rates are listed (and `regressed_tasks`) but are informational: many tasks means many comparisons.
Intervals are fixed by the shared helpers (95% / 90%).

Exit codes: **0** no regression, **1** any metric regressed, **3** input/config error (unreadable manifest, suite hash
mismatch), **4** nothing regressed but a metric is inconclusive and `--strict` is set.

## List

`tokenscope eval list [--home H] [--json]`: run id, suite, label, passes/attempts, start time.

## CI example

```
tokenscope eval run suite.json --label baseline --run-id base-$SHA   # on the pinned baseline model
tokenscope eval run suite.json --label candidate --run-id head-$SHA  # same suite, candidate model via config.env
tokenscope eval compare base-$SHA head-$SHA --strict                 # fails the job on regression or inconclusive
```

Both runs must use the same `--home` (compare reads manifests from it) and that home's ledger should be otherwise idle, or
unrelated calls are attributed to attempts. A run id already present in the outcome store or as a manifest is refused
before any attempt runs.

Use two suite files that differ only in `config` (label/env) so the suite hash matches.
