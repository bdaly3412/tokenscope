<p align="center">
  <img src="docs/img/icon-96.png" alt="TokenScope icon: a magnifying glass over usage bars" width="80">
</p>

<h1 align="center">TokenScope</h1>

<p align="center">
  <strong>Performance profiling for AI agents.</strong><br>
  Find where context and tokens go, change one thing, and check that the work still passes.
</p>

<p align="center">
  <a href="https://github.com/bdaly3412/tokenscope/actions/workflows/tests.yml"><img src="https://github.com/bdaly3412/tokenscope/actions/workflows/tests.yml/badge.svg?branch=main" alt="Test status"></a>
  <a href="https://pypi.org/project/tokenscope-ai/"><img src="https://img.shields.io/pypi/v/tokenscope-ai" alt="Latest version on PyPI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue" alt="Licence: Apache 2.0"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/bdaly3412/tokenscope"><img src="https://api.scorecard.dev/projects/github.com/bdaly3412/tokenscope/badge" alt="OpenSSF Scorecard"></a>
</p>

<p align="center">
  Claude Code · Codex · OpenCode† · Hermes Agent · OpenTelemetry GenAI · your own agent
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#measure-a-change">Measure a change</a> ·
  <a href="#evidence">Evidence</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="#contributing">Contributing</a>
</p>

An agent carries its context into every model call. An oversized tool result, a file read again and again, or a prompt cache rebuilt after a break keeps adding to later calls, and a daily token total will not tell you which it was.

TokenScope is a local-first, open-source profiler for token usage, context waste and prompt-cache behaviour. It reads the records your agents already keep, shows where the context went and ranks what to change. Then it helps you test the change under one rule: **a cheaper run that fails the task is not an improvement.**

It answers questions such as:

- Which tool results are large, and how often are they sent again?
- Which sessions, models and projects used the most, and did the prompt cache hold?
- After you changed one thing, did the cost per passed task† move, or is it too early to say?

It does not give a bill or your plan's quota, and no finding has yet been shown to lower cost per success. [What is established and what is not](#evidence).

<p align="center">
  <a href="docs/img/dashboard-overview.png"><img src="docs/img/dashboard-overview.png" alt="TokenScope dashboard: a context hand-off warning, three ranked findings marked as observed, each with a suggested change, then totals for calls, tokens, cache reads and weighted units" width="900"></a>
  <br>
  <sub><code>tokenscope dashboard</code> on the built-in synthetic demo, in an earlier layout. No real usage data.</sub>
</p>

## Quick start

