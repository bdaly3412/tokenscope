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
  Claude Code · Codex · Hermes Agent · OpenTelemetry GenAI · your own agent
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#everyday-commands">Commands</a> ·
  <a href="#install">Install</a> ·
  <a href="#evidence">Evidence</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="#contributing">Contributing</a>
</p>

TokenScope is a local, open-source profiler for the token usage, context waste and prompt-cache behaviour of AI agents. It reads the usage records your agents already keep, shows where the tokens and context went, and ranks what to change first. It answers questions such as:

- Which tool results are large, and how often are they sent again?
- Which sessions, models and projects used the most, and did the prompt cache hold?
- What does a task that passed its check cost, failed attempts included?

It does not give a bill or your plan's quota, and no finding has yet been shown to lower cost per success: [what is established and what is not](#evidence).

## Quick start

With [uv](https://docs.astral.sh/uv/) there is nothing to install, and no account or API key:

```bash
# Record usage from your agents' history
uvx --from tokenscope-ai tokenscope init

# Your first findings: what to change, and how to check it
uvx --from tokenscope-ai tokenscope optimise --source all
```

**No agent history to hand?** Explore a synthetic one:

```bash
uvx --from tokenscope-ai tokenscope demo --out ts-demo
uvx --from tokenscope-ai tokenscope optimise --home ts-demo --source hermes
uvx --from tokenscope-ai tokenscope dashboard --home ts-demo
```

`init` reads Claude Code and Codex history without modifying it and finds any Hermes ledgers. It copies usage metadata (model, token counts, timestamps, ids), never prompts or replies; `init --dry-run` writes nothing. If the report lists no findings, that is a result: there was too little recorded to support one.

To keep the command, run `uv tool install tokenscope-ai`, then type just `tokenscope`. Without uv: `pipx run --spec tokenscope-ai tokenscope init`. More: [the first run explained](docs/quickstart.md) · [where the ledger is stored](docs/install.md#uninstall) · [how long rows are kept](docs/everyday-use.md#retention-and-limits).

This page describes the published release, 0.10.0. What only the main branch has is in one place, [New on main](#new-on-main). The pages under `docs/` describe the main branch.

<p align="center">
  <a href="docs/img/dashboard-overview.png"><img src="docs/img/dashboard-overview.png" alt="TokenScope dashboard: 117M tokens in 14 days, how full the chat of each of three agents is, and a timeline of usage by agent, cache use and sessions per day, with one day read out beside it" width="900"></a>
  <br>
  <sub><code>tokenscope dashboard</code>, as on the main branch, on synthetic data. No real usage.</sub>
</p>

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

**A cheaper run that fails the task is not an improvement.** The number that matters is **weighted units per verified success**: everything your tasks used, failed ones included, divided by the number that passed your check.

```bash
# 1. Record how each task ended: a check's exit code, or your own verdict
# <session-id> is the agent's own id, or the short one that `tokenscope sessions` prints
tokenscope outcome run --session <session-id> -- pytest -q
tokenscope outcome record --id fix-142 --passed --session <session-id>

# 2. Note the moment you change one thing
tokenscope experiment start cap-output --lever tool_output_limit --from now --profile agent:claude-code

# 3. Once you have done more work, read it in and compare
tokenscope init
tokenscope experiment report cap-output
```

**The full loop needs the main branch until the next release.** In 0.10.0, `outcomes` reports cost per success, but `experiment report` does not read outcomes. The report says `no detectable change` or `unclear` when the data cannot settle it: [a worked example](docs/experiments.md#worked-example), with the session id, Hermes and studies longer than three days.

For controlled comparisons, [`eval`](docs/eval.md) runs a fixed task suite and exits 1 on a regression, so it can gate CI, and [`compress-experiment`](docs/compress-experiment.md) compares context pruning or summarising strategies. Both execute commands you supply, which can call models and spend quota.

## Evidence

| Result | Scope | Source |
|---|---|---|
| **2,214 of 2,214** Hermes-accounted successful main calls captured in closed sessions, with 0.00% token error | Three-day pilot, December 2026, one user's everyday Hermes work, pre-release observer. Checked against Hermes' own record, so it tests capture and storage, not provider metering | [Pilot report](docs/pilot-report.md) |
| Observer changed median run latency by **+0.28%** (95% interval −0.30% to +1.57%) | 240 paired trials, synthetic loopback fixture, idle Windows host. Not live provider latency | [Evidence table](docs/evidence.md) |
| Attributing cost by time window matched per-session ground truth in only **5 of 12** runs and reversed the direction of the result. `eval` and `compress-experiment` in 0.10.0 work that way | One small pilot (four tasks); neither difference was statistically significant | [Experiment design](docs/experiment-design.md) |

**Not yet established:**

- That acting on a TokenScope finding lowers cost per success. The powered experiments are open: [tool batching](https://github.com/bdaly3412/tokenscope/issues/144), [context compression](https://github.com/bdaly3412/tokenscope/issues/145) and [focused versus broad agents](https://github.com/bdaly3412/tokenscope/issues/146).
- Agreement with provider billing or account quota, or capture of calls an agent does not record.
- Live behaviour of the Hermes plugin beyond Windows. CI tests Linux and Windows; macOS is untested.

The rules behind every figure:

- **Unknown is not zero.** A missing token count is stored as unknown.
- **No money claims.** Weighted units are uncached input ×1, cache read ×0.1, cache write ×1.25 and output ×5, times an optional model multiplier. They are a proxy for relative use, not a price or a quota.
- **Estimates stay separate.** [`counterfactual`](docs/counterfactual.md), [`route simulate`](docs/routing.md) and [`cache-sim`](docs/cache-sim.md) are labelled as estimates. Nothing is routed or cached.
- **Association is not proof.** A before-and-after comparison shows what moved, not why.

More: [all evidence and limits](docs/evidence.md) · [measurement rules](docs/measurement.md) · [known gaps before 1.0](https://github.com/bdaly3412/tokenscope/issues/147).

## Supported agents

A † marks what is [new on main](#new-on-main) and not in the release.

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

This is the most each source can provide. What your own data supports is reported per window in `optimise --json` under `capabilities` ([detail](docs/recommendations.md#source-capabilities)). Missing yours? [Request an integration](https://github.com/bdaly3412/tokenscope/issues/new?template=integration_request.yml).

## Everyday commands

A † marks what is [new on main](#new-on-main) and not in the release.

| Command | Answers |
|---|---|
| `optimise` | What should I change first? |
| `profile` | Where did the context go, and which sessions were inefficient? |
| `composition`† | What is the context made of, and which parts repeat, break the cache or show no use? |
| `today`, `week`, `trend`, `anomalies` | What changed, and what is unusual? |
| `history`† | Is my agent more efficient than last month? |
| `sessions`, `models`, `projects` | Which work used the most? |
| `session`† | Why was this one session heavy? |
| `tools`, `waste` | Which results are large, re-sent or read repeatedly? |
| `context` | How full is the latest chat? |
| `outcomes`, `experiment`, `eval` | Did it get cheaper per success? |
| `check` | Is usage within budget? (exit codes for CI and cron) |
| `dashboard`, `report`, `export` | A local web page, offline HTML, or CSV, JSONL and OTLP/JSON |
| `hermes tokenscope status`, `doctor` | Is the ledger healthy, and were any rows dropped? |
| `health`† | Can this data be trusted? Facts and reasons for every ledger |

`profile`, `tools`, `waste` and `optimise` read tool output from Hermes unless you add `--source claude-code` or `--source all`. Run `tokenscope init` again to add new usage. Most reports take `--json`. See the [full command reference](docs/commands.md).

## New on main

These are on the main branch and not in release 0.10.0. To use them, replace `--from tokenscope-ai` with `--from git+https://github.com/bdaly3412/tokenscope`, or run `uv tool install git+https://github.com/bdaly3412/tokenscope`.

| Area | What main adds |
|---|---|
| Commands | [`session`](docs/session.md), [`composition`](docs/composition.md), [`history`](docs/history.md), [`health`](docs/measurement.md#data-health) and `share`, a summary for bug reports without paths, names or free text |
| Sources | [OpenCode](docs/opencode.md), and tool-output findings for [Codex](docs/codex.md). Both readers were checked on real sessions from one Linux machine, by structure and counts |
| Up to date | Reports, the dashboard and MCP tools [first read what is new](docs/commands.md#automatic-update) in the files of agents you have ingested, and use `--source all` by default. `init` ends with the finding to look at first |
| Retention | Calls read from agent files are kept for 90 days, not seven ([settings](docs/everyday-use.md#retention-and-limits)) |
| Dashboard | A [redesigned page](docs/dashboard-standalone.md#layout): one timeline of usage, cache use and sessions, two sessions side by side, before and after a change, and printing |
| MCP | `explain_session`: an agent can ask [why one session was heavy](docs/mcp.md#tools) |
| Scope | `context` covers every agent, not only Hermes. `doctor` without Hermes checks every ledger of the home |
| Measuring | `experiment report` reads outcomes and gives its verdict on [a date fixed in advance](docs/experiments.md#the-decision-date), so looking daily finds no more by chance. `eval` and `compress-experiment` attribute cost by session, not time window, and paired comparisons use a Student-t interval. [One task can be measured across agents](docs/v2-attribution.md#tasks-across-agents), and [a finding followed](docs/recommendations.md#following-a-finding) to a verified or rejected result |
| Missing data | It [counts against the claim](docs/measurement.md#claims): a comparison must hold whatever the missing numbers were. Places where released reports still read a missing count as zero are fixed |

## Install

| You want | Run |
|---|---|
| The CLI and dashboard | `uv tool install tokenscope-ai`, or `pipx install tokenscope-ai` |
| Claude Code to keep the ledger current, plus skills | `claude plugin marketplace add bdaly3412/tokenscope`<br>`claude plugin install tokenscope@tokenscope` |
| The same for Codex | `codex plugin marketplace add bdaly3412/tokenscope`<br>`codex plugin add tokenscope@tokenscope` |
| Your agent to query TokenScope over MCP | `claude mcp add tokenscope -- tokenscope mcp` |
| A Claude Code status line | `tokenscope statusline --print-config` |

The plugins and MCP server need the CLI. A marketplace follows the default branch, so [pin a release](docs/plugins.md#update-and-uninstall) if you want hooks that change only when you choose. Codex runs plugin hooks only after you trust them with `/hooks`. The package is `tokenscope-ai`; `tokenscope` on PyPI is an unrelated project. More: [install, pin, update and remove](docs/install.md) · [MCP](docs/mcp.md) · [troubleshooting](docs/troubleshooting.md).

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

**The context alert is on by default.** It is the one thing TokenScope adds to a request: when a main chat in the `default` profile grows large, it appends a short note to your next message asking the agent to tell you and write `.hermes-handoff/LATEST.md`. Turn it off with `hermes tokenscope alert off`. [When it fires, its thresholds, and keeping that file out of Git](docs/context-alert.md).

You can also [have your agent install it](docs/agent-setup.md), or [try it on one profile first](docs/install.md#hermes-agent).

## How it works

```mermaid
flowchart TD
    A["Agent history<br>Claude Code, Codex, OpenCode (main)"] -->|ingest| L
    B["Usage events<br>Hermes hooks, OTLP, SDK"] -->|record| L
    L[("Local SQLite ledgers<br>usage metadata")]
    O["Verdicts<br>tests, exit codes, reviews"] --> S[("Outcome store")]
    T["Tool output<br>read at report time, not stored"] --> R
    L --> R["Reports<br>CLI, dashboard, MCP, export"]
    L --> V["Comparisons<br>outcomes, experiment, eval"]
    S --> V
```

The runtime uses only the Python standard library. TokenScope does not proxy your model traffic.

## Privacy and security

- **Local only.** No telemetry and no outbound connections. The only listeners are `dashboard` and `otlp-receiver`, which you start and which bind to loopback.
- **Metadata in the ledger.** Model, provider, token counts, timings, ids and error codes; no prompts, responses, tool output, file paths or credentials. Some reports read tool output and paths in memory. Outcome labels are stored as you type them. The opt-in [cache-bust diagnosis](docs/cache-bust.md) adds keyed digests and tool names.
- **Your agents' data stays as it is.** TokenScope writes its own ledgers, settings and state, the files you ask for, and an optional handoff file, which it also adds to the clone's `.git/info/exclude`.
- **Reports make no model calls.** `outcome run`, `eval run` and `compress-experiment run` run your commands, which may.
- **Connected agents see what they ask for.** Results returned over MCP or to a plugin skill enter that agent's context, and so reach its model provider.
- **Bounded.** Each ledger has a 64 MiB budget. If it or the live recording queue fills, rows are dropped instead of blocking your chat, and the health commands report it.

Treat ledgers and exports as private: model names and timings still show how you work. See the [security policy](SECURITY.md), [how to verify a release](SECURITY.md#verifying-a-release) and the [threat model](docs/threat-model.md).

## Contributing

Much of what TokenScope needs most is evidence, not code.

| If you can | Start here |
|---|---|
| Run an agent on Linux or macOS | [Live-test TokenScope](https://github.com/bdaly3412/tokenscope/issues/37), about 15 minutes |
| Check the numbers independently | [Validate it yourself](docs/validate.md), about five minutes on synthetic data |
| Design or run efficiency experiments | [Experiment design](docs/experiment-design.md) and the open experiments [above](#evidence) |
| Say where a finding was wrong or useless | [Open an issue](https://github.com/bdaly3412/tokenscope/issues/new/choose) |
| Improve the docs, write Python or add an agent | [Good first issues](https://github.com/bdaly3412/tokenscope/labels/good%20first%20issue), [CONTRIBUTING](CONTRIBUTING.md) and the [code map](docs/map/AGENTS.md) |
| Ask a question or share a result | [Discussions](https://github.com/bdaly3412/tokenscope/discussions) |

TokenScope changes nothing in your setup itself: you make a change and you revert it. Where the project is going is in the [roadmap](ROADMAP.md). Thanks to [everyone who has contributed](https://github.com/bdaly3412/tokenscope/graphs/contributors).

## Licence

[Apache License 2.0](LICENSE). Changes are recorded in the [changelog](CHANGELOG.md).
