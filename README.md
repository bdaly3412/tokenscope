# TokenScope

An observe-only token and usage ledger for [Hermes Agent](https://hermes-agent.nousresearch.com/docs), with a read-only reporting CLI, a dashboard tab, an offline reconciliation check and an offline experiment library. It records what Hermes reports about each model request, locally, and does nothing else to the request path.

**Status: Observe MVP, validated in a three-day live pilot on real everyday work ([report](docs/pilot-report.md)): 2,214 of 2,214 Hermes-accounted model calls captured with 0.00% token error, at no added usage. Not a production optimizer.** Observe is the only live mode. Licensed under Apache-2.0.

## Why

Hermes sessions can make many model calls, including retries and auxiliary calls, and the usage numbers are spread over provider-specific shapes. A single trustworthy local record of "what Hermes reported, per request, per profile" is a prerequisite for any later question about context size or cost. TokenScope builds that record first and is deliberately explicit about where it is partial: a missing usage field is stored as `NULL`, never as zero, and a missing ledger is never read as "no usage".

It does not claim savings or efficiency gains. The docs disclaim both.

## What is verified and what is not

| Area | Evidence | Limit |
| --- | --- | --- |
| Observer records metadata via Hermes hooks (`post_api_request`, `api_request_error`, `post_auxiliary_call`) | [core.md](docs/core.md#verification-and-evidence): installed Hermes v0.23.3 on Windows, synthetic payloads and a loopback Chat Completions fixture | Not exercised against paid APIs, live Anthropic/Codex traffic or a gateway |
| Per-profile ledger, retention, disk admission, loss counters | [ledger-pilot.md](docs/ledger-pilot.md) | Not a filesystem quota; crash-loss counts are unknown |
| Named-profile selection, dashboard routing, disable/rollback | [ledger-pilot.md](docs/ledger-pilot.md#named-profile-selection-and-rollback-evidence), `tests/offline_install_gate.py` | Disposable offline install only; no production profile |
| Latency overhead | [implementation-plan.md](docs/implementation-plan.md#latency-gate-record); reports in [benchmarks/reports](benchmarks/reports) | See below |
| Fixture-only context attribution | [context-attribution.md](docs/context-attribution.md) | One plain user message across two loopback requests; no CCE, skill or tool provenance |
| Pilot reconciliation check | [pilot-check.md](docs/pilot-check.md), `tests/test_pilot_check.py` | Offline against fixtures; it has not been run on a live pilot |
| DirectSDK route | [directsdk-route.md](docs/directsdk-route.md) | Offline replay only |
| Per-turn attempt ceiling and operator stop rule for a pinned pilot profile | [pilot-check.md](docs/pilot-check.md#volume-limit-analysis), `tests/test_attempt_bound.py` (11 offline cases; the loopback upstream's own request count is the truth) | An arithmetic upper bound, not an attempt count; it holds only while the profile keeps the pins; read from one Hermes revision |
| Live pilot (all profiles, 2026-12-02 to 04) | [pilot-report.md](docs/pilot-report.md) | **PASS**: 2,214/2,214 accounted successful main calls, 0.00% error on all token classes. Claude route verified; Codex calls in reconciled sessions matched; OpenCode Go observed but not reconcilable. One open install-time race. |

Latency results come from a synthetic loopback fixture timing two real `run_conversation` calls, alternating Observe off/on, 240 paired trials after one warm-up. The repeat run ([report](benchmarks/reports/observe-loopback-idle-240-repeat.json)) gave a median paired change of +0.33% (95% bootstrap interval -0.53% to +1.29%). That host was not idle (85 of 192 CPU windows at or above 15%). A second repeat on an idle host ([report](benchmarks/reports/observe-loopback-idle-240-repeat2.json)) **passed the predeclared gate**: +0.28% (95% interval -0.30% to +1.57%), with CPU mean 9.5% and 0 of 179 five-minute windows at or above 15%. The earlier 240-pair run gave +0.69% (-0.73% to +1.77%) on a non-idle host. Runs are recorded separately and not pooled. These figures do not describe live provider-path latency.

Not established: account quota or spend, provider billing accuracy, completeness of failed-attempt records, auxiliary-call coverage, multi-writer or gateway behaviour, CCE provenance, non-Chat transports.

## Quick start

Requirements: Python 3.10 or newer for the CLI (no runtime dependencies); an installed Hermes Agent for the plugin (tested with v0.23.3 on Windows). Use a disposable or named profile first. Full instructions and uninstall: [docs/core.md](docs/core.md#install-and-remove).

```bash
# from a checkout of this repository, Git Bash syntax
export HERMES_HOME="$LOCALAPPDATA/hermes/profiles/<your-test-profile>"
plugin="$HERMES_HOME/plugins/tokenscope"
mkdir -p "$plugin/tokenscope"
cp plugins/hermes/{__init__.py,plugin.yaml} "$plugin/"
cp tokenscope/*.py "$plugin/tokenscope/"
hermes -p <your-test-profile> plugins enable tokenscope
# restart that profile's Hermes process so plugin discovery runs
```

Read the ledger (read-only; `--db` goes before the command; outside Hermes set `HERMES_HOME` or pass `--db`):

```bash
python -m tokenscope.cli stats        # or: tokenscope stats, after `pip install .`
python -m tokenscope.cli status       # ledger presence, writer counters, last completion
python -m tokenscope.cli doctor       # also checks WAL mode and SQLite integrity
python -m tokenscope.cli task inspect 'hermes:<task id>'
python -m tokenscope.cli task export --unallocated > unallocated.json
python -m tokenscope.cli context inspect   # fixture-only attribution
```

Day-to-day usage and rollback: [docs/everyday-use.md](docs/everyday-use.md).

## Dashboard

A tab in `hermes dashboard` that shows `tokenscope.core.summary()` for the current profile's ledger, through one authenticated read-only route (`GET /api/plugins/tokenscope/summary`) with no cross-profile query parameter. It labels reported zero, unreported fields and partial sums differently. Install steps: [docs/dashboard.md](docs/dashboard.md#install-user-plugin). Verified only on a disposable isolated dashboard, not a production install.

## Pilot check

`tokenscope pilot-check` compares Hermes-accounted successful main calls (`state.db` `sessions.api_call_count`) with the ledger for closed sessions, opening both databases read-only. Exit code 0 is pass, 1 fail, 2 no evidence or input error. Details and verdict rules: [docs/pilot-check.md](docs/pilot-check.md).

```bash
python -m tokenscope.cli pilot-check --state-db <state.db> --ledger <ledger.sqlite3> --day YYYY-MM-DD
python -m tokenscope.cli pilot-check --state-db <state.db> --ledger <ledger.sqlite3> --day YYYY-MM-DD --stop-rule
```

`--stop-rule` adds an informational operator stop-rule section. It contains an upper bound on upstream requests for a profile that pins `agent.max_turns`, `agent.api_max_retries`, `agent.auto_recovery_cycles: 0` and an empty fallback chain. The section never changes the verdict.

## Architecture

- `plugins/hermes/`: the Hermes plugin entry point; registers the hooks.
- `tokenscope/core.py`: SQLite ledger schema, projection of usage into canonical fields, summary, admission and retention.
- `tokenscope/observer.py`: nonblocking queue and a single writer worker per process.
- `tokenscope/cli.py`: read-only JSON CLI. `tokenscope/pilot_check.py`: reconciliation check. `tokenscope/context.py`: fixture-only attribution.
- `dashboard/`: Hermes dashboard extension (manifest, API route, plain JS page).
- `lab/`: offline context-exposure, prefix, artifact and advisory-policy library. It has no runtime enforcement and is not connected to Hermes.
- `benchmarks/`: loopback and callback benchmarks with committed reports in `benchmarks/reports/`.

More: [architecture](docs/architecture.md), [integration matrix](docs/integration-capabilities.md). Full list: [docs/README.md](docs/README.md).

## Safety model

- Observe only. TokenScope does not change prompts, responses, routing, retries, cache settings or tools, and makes no provider calls.
- It reads hook metadata, never request or response bodies, and does not read credentials.
- Data stays local in `<profile>/tokenscope/ledger.sqlite3`. Nothing is sent anywhere. IDs, model names and timings are metadata, not anonymous data; treat exports accordingly.
- The callback never waits on SQLite. When the queue is full the incoming row is dropped and counted. Defaults: 64 MiB disk admission budget and a seven-day replay window (`TOKENSCOPE_MAX_BYTES`, `TOKENSCOPE_RETENTION_SECONDS`; see [ledger-pilot.md](docs/ledger-pilot.md)). Pruning is not secure erasure.
- Rollback is `plugins disable`, then removing the profile's `plugins/tokenscope/` directory. The ledger is kept or deleted separately.
- Threat model and its open items: [docs/threat-model.md](docs/threat-model.md). The regression tests are not a penetration test.

## Limitations

- Latency is measured on a loopback fixture only; there is no live provider-path overhead measurement.
- Totals cover retained, successfully observed events only. They are not billing records or lifetime totals.
- Cannot see a start with no terminal event, retries hidden inside a transport, or surfaces that bypass the hooks.
- Hermes may report canonical zero for an omitted detail; TokenScope cannot repair that.
- Tested on one host (Windows, Hermes v0.23.3). Other versions and platforms are untested.
- The subscription pilot is designed but has not been run; live subscription use needs separate written approval.

## Tests

```bash
# fast, no Hermes needed
UV_OFFLINE=1 uv run --no-project --with pytest --with fastapi --with httpx \
  python -m pytest -q -p no:cacheprovider tests/test_core.py tests/test_lab.py tests/test_lab_policy.py
```

Installed-host tests skip unless `TOKENSCOPE_HERMES_SOURCE` and `TOKENSCOPE_HERMES_PYTHON` are set; dashboard browser checks also need Playwright and Chromium. See [core verification](docs/core.md#verification-and-evidence). Benchmarks: `python -m benchmarks.offline`, `python -m benchmarks.observer`.

## Project status and licence

Observe is live-capable and verified only as above. The idle-host latency gate has passed. The three-day live pilot passed ([report](docs/pilot-report.md)). Open: a hot-reload race when installing into a running gateway.

Licensed under the [Apache License, Version 2.0](LICENSE).
