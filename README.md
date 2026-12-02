# TokenScope

Local-first, observe-only accounting for Hermes agent requests. This is a working observability MVP and offline optimisation laboratory, not a production optimizer. No telemetry service, model call, provider proxy or paid API is required. Tested host: Hermes 0.23.3 on Windows.

## Run from this checkout

```sh
python -m tokenscope.cli --help
python -m tokenscope.cli --db PATH/TO/ledger.sqlite3 stats
python -m tokenscope.cli --db PATH/TO/ledger.sqlite3 context inspect
python -m benchmarks.offline
python -m benchmarks.observer
python -m pytest -q tests
```

`stats` reads an existing ledger. Do not interpret an empty or missing ledger as zero account usage. `doctor` checks database integrity and journal mode. Set the two `TOKENSCOPE_HERMES_*` variables in [the integration instructions](docs/core.md#verification-and-evidence) to run the installed-host tests; dashboard browser checks additionally require the host environment, Playwright and Chromium. No network provider is needed.

## Install and remove

Follow [observer and CLI installation / uninstallation](docs/core.md#install-and-remove) in a disposable profile first. For the dashboard, add the [dashboard extension](docs/dashboard.md#install-user-plugin) to **that same isolated profile** and make this checkout importable to its dashboard process. Use the supported plugin enable/disable CLI, not a replacement production allowlist. The authenticated, read-only local API is `GET /api/plugins/tokenscope/summary`. The API has no cross-profile query parameter. Disable the plugin and restart the isolated host to return to normal execution. Retaining or erasing the separate ledger is a distinct decision.

## What is implemented

- `tokenscope/`, `plugins/hermes/`: asynchronous observer with [retention, disk admission and loss counters](docs/ledger-pilot.md). The CLI and authenticated dashboard distinguish reported zero, unreported fields and partial sums.
- `context inspect`: [fixture-only attribution](docs/context-attribution.md) follows a plain user message across two actual Chat Completions requests. It does not identify CCE, skill or tool provenance or observe normal subscription traffic.
- `lab/`: offline context exposure/debt, prefix analysis, artifact recovery and advisory policies. No runtime enforcement.
- `benchmarks/`: [normal-Observe loopback run](benchmarks/reports/observe-loopback-paired.json), [fixture-attribution comparison](benchmarks/reports/context-loopback-paired.json) and [offline error-anchor experiment](benchmarks/reports/log-error-anchor.json). The separate callback measurement does not represent whole-workload latency. No production or monetary savings claim.

## Limits and release gates

Named CLI selection, authenticated dashboard profile switching, documented disable/rollback and the proposed single-writer storage envelope passed offline. This is a working **local Observe MVP**, not a validated subscription pilot: the idle-host latency gate remains open and no independent all-attempt denominator was found for the proposed DirectSDK pilot. Account quota and spend, provider billing reconciliation, CCE provenance and non-Chat transport attribution remain unverified or out of scope. Live subscription use requires separate written approval. Observe is the only live mode.

[Architecture](docs/architecture.md) · [Environment audit](docs/environment-audit.md) · [Integration matrix](docs/integration-capabilities.md) · [Source audit](docs/research.md) · [Competitive analysis](docs/competitive-analysis.md) · [Security boundaries](docs/threat-model.md) · [Implementation and rollout gates](docs/implementation-plan.md)
