# Evidence: what is verified and what is not

Moved from the README at v0.2.0. Hermes versions are those tested at the time; v0.2.0 was also checked against installed Hermes v1.0 on Windows (`plugins validate`, `doctor`, `adopt`, the named-profile pilot and the full host test suite).

| Area | Evidence | Limit |
| --- | --- | --- |
| Observer records metadata via Hermes hooks (`post_api_request`, `api_request_error`, `post_auxiliary_call`) | [core.md](core.md#verification-and-evidence): installed Hermes v0.23.3 on Windows, synthetic payloads and a loopback Chat Completions fixture | Not exercised against paid APIs, live Anthropic/Codex traffic or a gateway |
| Per-profile ledger, retention, disk admission, loss counters | [ledger-pilot.md](ledger-pilot.md) | Not a filesystem quota; crash-loss counts are unknown |
| Named-profile selection, dashboard routing, disable/rollback | [ledger-pilot.md](ledger-pilot.md#named-profile-selection-and-rollback-evidence), `tests/offline_install_gate.py` | Disposable offline install only; no production profile |
| Latency overhead | [implementation-plan.md](implementation-plan.md#latency-gate-record); reports in [benchmarks/reports](../benchmarks/reports) | See below |
| Fixture-only context attribution | [context-attribution.md](context-attribution.md) | One plain user message across two loopback requests; no CCE, skill or tool provenance |
| Pilot reconciliation check | [pilot-check.md](pilot-check.md), `tests/test_pilot_check.py` | Offline against fixtures; also run each night of the [live pilot](pilot-report.md) |
| DirectSDK route | [directsdk-route.md](directsdk-route.md) | Offline replay only |
| Per-turn attempt ceiling and operator stop rule for a pinned pilot profile | [pilot-check.md](pilot-check.md#volume-limit-analysis), `tests/test_attempt_bound.py` (11 offline cases; the loopback upstream's own request count is the truth) | An arithmetic upper bound, not an attempt count; it holds only while the profile keeps the pins; read from one Hermes revision |
| Live pilot (all profiles, 2026-12-02 to 04) | [pilot-report.md](pilot-report.md) | **PASS**: 2,214/2,214 accounted successful main calls, 0.00% error on all token classes. Claude route verified; Codex calls in reconciled sessions matched; OpenCode Go observed but not reconcilable. One install-time contention incident, fixed after the pilot (offline regression only). |
| Cost attribution in experiments | [experiment-design.md](experiment-design.md#1-attribution-a-sign-flip-on-real-data): by time window (how 0.10.0 does it), 5 of 12 runs matched per-session ground truth and the direction of the result was reversed; scoped to the session and the arm's own profile, 12 of 12 | One small pilot (four tasks); neither difference was statistically significant. Re-running it needs private run files |
| Intervals of paired comparisons | [experiment-design.md](experiment-design.md): at four tasks a nominal 95% bootstrap interval covered about 80%, the paired Student-t interval about 95% | Seeded simulation (`python benchmarks/paired_intervals.py`), not real runs |
| Looking at an experiment every day | [measurement.md](measurement.md#one-look-on-a-fixed-date): where nothing changed, daily looks called the cost lower in 20.6% of experiments and one look in 6.3%. With a decision date, looking daily gives the rate of one look | Seeded simulation (`python benchmarks/experiment_looks.py`), not real use |

Latency results come from a synthetic loopback fixture timing two real `run_conversation` calls, alternating Observe off/on, 240 paired trials after one warm-up. The repeat run ([report](../benchmarks/reports/observe-loopback-idle-240-repeat.json)) gave a median paired change of +0.33% (95% bootstrap interval -0.53% to +1.29%). That host was not idle (85 of 192 CPU windows at or above 15%). A second repeat on an idle host ([report](../benchmarks/reports/observe-loopback-idle-240-repeat2.json)) **passed the predeclared gate**: +0.28% (95% interval -0.30% to +1.57%), with CPU mean 9.5% and 0 of 179 five-minute windows at or above 15%. The earlier 240-pair run gave +0.69% (-0.73% to +1.77%) on a non-idle host. Runs are recorded separately and not pooled. These figures do not describe live provider-path latency.

Not established: account quota or spend, provider billing accuracy, completeness of failed-attempt records, auxiliary-call coverage, live multi-writer or gateway behaviour after the contention fix, CCE provenance, non-Chat transports.

## Limitations

- Latency is measured on a loopback fixture only; there is no live provider-path overhead measurement.
- Totals cover retained, successfully observed events only. They are not billing records or lifetime totals.
- Cannot see a start with no terminal event, retries hidden inside a transport, or surfaces that bypass the hooks.
- Hermes may report canonical zero for an omitted detail; TokenScope cannot repair that.
- The Hermes plugin was live-tested on Windows only; its Linux paths are unit-tested. The [Codex](codex.md#what-reports-read-at-report-time) and [OpenCode](opencode.md#what-reports-read-at-report-time) readers were checked on real sessions from one Linux machine. Nothing tests macOS since 29 December 2026.
- The known install-time hot-reload incident was fixed in [PR #15](https://github.com/bdaly3412/tokenscope/pull/15). Busy health-only writes and housekeeping now defer without counting a loss; event IDs deduplicate overlapping observers. `tests/test_plugin_reload.py` exercises the actual plugin registration and unload callbacks against a held SQLite write lock: exactly one copy of each expected event is saved, the unloaded hook stops accepting events, and the healthy ledger reports no drops or false errors. This is an offline regression, not a retest of a live Hermes gateway. A restart after installation remains the recommended setup; prolonged contention, actual dropped events or shutdown problems are not covered by this no-loss claim.
- Pruning is not secure erasure (`TOKENSCOPE_MAX_BYTES`, `TOKENSCOPE_RETENTION_SECONDS`; see [ledger-pilot.md](ledger-pilot.md)).
