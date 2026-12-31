# effects: which cards to open before a change

A catalog only: each card's **If you change this** holds the detail. If this table and a card disagree, fix the card.

| If you are changing | Open |
|---|---|
| the ledger schema, a column or retention | [ledger](../objects/ledger/ledger.md), [loaders](../objects/ledger/loaders.md), [observer](../objects/ledger/observer.md), [history](../objects/reports/history.md), [statusline](../objects/surfaces/statusline.md), [demo-and-pilot](../objects/delivery/demo-and-pilot.md) |
| what Hermes hooks record | [observer](../objects/ledger/observer.md), [ledger](../objects/ledger/ledger.md), [observe-a-call](../processes/observe-a-call.md) |
| the `usage.v1` event or OTLP attributes | [sdk-and-otel](../objects/ingest/sdk-and-otel.md), [claude-code](../objects/ingest/claude-code.md), [codex](../objects/ingest/codex.md), [opencode](../objects/ingest/opencode.md), [export-share](../objects/reports/export-share.md) |
| an ingest adapter or a new agent | [claude-code](../objects/ingest/claude-code.md), [codex](../objects/ingest/codex.md), [opencode](../objects/ingest/opencode.md), [hooks-and-init](../objects/ingest/hooks-and-init.md), [cli](../objects/surfaces/cli.md), [ingest-other-agents](../processes/ingest-other-agents.md), [sdk-and-otel](../objects/ingest/sdk-and-otel.md), [mcp](../objects/surfaces/mcp.md), [export-share](../objects/reports/export-share.md), [recommendations](../objects/reports/recommendations.md) |
| weighted units or unknown-usage handling | [usage-reports](../objects/reports/usage-reports.md), [health](../objects/reports/health.md), [recommendations](../objects/reports/recommendations.md), [gates-outcomes](../objects/reports/gates-outcomes.md), [profiler](../objects/reports/profiler.md), [cost-what-if](../objects/reports/cost-what-if.md) |
| a USD price or a model multiplier | [cost-what-if](../objects/reports/cost-what-if.md), [usage-reports](../objects/reports/usage-reports.md) |
| which project a session belongs to | [usage-reports](../objects/reports/usage-reports.md), [history](../objects/reports/history.md), [eval-and-experiments](../objects/experiments/eval-and-experiments.md), [recommendations](../objects/reports/recommendations.md), [tasks](../objects/reports/tasks.md) |
| a recommendation or finding field | [recommendations](../objects/reports/recommendations.md), [finding-lifecycle](../objects/experiments/finding-lifecycle.md), [export-share](../objects/reports/export-share.md), [mcp](../objects/surfaces/mcp.md), [hermes-tabs](../objects/surfaces/hermes-tabs.md), [standalone-dashboard](../objects/surfaces/standalone-dashboard.md) |
| before/after verdicts or what is kept after rows expire | [eval-and-experiments](../objects/experiments/eval-and-experiments.md), [history](../objects/reports/history.md), [finding-lifecycle](../objects/experiments/finding-lifecycle.md) |
| the outcomes store, its lock or price factors | [gates-outcomes](../objects/reports/gates-outcomes.md), [cost-what-if](../objects/reports/cost-what-if.md), [context-alert](../objects/surfaces/context-alert.md), [eval-and-experiments](../objects/experiments/eval-and-experiments.md) |
| what belongs to a task, or its cost | [tasks](../objects/reports/tasks.md), [gates-outcomes](../objects/reports/gates-outcomes.md), [ledger](../objects/ledger/ledger.md), [measurement](../objects/reports/measurement.md) |
| a command name, flag or JSON output | [cli](../objects/surfaces/cli.md), [health](../objects/reports/health.md), [mcp](../objects/surfaces/mcp.md), [agent-plugins](../objects/surfaces/agent-plugins.md), [statusline](../objects/surfaces/statusline.md) (and `schemas/`) |
| a dashboard page | [hermes-tabs](../objects/surfaces/hermes-tabs.md), [standalone-dashboard](../objects/surfaces/standalone-dashboard.md) |
| what a context is made of, or how calls are split into contexts | [composition](../objects/reports/composition.md), [claude-code](../objects/ingest/claude-code.md), [codex](../objects/ingest/codex.md), [opencode](../objects/ingest/opencode.md), [cache-analysis](../objects/reports/cache-analysis.md) |
| alert thresholds or handoff files | [context-alert](../objects/surfaces/context-alert.md), [usage-reports](../objects/reports/usage-reports.md), [context-alert flow](../processes/context-alert.md) |
| the Claude Code or Codex plugins | [agent-plugins](../objects/surfaces/agent-plugins.md), [hooks-and-init](../objects/ingest/hooks-and-init.md) |
| versions, packaging or CI | [release-and-ci](../objects/delivery/release-and-ci.md), [release](../processes/release.md) |

Pointing in from outside the repository, and silent when broken: installed Claude Code and Codex plugins
(hook command lines), users' `statusLine` and MCP settings, the Hermes plugin loader, and marketplaces that follow
the default branch. See [agent-plugins](../objects/surfaces/agent-plugins.md), [cli](../objects/surfaces/cli.md).
