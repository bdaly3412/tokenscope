# Release gates and decision log

1. **Discovery:** record source/version evidence and unsupported surfaces separately. Prefer observer events, host dashboard auth, tool discovery and CCE over replacements. No fork.
2. **Observe validation:** per-field coverage, lock/crash recovery and replay retention exercised. [Named-profile evidence](ledger-pilot.md#named-profile-selection-and-rollback-evidence) verifies `-p`, sticky selection, dedicated dashboards, authenticated secondary-profile API routing, fail-closed invalid/stale selectors and file-removal rollback. The documented package-manager disable transaction remains open; browser-selector and managed-launcher coverage are separate. The [proposed single-writer storage envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) passed at 240 requests/day, 60 per burst. Production ACLs and physical disk-full/power-loss behaviour remain unverified.
3. **Attribution:** one two-request loopback replay of a Chat user message is verified. CCE provenance and multimodal/other transport attribution remain unavailable. No stable fingerprint across unrelated scopes; no efficiency KPIs without trustworthy outcomes.
4. **Shadow:** offline artifact library/diagnostic fixture available. Extend critical-line preservation and add policy exclusions, retention/ACL checks, quality outcomes and retrieval-cost estimates before connecting to a runtime transform. No automatic cache for mutable commands.
5. **Performance gate: unresolved.** The [normal-Observe loopback report](../benchmarks/reports/observe-loopback-paired.json) gives a median paired change of +0.64% (95% interval −1.22% to +2.91%). The upper bound exceeds +2%; this neither passes the gate nor establishes overhead above 2%.
6. **Isolated subscription pilot: no-go.** Before requesting approval, verify the supported dashboard mode and full rollback for the intended profile, meet the loopback overhead gate, and inspect storage behaviour under the intended workload. Obtain explicit quota authorization before starting. If authorized later, use only one isolated profile with fixture capture disabled. Before any expansion, require ≥95% coverage on the claimed route, <1% reconciliation error on complete records, no duplication, overhead <2%, and no workload-output regression. Missing evidence fails the gate. Production changes or behaviour-changing policies require separate approval.

## Normal-Observe benchmark protocol

With the [installed Hermes paths](core.md#verification-and-evidence) set, run from the repository root:

```sh
python -m benchmarks.context --observe
python -m benchmarks.context --observe-idle
python -m benchmarks.observer
```

Predeclared protocol: discard one warm-up pair, then run 80 measured pairs, alternating off/on and on/off. Use fresh disposable homes for every arm. Do not extend or stop on a promising interval; abort on a failed correctness check. Each arm must return both expected outputs, issue exactly two guarded loopback Chat requests, and replay the expected physical slot. Normal Observe must write two request rows, without fixture attribution. Report arm medians and nearest-rank p95s, the median paired percentage change `(on - off) / off × 100`, and the two-sided 95% percentile bootstrap interval over paired changes (10,000 resamples, seed 0). The gate requires the interval's upper bound to be strictly below +2%.

`--observe-idle` predeclares a fresh **240-pair** run after one discarded warm-up pair on a host reserved from other test workloads. All other checks and the stopping rule are unchanged. Do not pool the new run with the 80-pair run or stop based on the measured interval.

Elapsed time covers both real `run_conversation` calls, including local HTTP and any concurrent writer cost on the timed path. It excludes child and agent setup, plugin unload, final drain, and report generation. A separate enqueue-vs-no-op callback microbenchmark does not measure workload latency. Neither result verifies real-provider overhead, production storage behaviour, or savings.

### Windows results (Hermes `caafe5389a`)

| Arm | Median (ms) | Nearest-rank p95 (ms) |
| --- | ---: | ---: |
| Off | 969.12 | 1,143.31 |
| Normal Observe | 975.86 | 1,150.94 |

All 80 measured pairs passed with 160 verified requests and 160 outputs per arm. The paired latency change was +6.08 ms at the median (+0.64%); the descriptive p95 of paired percentage changes was +19.42%. The host was not otherwise idle (local profile verification overlapped part of the run). This is a result for the guarded loopback workload on one host, not a production overhead estimate. A future gate experiment should reserve an otherwise idle host and predeclare its sample size and stopping rule; do not extend this run after seeing its interval.

The [separate callback run](../benchmarks/reports/observe-pilot-callback.json) captured 80/80 enqueues after drain, with a +5.6 µs paired median and +7.5 µs paired p95 versus no-op.
