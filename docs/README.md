# Documentation index

New here? Read the [quick start](quickstart.md), then [everyday use](everyday-use.md). Every command is in the [command reference](commands.md).

## Start

- [quickstart.md](quickstart.md): `tokenscope init`, the first command to run, and what it prints.
- [install.md](install.md): install, update and uninstall, for every agent; where the ledger is stored.
- [agent-setup.md](agent-setup.md): prompts that let your coding agent install the Hermes plugin.
- [everyday-use.md](everyday-use.md): the daily commands, how long calls are kept, limits and study mode.
- [demo.md](demo.md): `demo`, synthetic data to try everything on.
- [validate.md](validate.md): check the numbers yourself in about five minutes, and share the result.
- [troubleshooting.md](troubleshooting.md): symptoms, causes and fixes.

## Agents and data sources

- [claude-code.md](claude-code.md), [codex.md](codex.md), [opencode.md](opencode.md): what is read from each agent's files, and what it cannot show.
- [core.md](core.md): the Hermes observer: what it records, install, removal, verification.
- [context-alert.md](context-alert.md): the Hermes context alert, its settings and the handoff note.
- [otel.md](otel.md): `ingest otlp` and the loopback `otlp-receiver`.
- [sdk.md](sdk.md): `tokenscope.sdk` and `record`, for any other agent.
- [plugins.md](plugins.md): the Claude Code and Codex plugins: hooks and skills.
- [mcp.md](mcp.md): `mcp`, the reports as tools for an agent.
- [statusline.md](statusline.md): `statusline`, one line for Claude Code's status bar.

## Reports

- [commands.md](commands.md): every command, and the automatic update of agent usage.
- [recommendations.md](recommendations.md): `optimise`: what to change, why, and how to check it.
- [profile.md](profile.md): `profile`: where the context went, repeated reads, costly sessions.
- [composition.md](composition.md): `composition`: what a request's context is made of.
- [session.md](session.md): `session ID`, why one session was heavy, and two sessions side by side.
- [v2-attribution.md](v2-attribution.md): `tools`, `waste`, `projects`, `windows`, `today`, `week` and tasks across agents.
- [round-trips.md](round-trips.md): `tools --round-trips`: what a tool result costs after it returned.
- [projects.md](projects.md): which project a session belongs to.
- [history.md](history.md): `history`: is my agent more efficient than last month?
- [anomalies.md](anomalies.md): `anomalies`: unusual days and sessions, per project if you like.
- [latency.md](latency.md): `latency`: time to first chunk, output speed and duration.
- [cache-bust.md](cache-bust.md): `cachebust`: which part of a request broke the prompt cache.
- [dashboard-standalone.md](dashboard-standalone.md): `dashboard`, the local web page.
- [dashboard.md](dashboard.md): the Hermes dashboard tab.
- [report.md](report.md): `report`, one offline HTML file.
- [export.md](export.md): `export` to CSV, JSONL or OTLP/JSON.

## Outcomes, experiments and estimates

- [outcomes.md](outcomes.md): `check` budgets, `outcome` to record results, `outcomes` for cost per verified success.
- [experiments.md](experiments.md): `experiment`: before and after one change, with a worked example.
- [eval.md](eval.md): `eval`: run a task suite, compare two runs, gate CI.
- [compress-experiment.md](compress-experiment.md): `compress-experiment`: compare ways to shorten context.
- [counterfactual.md](counterfactual.md): `counterfactual`: what another model would have cost.
- [routing.md](routing.md): `route`: replay recorded traffic through a routing policy.
- [cache-sim.md](cache-sim.md): `cache-sim`: how much a semantic cache could have served.
- [whatif.md](whatif.md): `whatif`: effect of a few settings on recorded traffic.
- [prices.md](prices.md): an opt-in price sheet for your own scripts; no report uses it.

## How figures are made, and what is proven

- [measurement.md](measurement.md): the rules: unknown is not zero, bounds, claims and data health.
- [source-overlap.md](source-overlap.md): one request recorded by two sources.
- [evidence.md](evidence.md): what is verified and what is not, plus limitations.
- [experiment-design.md](experiment-design.md): what the paired experiments can show, and the sample sizes they need.
- [threat-model.md](threat-model.md): what could go wrong and what stops it.
- [performance.md](performance.md): how fast the reports are.

## For contributors

- [map/AGENTS.md](map/AGENTS.md): the code map: which files own each part and what else a change hits.
- [architecture.md](architecture.md): design decisions.
- [ci.md](ci.md): what CI runs for a change, and how releases are verified.
- [dashboard-v2-api.md](dashboard-v2-api.md): the backend contract of the dashboard tab.
- [dashboard-redesign.md](dashboard-redesign.md): how the dashboard's design was chosen and built.
- [tracker.md](tracker.md): decisions taken, and test runs up to v0.4.
- [catalog-submission.md](catalog-submission.md): the entry for the Hermes plugin catalog.
- [experiment-protocols.md](experiment-protocols.md): the batching, compression and focused-agent experiments: not run, awaiting approval.
- [counterfactual-design.md](counterfactual-design.md): comparing broad, compressed and focused setups: design only.

## Records of earlier work

These describe a date, not the product today.

- Pilot, December 2026: [results](pilot-report.md) (PASS), [plan](subscription-pilot.md), [operator steps](pilot-runbook.md), [daily check](pilot-check.md), [ledger evidence](ledger-pilot.md).
- Hermes fixtures: [context attribution](context-attribution.md), [DirectSDK route](directsdk-route.md).
- `optimise` on a real setup: [validation](recommendations-validation.md).
- Performance work: [v0.8.2](performance-report-v0.8.2.md), [v0.9.0](performance-report-v0.9.0.md).
- Research and planning: [public research](research.md), [competitive analysis](competitive-analysis.md) and [its December update](research/2026-12-11-competitive.md), [integration capabilities](integration-capabilities.md), [environment audit](environment-audit.md), [release gates](implementation-plan.md).
