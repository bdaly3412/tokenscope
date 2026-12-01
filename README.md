# TokenScope

Local-first, observe-only accounting for Hermes agent requests. This is a working observability MVP and offline optimisation laboratory, not a production optimizer. No telemetry service, model call, provider proxy or paid API is required. Tested host: Hermes 0.23.3 on Windows.

## Run from this checkout

```sh
python -m tokenscope.cli --help
python -m tokenscope.cli --db PATH/TO/ledger.sqlite3 stats
python -m benchmarks.offline
python -m benchmarks.observer
python -m pytest -q tests
```

`stats` reads an existing ledger. Do not interpret an empty or missing ledger as zero account usage. `doctor` checks database integrity and journal mode. Set the two `TOKENSCOPE_HERMES_*` variables in [the integration instructions](docs/core.md#verification-and-evidence) to run the installed-host tests; dashboard browser checks additionally require the host environment, Playwright and Chromium. No network provider is needed.

## Install and remove

Follow [observer and CLI installation / uninstallation](docs/core.md#install-and-remove) in a disposable profile first. For the dashboard, add the [dashboard extension](docs/dashboard.md#install-user-plugin) to **that same isolated profile** and make this checkout importable to its dashboard process. Use the supported plugin enable/disable CLI, not a replacement production allowlist. The authenticated, read-only local API is `GET /api/plugins/tokenscope/summary`. The API has no cross-profile query parameter. Disable the plugin and restart the isolated host to return to normal execution. Retaining or erasing the separate ledger is a distinct decision.

## What is implemented

- `tokenscope/`, `plugins/hermes/`: bounded asynchronous observer, versioned WAL ledger, deduplicated request attempts, cache/reasoning subset accounting, explicit task bindings and labelled fallbacks. CLI reports and export; dashboard shows task rows, composition and coverage.
- `lab/`: standalone deterministic libraries for estimated context exposure/debt, prefix change detection, opt-in scoped artifact storage and recovery, advisory routing, cost allocation, soft budgets and repeated failures. They use caller-supplied inputs; **not connected to live enforcement or live prompt provenance**.
- `benchmarks/`: reproducible local fixtures. [Captured host telemetry](benchmarks/reports/hermes-loopback.json) comes from an actual isolated Hermes turn against a deterministic fixture. [Error-anchor benchmark](benchmarks/reports/log-error-anchor.json) measures representation bytes and diagnostic recovery. [Callback benchmark](benchmarks/reports/callback.json) measures enqueue latency, not total workload latency. No production or monetary savings claim.

## Limits and release gates

Active profiles, real subscription quotas, SKU prices and account spend are not collected. Standalone Claude Code, Codex and OpenCode adapters, live context attribution, tool spans, lifecycle/outcome tracking, bounded ledger retention, approved enforcement/rollback and eight-workflow live benchmarking are not delivered. Repeated writes after storage failure, shutdown loss, per-field partial usage, the effect of host profile switching and long-term disk growth require additional work. No production deployment or public-release approval. Production rollout is gated on measured success-adjusted outcomes, capture rate, reconciliation, latency and independent review.

[Architecture](docs/architecture.md) · [Environment audit](docs/environment-audit.md) · [Integration matrix](docs/integration-capabilities.md) · [Source audit](docs/research.md) · [Competitive analysis](docs/competitive-analysis.md) · [Security boundaries](docs/threat-model.md) · [Implementation and rollout gates](docs/implementation-plan.md)