With [uv](https://docs.astral.sh/uv/) there is nothing to install and no account or API key:

```bash
# Record usage from your agents' history
uvx --from tokenscope-ai tokenscope init

# Your first findings: what to change, and how to check it
uvx --from tokenscope-ai tokenscope optimise --source all
```

Without uv, write `pipx run --spec tokenscope-ai` in place of `uvx --from tokenscope-ai`. If the report lists no findings, that is a result: there was too little recorded to support one.

- `init` reads Claude Code and Codex history (and OpenCode†) without modifying it, finds any Hermes ledgers and, on `main`†, ends with the finding to look at first. It copies usage metadata (model, token counts, timestamps, ids), never prompts or replies. `init --dry-run` writes nothing.
- The ledger is stored under `~/.hermes/tokenscope/` by default, even if you do not use Hermes; there, set `TOKENSCOPE_HOME` to move it (the Hermes plugin always records in the Hermes home). Rows expire seven days after they are recorded; on `main`†, calls read from the files of Claude Code, Codex and OpenCode are kept for 90 days ([settings](docs/everyday-use.md#retention-and-limits)).

**No agent history to hand?** Explore a synthetic one:

```bash
uvx --from tokenscope-ai tokenscope demo --out ts-demo
uvx --from tokenscope-ai tokenscope optimise --home ts-demo --source hermes
uvx --from tokenscope-ai tokenscope dashboard --home ts-demo
```

To keep the command, run `uv tool install tokenscope-ai`, then type just `tokenscope`. The package is `tokenscope-ai`; `tokenscope` on PyPI is an unrelated project.

On `main`†, Codex and OpenCode tool results are read from their own files when a report runs, so those agents get tool-output findings too. In the latest release Codex gives usage figures only, and OpenCode is not read at all. [What each source supports](#supported-agents).

> **†** On `main`, not yet released. To use it, replace `--from tokenscope-ai` with `--from git+https://github.com/bdaly3412/tokenscope`, or run `uv tool install git+https://github.com/bdaly3412/tokenscope`.

## What a finding looks like

One finding from the synthetic demo, abridged and re-laid out:

```text
$ tokenscope optimise --home ts-demo --source hermes --explain R01-4d5810

[INVESTIGATE]  Large results from mcp:docs
  Evidence   observed: up to 16.4M tokens of context exposure (46.9% of window)
  Action     narrow or paginate this tool's output before it enters context
  Risk       a narrower result can omit information the task needed
  Verify     paired comparison, at least 30 verified outcomes per arm
             accept if re-read exposure falls, weighted units per verified success
               do not rise, and pass rate stays within the margin you declared first
             revert if pass rate falls below it, or retries and failed calls rise
```

Findings are graded **observed**, **inferred**, **simulated** or **experimentally verified**, and say when the evidence is insufficient. "Exposure" is an upper bound estimated from result sizes, much of it cheap cache reads. It is not a saving. [How findings are made](docs/recommendations.md).

## Measure a change

The number that matters is **weighted units per verified success**: everything your tasks used, failed ones included, divided by the number that passed your check.

**The full loop needs `main`† until the next release.** In 0.10.0, `outcomes` reports cost per success, but `experiment report` does not read outcomes, and `eval` and `compress-experiment` attribute cost by time window, a method [shown below](#evidence) to mislead.

```bash
# 1. Record how each task ended: a check's exit code...
tokenscope outcome run --session <session-id> -- pytest -q
#    ...or your own verdict
tokenscope outcome record --id fix-142 --passed --session <session-id>

# 2. Note the moment you change one thing
tokenscope experiment start cap-output --lever tool_output_limit --from now --profile agent:claude-code

# 3. Once you have done more work, read it in and compare
tokenscope init
tokenscope experiment report cap-output
```

The session id is your agent's own; for Claude Code it is the transcript's file name. For Hermes, use `--profile default` and skip `init`. **Before a study longer than a few days, raise `TOKENSCOPE_RETENTION_SECONDS`** (for example `7776000`, 90 days). Rows already recorded keep their old expiry. Ingested agents already keep 90 days.

The report is built to resist a flattering reading. From the synthetic demo† (14 days of data, all three profiles, change marked five days back), abridged:

```text
VERDICT: no detectable change
cost vs same-length before: no detectable change -0.7% (90% interval -16.4..+15.6%)
quality: unclear (cannot yet rule out a pass-rate drop over 10 points)
  before: 7/10 passed (70.0%), weighted per verified success 1,202,221.5
  after: 8/10 passed (80.0%), weighted per verified success 976,152.5
cost per accepted task: unclear (-226,069.0 units, 90% -1,067,232.8..+362,299.5)
NEXT: record more outcomes: the pass rate cannot yet rule out a drop
```

Cost per success looks 19% lower and more tasks passed. With ten outcomes a side that could still be noise, so TokenScope does not call it an improvement.

For controlled comparisons:

- [`eval`](docs/eval.md) runs a fixed task suite against a configuration and compares two runs, exiting 1 on a regression so it can gate CI.
- [`compress-experiment`](docs/compress-experiment.md) compares context pruning or summarising strategies per task type, with paired and order-balanced runs.

Both execute commands you supply, which can call models and spend quota. `compress-experiment run` asks for `--confirm-spend` when a task calls a model.

## Measurement rules

- **Unknown is not zero.** A missing token count is stored as unknown. `main`† also fixes places where released reports still read it as zero.
- **Missing data counts against the claim.**† `experiment`, `eval` and paired `outcomes` comparisons must hold whatever the missing numbers were. The [measurement rules](docs/measurement.md) also list what this does not cover.
- **Estimates stay separate.** [`counterfactual`](docs/counterfactual.md), [`route simulate`](docs/routing.md) and [`cache-sim`](docs/cache-sim.md) are labelled as estimates. Nothing is routed or cached.
- **No money claims.** Weighted units are uncached input ×1, cache read ×0.1, cache write ×1.25 and output ×5, times an optional model multiplier. They are a proxy for relative use, not a price or a quota.
- **Association is not proof.** A before-and-after comparison shows what moved, not why.

## Evidence

| Result | Scope | Source |
|---|---|---|
| **2,214 of 2,214** Hermes-accounted successful main calls captured in closed sessions, with 0.00% token error | Three-day pilot, December 2026, one user's everyday Hermes work, pre-release observer. Checked against Hermes' own record, so it tests capture and storage, not provider metering | [Pilot report](docs/pilot-report.md) |
| Observer changed median run latency by **+0.28%** (95% interval −0.30% to +1.57%) | 240 paired trials, synthetic loopback fixture, idle Windows host. Not live provider latency | [Evidence table](docs/evidence.md) |
| Attributing cost by time window matched per-session ground truth in 5 of 12 runs and reversed the direction of the result. Session scoping† restricted to the arm's own profile matched 12 of 12 | One small pilot (four tasks); neither difference was statistically significant. Re-running it needs private run files | [Experiment design](docs/experiment-design.md) |
| At four tasks, a nominal 95% bootstrap interval covered about 80%; the paired Student-t interval† covered about 95% | Seeded simulation, reproducible with `python benchmarks/paired_intervals.py` | [Experiment design](docs/experiment-design.md) |

**Not yet established:**

- That acting on a TokenScope finding lowers cost per success. The powered experiments are open: [tool batching](https://github.com/bdaly3412/tokenscope/issues/144), [context compression](https://github.com/bdaly3412/tokenscope/issues/145) and [focused versus broad agents](https://github.com/bdaly3412/tokenscope/issues/146).
- Agreement with provider billing or account quota, or capture of calls an agent does not record.
- Live behaviour of the Hermes plugin beyond Windows. The Codex and OpenCode readers† were checked on real sessions from one Linux machine, by structure and counts ([Codex](docs/codex.md#what-reports-read-at-report-time), [OpenCode](docs/opencode.md#what-reports-read-at-report-time)). CI tests Linux and Windows; macOS is untested.

TokenScope is pre-1.0. Known measurement gaps are tracked in the [1.0 issue](https://github.com/bdaly3412/tokenscope/issues/147).

## Supported agents

<!-- sources:start (written by scripts/readme_sync.py) -->
| Source | How usage arrives | Tool-output analysis (CLI) | Worth knowing |
|---|---|---|---|
| [Claude Code](docs/claude-code.md) | `init`, or the plugin | Yes | Transcripts hold no request timing or failed calls |
| [Codex](docs/codex.md) | `init`, or the plugin | Yes† | Some builds do not report cache writes. No repeated-read finding |
| [OpenCode](docs/opencode.md)† | `init`, or `ingest opencode` | Yes† | OpenCode v2. Usage is a lower bound |
| [Hermes Agent](#hermes-agent) | Recorded live by the plugin | Yes | Adds a context alert and cache-bust diagnosis |
| [OpenTelemetry GenAI](docs/otel.md) | `ingest otlp`, or a loopback receiver | No | OTLP/JSON only |
| [Your own agent](docs/sdk.md) | Python SDK, or `tokenscope record` | No | Usage events, no content |
<!-- sources:end -->

This is the most each source can provide. What your own data supports is reported per window in `optimise --json` under `capabilities` ([detail](docs/recommendations.md#source-capabilities)). The dashboard's tool-output findings cover Hermes only.

Missing yours? [Request an integration](https://github.com/bdaly3412/tokenscope/issues/new?template=integration_request.yml).

## Everyday commands

| Command | Answers |
|---|---|
| `optimise` | What should I change first? |
| `profile` | Where did the context go, and which sessions were inefficient? |
| `composition`† | What is the context made of, and which parts repeat, break the cache or show no use? |
| `today`, `week`, `trend`, `anomalies` | What changed, and what is unusual? |
| `history`† | Is my agent more efficient than last month? |
| `sessions`, `models`, `projects` | Which work used the most? |
| `tools`, `waste` | Which results are large, re-sent or read repeatedly? |
| `context` | How full is the latest Hermes chat? |
| `outcomes`, `experiment`, `eval` | Did it get cheaper per success? |
| `check` | Is usage within budget? (exit codes for CI and cron) |
| `dashboard`, `report`, `export` | A local web page, offline HTML, or CSV, JSONL and OTLP/JSON |
| `hermes tokenscope status`, `doctor` | Is the ledger healthy, and were any rows dropped? (without Hermes, `doctor` finds the default home†; `status` needs `--db <ledger file>`) |
| `health`† | Can this data be trusted? Facts and reasons for every ledger (in Hermes, `hermes tokenscope health`) |

`profile`, `tools`, `waste` and, in the latest release, `optimise` read tool output from Hermes unless you add `--source claude-code` or `--source all`. Codex and OpenCode results need `--source all`†, the default for `optimise` on `main`. Most reports take `--json`. See the [full command reference](docs/commands.md).

## Install

| You want | Run |
|---|---|
| The CLI and dashboard | `uv tool install tokenscope-ai`, or `pipx install tokenscope-ai` |
| Claude Code to keep the ledger current, plus skills | `claude plugin marketplace add bdaly3412/tokenscope`<br>`claude plugin install tokenscope@tokenscope` |
| The same for Codex | `codex plugin marketplace add bdaly3412/tokenscope`<br>`codex plugin add tokenscope@tokenscope` |
| Your agent to query TokenScope over MCP | `claude mcp add tokenscope -- tokenscope mcp` |
| A Claude Code status line | `tokenscope statusline --print-config` |

The plugins and MCP server need the CLI. A marketplace follows the default branch, so [pin a release](docs/plugins.md#update-and-uninstall) if you want hooks that change only when you choose. Codex runs plugin hooks only after you trust them with `/hooks`. More: [install, pin, update and remove](docs/install.md) · [MCP](docs/mcp.md) · [troubleshooting](docs/troubleshooting.md).

### Hermes Agent

![Requires Hermes v1.0 or newer](https://img.shields.io/badge/Hermes-v1.0%2B-6b4fbb)

The native plugin records each model call as it happens and adds dashboard and desktop tabs. It needs Git.

```bash
hermes plugins install bdaly3412/tokenscope --enable
hermes gateway restart
# make one chat request, then check rows are written and none dropped
hermes tokenscope status
hermes tokenscope optimise
```

`hermes plugins update`, `disable` and `remove tokenscope` manage it; your ledgers are kept. You can also [have your agent install it](docs/agent-setup.md).

**The context alert is on by default.** It is the one thing TokenScope adds to a request. When a main chat in the `default` profile grows large (120K tokens, again at 150K, or on resuming a large chat after an idle hour), it appends a short note to your next message asking the agent to tell you and write `.hermes-handoff/LATEST.md`. This includes messaging-gateway chats, but not `cron` or `batch` runs. That file is not excluded from Git for you, so add `.hermes-handoff/` to your ignore rules. Turn the alert off with `hermes tokenscope alert off`, or [change its thresholds](docs/context-alert.md).

## How it works

```mermaid
flowchart TD
    A["Agent history<br>Claude Code, Codex, OpenCode†"] -->|ingest| L
    B["Usage events<br>Hermes hooks, OTLP, SDK"] -->|record| L
    L[("Local SQLite ledgers<br>usage metadata")]
    O["Verdicts<br>tests, exit codes, reviews"] --> S[("Outcome store")]
    T["Tool output<br>read at report time, not stored"] --> R
    L --> R["Reports<br>CLI, dashboard, MCP, export"]
    L --> V["Comparisons<br>outcomes, experiment, eval"]
    S --> V
```

On `main`†, reports, the dashboard and MCP tools first read what is new in the files of the agents you have already ingested ([how, and how to switch it off](docs/commands.md#automatic-update)). In the latest release, run `tokenscope init` or `ingest` again to add new usage.

The runtime uses only the Python standard library. TokenScope does not proxy your model traffic.

## Privacy and security

- **Local only.** No telemetry and no outbound connections. The only listeners are `dashboard` and `otlp-receiver`, which you start and which bind to loopback.
- **Metadata in the ledger.** Model, provider, token counts, timings, ids and error codes; no prompts, responses, tool output, file paths or credentials. Some reports read tool output and paths in memory. Outcome labels are stored as you type them. The opt-in [cache-bust diagnosis](docs/cache-bust.md) adds keyed digests and tool names.
- **Your agents' data stays as it is.** TokenScope writes its own ledgers, settings and state, the outcome, experiment and report files you ask for, and an optional handoff file, which it also adds to the clone's `.git/info/exclude`.
- **Reports make no model calls.** `outcome run`, `eval run` and `compress-experiment run` run your commands, which may.
- **Connected agents see what they ask for.** Results returned over MCP or to a plugin skill enter that agent's context, and so reach its model provider.
- **Bounded.** Each ledger has a 64 MiB budget. If it or the live recording queue fills, rows are dropped instead of blocking your chat, and the health commands report it.

Treat ledgers and exports as private: model names and timings still show how you work. Releases carry checksums and [signed build provenance](SECURITY.md#verifying-a-release). See the [security policy](SECURITY.md) and [threat model](docs/threat-model.md).

## Where this is going

The aim is performance engineering for agents: profile, change, verify and keep what works, with task success in every efficiency measure. `main`† adds [one task measured across agents](docs/v2-attribution.md#tasks-across-agents), tool-output findings for Codex and OpenCode, and [following a finding](docs/recommendations.md#following-a-finding) to a verified or rejected result. TokenScope changes nothing itself: you make the change and you revert it. Sources still differ in what they support. See the [roadmap](ROADMAP.md) and the [1.0 issue](https://github.com/bdaly3412/tokenscope/issues/147).

## Contributing

Much of what TokenScope needs most is evidence, not code.

| If you can | Start here |
|---|---|
| Run an agent on Linux or macOS | [Live-test TokenScope](https://github.com/bdaly3412/tokenscope/issues/37), about 15 minutes |
| Check the numbers independently | [Validate it yourself](docs/validate.md), about five minutes on synthetic data |
| Design or run efficiency experiments | [Experiment design](docs/experiment-design.md) and the open experiments above |
| Say where a finding was wrong or useless | [Open an issue](https://github.com/bdaly3412/tokenscope/issues/new/choose); `tokenscope share`† makes a summary without paths, names or free text |
| Add or improve an agent integration | [Request one](https://github.com/bdaly3412/tokenscope/issues/new?template=integration_request.yml) or read the [code map](docs/map/AGENTS.md) |
| Improve the docs or write Python | [Good first issues](https://github.com/bdaly3412/tokenscope/labels/good%20first%20issue), [help wanted](https://github.com/bdaly3412/tokenscope/labels/help%20wanted) and [CONTRIBUTING](CONTRIBUTING.md) |
| Ask a question or share a result | [Discussions](https://github.com/bdaly3412/tokenscope/discussions) |

Five rules keep TokenScope safe to install: standard library only, observe only, unknown is not zero, no money claims, and hooks never block. Thanks to [everyone who has contributed](https://github.com/bdaly3412/tokenscope/graphs/contributors).

## Licence

[Apache License 2.0](LICENSE). Changes are recorded in the [changelog](CHANGELOG.md).
