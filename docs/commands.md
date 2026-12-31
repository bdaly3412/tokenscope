# Command reference

TokenScope commands. The short list is in the [README](../README.md#everyday-commands).

Type `tokenscope <command>`, or `hermes tokenscope <command>` with the Hermes plugin.

Reports never change an agent's files, and cover every profile. Those that show usage first [bring the ledgers up to date](#automatic-update). Add `--json` for machine-readable output, or `--profile <name>` to narrow to one profile.

Each profile's record starts at its own first row ([who is counted](measurement.md#who-is-counted)). A change figure is withheld, and the profile named, when a profile with calls now was not recorded for the whole earlier period; a profile that had calls then and none now is named beside the figure. Reports about answered calls say how many failed and other unanswered attempts they leave out. `null` means unknown.

| Command | Answers |
| --- | --- |
| `tokenscope init` | First run: find your agents' data, read it in and show the first thing to change ([docs/quickstart.md](quickstart.md)) |
| `tokenscope ingest claude-code\|codex\|opencode` | Read one agent's files into its ledger ([Claude Code](claude-code.md), [Codex](codex.md), [OpenCode](opencode.md)) |
| `tokenscope profile` | Where did the context go, what is read again and which sessions were inefficient ([docs/profile.md](profile.md)) |
| `tokenscope dashboard` | A local web page over every ledger; loopback only ([docs/dashboard.md](dashboard.md)) |
| `tokenscope today` / `week` | One-screen summary: model, profile and project mix, waste, and the **first thing to change** |
| `tokenscope context` | How full is the latest chat, and is it time to hand off? |
| `tokenscope tools` | Which tools and MCP servers return the biggest results, and how much they are re-read |
| `tokenscope composition` | What is the context made of, and which parts repeat, break the cache, grow or show no use? Measured and estimated figures are kept apart ([docs/composition.md](composition.md)) |
| `tokenscope projects` | Usage per [project](projects.md) and per delegated child agent |
| `tokenscope waste` | Repeated file reads, oversized results, caches rebuilt after idle gaps |
| `tokenscope models` | Per-model calls, tokens, cache-read share, weighted share and latency |
| `tokenscope sessions` | Top sessions by weighted units (`--top`, `--tree` for delegation trees) |
| `tokenscope session ID` | Why was this one session heavy: what it used and what is unknown, where the prompt grew, cache rebuilds, files read again, children it started, and what to look at first. `latest` is the newest one; `--compare OTHER` shows two side by side ([docs/session.md](session.md)) |
| `tokenscope trend` | Daily calls and weighted units with a sparkline (`--days`, `--local`). From 14 days on it compares the last 7 days, today so far, with the 7 before to the same time of day |
| `tokenscope history` | Is my agent more efficient than in the weeks before (`--days`, `--daily`)? From daily aggregates that outlive the ledger; `history update` writes them ([docs/history.md](history.md)) |
| `tokenscope anomalies` | Days and sessions unusual compared with your recent baseline (median/MAD score; `--seasonal` weekday baseline, `--by-project` with per-project thresholds, `--outcomes` pass rate on flagged days, `--fail-on-anomaly` for cron, with `--strict` also when nothing could be judged; [docs/anomalies.md](anomalies.md)) |
| `tokenscope latency` | Time to first chunk, output tokens/s and duration per model, with weighted units per call; retried and untimed calls counted apart ([docs/latency.md](latency.md)) |
| `tokenscope windows` | Use in rolling 5-hour and weekly windows, against limits if you set them |
| `tokenscope export --format csv\|jsonl\|otlp-json` | Offline export of ledger rows (ids hashed by default; OTLP spans follow the OTel GenAI conventions, see [docs/export.md](export.md)) |
| `tokenscope record [FILE]` | Record `tokenscope.usage.v1` events from any agent (NDJSON) into a per-agent ledger shown as `agent:<name>` in reports; Python API `tokenscope.sdk` ([docs/sdk.md](sdk.md)) |
| `tokenscope ingest otlp [FILE]`, `tokenscope otlp-receiver` | Ingest OTLP/JSON GenAI spans or Claude Code `api_request`/`api_error` log events into an agent ledger (`agent:<name>`); the opt-in receiver listens on loopback only, JSON only ([docs/otel.md](otel.md)) |
| `tokenscope report --out FILE` | One self-contained, offline HTML report: daily chart, models, top sessions, projects. No JavaScript or external requests; ids and project names hidden by default ([docs/report.md](report.md)) |
| `tokenscope optimise [--status] [--explain ID]` | Evidence-based recommendations; `--status` lists each finding with what was tried and the next command, `--explain` follows one from discovery to its end ([docs/recommendations.md](recommendations.md#following-a-finding)) |
| `tokenscope experiment start\|decide\|link\|report\|stop\|list` | Record a change you made, compare before and after on a [decision date](experiments.md#the-decision-date), and tie the result to a finding (`start --finding ID`, or `link` for a suite or an experiment already begun) ([docs/experiments.md](experiments.md)) |
| `tokenscope outcome record\|run\|set-profile` | Record a task outcome (pass/fail, optional 0..1 score, kind, labels) in a local store, run a command and record its exit code, or say whose session an outcome means when several profiles use its id ([docs/outcomes.md](outcomes.md)) |
| `tokenscope task define\|bind\|unbind\|show` | Name a task, tie calls or sessions of any agent to it, and show its whole cost with subtasks, attempts, conflicts and outcomes; every tie is marked explicit or inferred ([docs/v2-attribution.md](v2-attribution.md#tasks-across-agents)) |
| `tokenscope check` | Budget gate for CI/cron: exits 1 on a breach of your limits, 4 on unknown with `--strict` ([docs/outcomes.md](outcomes.md)) |
| `tokenscope budgets suggest\|show` | Propose a `budgets.json` for `check` from your own history (`--write` is the only write, never overwrites without `--force`), or show the current one ([docs/outcomes.md](outcomes.md)) |
| `tokenscope outcomes` | Join pass/fail results (JSONL, JUnit, promptfoo, or the outcome store) to weighted cost per verified success and per quality point, with intervals and sample sizes; `--group-by model\|profile\|kind\|label:KEY` |
| `tokenscope eval run\|compare\|list` | Run a task suite against one configuration, then compare two runs on pass rate, cost, wall time and TTFC with intervals; exits 1 on regression, 4 on inconclusive with `--strict` ([docs/eval.md](eval.md)) |
| `tokenscope compress-experiment plan\|run\|report\|list` | Run one task suite under several context-compression arms, paired and order-balanced, and report quality and cost per task type against a baseline arm; `run` spends model quota and needs `--confirm-spend` ([docs/compress-experiment.md](compress-experiment.md)) |
| `tokenscope counterfactual [--to M] [--from M] [--strata KEY]` | Estimate what recorded tasks would have cost on another model, with the target's observed pass rate beside it; cost bands, break-even pass rate, confounds listed; offline, a bounded estimate ([docs/counterfactual.md](counterfactual.md)) |
| `tokenscope route simulate POLICY.json` | Replay recorded calls through a JSON routing policy (only pre-call information allowed); cost change in weighted units with a cache switch penalty, quality evidence and a verified/not-verified gate; never routes anything ([docs/routing.md](routing.md)) |
| `tokenscope route recommend --quality-target P` | Search for a routing policy (pre-call rules, greedy) that lowers simulated cost while each target model's recorded quality clears P; labelled in-sample unless `--holdout-days`; `--write FILE` saves a policy `route simulate` accepts; never routes anything ([docs/routing.md](routing.md#route-recommend)) |
| `tokenscope cache-sim [--thresholds LIST] [--ttl-hours H] [--json]` | Measure how much recorded traffic is redundant and what a semantic cache would have saved net of estimated wrong hits; follow-ups, tool-dependent and mutable turns excluded by default and counted; text never printed; builds no cache ([docs/cache-sim.md](cache-sim.md)) |
| `tokenscope doctor` / `status` | Is the ledger healthy? Any rows dropped? Outside Hermes, `status` and `stats` (totals) read one ledger: `tokenscope --db <file> status` |
| `tokenscope health [--json]` | Can this data be trusted? Every ledger of the home: last recorded call and ingestion, missing counters, unreadable ledgers, drops, capabilities, what blocks a conclusion ([rules](measurement.md#data-health)) |
| `tokenscope demo --out DIR` | Write a synthetic home to try the reports on ([docs/demo.md](demo.md)) |
| `tokenscope share` | A summary safe to paste into an issue: no names, paths or ids ([docs/validate.md](validate.md)) |
| `tokenscope mcp` | Serve the reports to an agent over MCP ([docs/mcp.md](mcp.md)) |
| `tokenscope statusline` | One line for Claude Code's status bar ([docs/statusline.md](statusline.md)) |
| `tokenscope alert`, `tokenscope handoff` | The context alert and the handoff file ([docs/context-alert.md](context-alert.md)) |
| `tokenscope --help` | Every other command: `whatif`, `compress-audit`, `diagnose`, `cachebust`, `hook`, `pilot-check`. Add `--help` to a command for its options |

## Automatic update

The usage of Claude Code, Codex and OpenCode is copied from their own files into TokenScope's ledgers. A report, the dashboard (when it starts, when the page opens and when you press Refresh) and an MCP tool do this first, for the files that changed. You need `tokenscope ingest` only in scripts, for a folder that is not the default, or to read every file again. Agents that Hermes, the SDK or OTLP record are written live and need no update.

The last line of a text report, `tokenscope health`, the bar of the dashboard and the `updates` field of an MCP result say when each agent was last brought up to date. That is the time of the last read that took in every new file. With `--json` nothing is added to the output; if the update did not work, one line on stderr says so.

**Which agents.** Only one that this home has already ingested, from the folder in use now. `tokenscope init` or `tokenscope ingest <agent>` adds one.

- A demo home, and a ledger filled only by the SDK, OTLP or Hermes, is left exactly as it is.
- The ledger notes the folder its calls came from, as a hash made with the home's [key](projects.md#the-key). If `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `OPENCODE_DATA_DIR` (or `XDG_DATA_HOME`) now point elsewhere, or you ingested with `--claude-dir`, `--codex-dir` or `--opencode-dir`, or the home was copied or moved, nothing is read and the report says so. Set the variable, or run `tokenscope ingest <agent>` once to use the new folder.
- A ledger written by an earlier version has no such note. It is taken up by itself when two things hold: it is in the home you use without `--home`, and every session it recorded is in the agent's folder. Agents name sessions at random, so they came from there. Else the report says to run `tokenscope ingest <agent>` once, for example because old transcripts are gone.
- Where a report takes `--profile`, only the profiles you name are updated, unless the report reads others as well. With `--db` nothing is updated.

**What it does.** It compares the size and time of each file with those of the last read. If something changed, one background ingest reads those files only. Codex and OpenCode sessions that changed are also [compared with their own totals](measurement.md#calls-that-were-never-recorded); an OpenCode session is read whole for that. It shares the lock of the [plugin hooks](plugins.md), so two never run at once, and a call read twice is counted once. An agent looked at less than 60 seconds ago is not looked at again, except by the Refresh button. If nothing changed for a day it runs anyway, so that calls past [their time](sdk.md#calls-read-from-an-agents-own-files) are deleted.

**When it does not work,** the report shows what is stored and says why: another ingest holds the lock, a file or the ledger of the agent cannot be read, the home cannot be written, or time ran out. A report waits 2 seconds at most. A slower ingest continues in the background, and the next report has its calls. Some commands [wait longer](#how-long-a-command-waits).

**No verdict without the newest usage.** The figures are still shown, but what you or a script would act on is held back while an agent the command reads is not up to date for one of these reasons:

| Command | What it does then |
| --- | --- |
| `check` | every rule that is not a breach is `unknown`: exit 4 with `--strict`, 0 without. A breach stays a breach |
| `anomalies --fail-on-anomaly` | exit 4 when no high anomaly is found |
| `experiment stop`, `experiment link` | the experiment is stopped or linked, but no result is kept. Run `experiment stop NAME` again |
| `experiment report` | the verdict is `inconclusive (newest usage not read)` |
| `optimise`, with `--status` and `--explain` | a running experiment has no verdict yet, and whether an improvement still holds is `cannot tell` |
| `history` | `CANNOT TELL`, if the agent was not read since the last full day ended |
| `outcomes --baseline`, `counterfactual`, `route simulate`, `route recommend` | no comparison, no quality verdict, nothing recommended or written |
| `budgets suggest --write` | nothing is written, exit 3 |

Usually this is the first update after a long time, which takes longer than the command waits. Run the command again in a moment, or run `tokenscope ingest <agent>`, which returns when all is read. If a file can never be read, `tokenscope ingest <agent>` counts it: correct its permissions or move it away. `--no-ingest` gives the verdict on what is stored. An experiment that was stopped before the last update is not affected.

### How long a command waits

| Command | Waits at most |
| --- | --- |
| `check --strict`, `anomalies --fail-on-anomaly`, `experiment stop`, `experiment link`, `budgets suggest --write`, `route recommend --write` | 60 seconds: a script goes by the exit code, or the result is kept |
| the same, called by an agent as a hook or status line | 2 seconds |
| every other report, and `check` without `--strict` | 2 seconds |

It is a limit, not a delay: the command goes on as soon as the files are read. After 2 seconds a line on stderr says what it waits for. If you press Ctrl-C then, the command ends with exit 130 and the files are still read in the background.

`--wait SECONDS` sets another limit on `check`, `anomalies`, `budgets`, `experiment stop`, `experiment link` and `route recommend`. Less than 2 counts as 2.

**In a hook or status line** of an agent, use `check` without `--strict`, or add `--wait 0`. TokenScope sees by itself that an agent calls it when `CLAUDE_PROJECT_DIR` is set, or when the JSON that agents write to a hook is waiting on stdin. It cannot see that when a script of yours has read this JSON before it calls TokenScope. `tokenscope statusline` and `tokenscope hook` never wait.

**In a scheduled job,** read the files first. `tokenscope ingest` has no time limit and returns when all is read, so this holds for any amount of new files:

```sh
tokenscope ingest claude-code && tokenscope ingest codex && tokenscope check --strict
```

Name the agents you use. If an ingest fails, the job ends with its exit code and `check` does not run. `check` then looks for what changed in the meantime, and is still `unknown` if a file could not be read. Do not add `--no-ingest`: `ingest` counts a file it could not read but exits 0.

**What it cannot show yet.** The newest response in a Claude Code transcript is left out until the file has been quiet for two minutes or another response follows, because it may still be growing.

**To switch it off,** pass `--no-ingest`, or set `TOKENSCOPE_AUTO_INGEST=0` for every command, the dashboard and the MCP server. It does not affect `ingest`, `init` or the plugin hooks.

| Command | Updates first | Why |
| --- | --- | --- |
| Reports: `today`, `week`, `models`, `sessions`, `trend`, `tools`, `projects`, `waste`, `windows`, `whatif`, `compress-audit`, `anomalies`, `latency`, `context`, `profile`, `optimise`, `composition`, `session`, `history`, `report`, `outcomes`, `counterfactual`, `route`, `task show`, `budgets suggest`, `experiment report`, `experiment stop`, `experiment link` | yes | they show usage. `experiment stop` and `link` keep a result, so they must see the newest calls |
| `check` | yes | a gate that reads old data passes a budget that is already spent. A CI job whose home never ingested an agent reads nothing; set the variable where the verdict must depend on the stored rows only |
| `statusline` | no | it runs at every prompt and must answer at once; the plugin hooks keep its ledger current |
| `hook` | no | it is itself a background ingest |
| `export` | no | it copies the ledger as it is, so two exports of the same ledger are equal. Run `ingest` before it |
| `share` | no | what leaves your machine is what your reports showed you, not something newer |
| `status`, `doctor`, `health` (and `sdk.home_health`), `stats`, `diagnose`, `cachebust` | no | they show the state they find |

**Measured** on synthetic data (Linux, 24 cores, Python 3.13; 60,000 calls per agent in 2,000 sessions; 705 MB of transcripts, rollouts and an OpenCode database), December 2026. The time added to a report:

| Case | Added |
| --- | --- |
| looked less than 60 s ago | under 0.01 s |
| nothing new, all three agents | 0.07 to 0.11 s |
| one changed file or session in one agent | 0.18 to 0.34 s; 1.1 s once, when a ledger was added to the daily history for the first time |
| 200 changed files in each of two agents | 0.5 s |
| every file must be read again, as after an update from the last release | 2.0 s, the limit; the rest took 3 s in the background |

A report waits 2 seconds at most: the ordinary cases took less than a fifth of it here, which leaves room for slower machines and larger histories. The 60 seconds are for the last case and for a day of heavy use: 1.1 GB of new transcripts, read on one CPU core, took `check --strict` 5 to 6 seconds.
