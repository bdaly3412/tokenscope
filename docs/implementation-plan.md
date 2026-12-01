# Release gates and decision log

1. **Discovery:** record source/version evidence and unsupported surfaces separately. Prefer observer events, host dashboard auth, tool discovery and CCE over replacements. No fork.
2. **Observe validation:** per-field coverage, lock/crash recovery and replay retention exercised. [Named-profile evidence](ledger-pilot.md#named-profile-selection-and-rollback-evidence) verifies `-p`, sticky selection, authenticated secondary-profile API routing, fail-closed invalid/stale selectors, and — in a self-contained offline install — the supported launcher with real browser profile selection in both directions, the documented `plugins disable tokenscope` transaction, file removal and replay. The [proposed single-writer storage envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) passed at 240 requests/day, 60 per burst. Production ACLs and physical disk-full/power-loss behaviour remain unverified.
3. **Attribution:** one two-request loopback replay of a Chat user message is verified. CCE provenance and multimodal/other transport attribution remain unavailable. No stable fingerprint across unrelated scopes; no efficiency KPIs without trustworthy outcomes.
4. **Shadow:** offline artifact library/diagnostic fixture available. Extend critical-line preservation and add policy exclusions, retention/ACL checks, quality outcomes and retrieval-cost estimates before connecting to a runtime transform. No automatic cache for mutable commands.
5. **Performance gate: criterion met on a non-idle host.** The independent fixed 240-pair [`--observe-idle` report](../benchmarks/reports/observe-loopback-idle-240.json) gives a median paired change of +0.69% (95% interval −0.73% to +1.77%); the upper bound is below +2%. The predeclared idle-host precondition was **not** met: an unrelated user workload ran on the host throughout, so this is not an idle-host pass. The earlier 80-pair run (+0.64%, interval −1.22% to +2.91%) is not pooled. Neither run measures real-provider or production overhead.
6. **Isolated subscription pilot: no-go for now; approval not yet requested.** Dashboard switching, the documented disable transaction, rollback and replay, and the 240 requests/day / 60 per burst storage envelope (zero drops) have passed offline (full suite: 89 passed, 0 failed, 0 skipped). The latency interval (upper bound +1.77%) was measured on a non-idle host, so the predeclared idle-host precondition is unmet. Repeat the fixed 240-pair run once on an otherwise idle host; only if it also stays below +2% request separate approval for one isolated Observe-only subscription profile with fixture attribution off, to check request coverage, reconciliation on complete records, duplicate handling, latency and unchanged workload outputs. Before any expansion, require ≥95% coverage on the claimed route, <1% reconciliation error on complete records, no duplication, overhead <2%, and no workload-output regression. Missing evidence fails the gate. Production changes or behaviour-changing policies require separate approval.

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

### 240-pair run (Hermes `caafe5389a`, `--observe-idle`)

An earlier 240-pair background run was lost before producing a report (process gone, `.partial` file empty); a first relaunch failed on its first arm because the wrong interpreter (no `ruamel`) was supplied. Neither produced timings. The reported run used the installed Hermes venv as `TOKENSCOPE_HERMES_PYTHON` and was not stopped, extended or inspected before completion.

| Arm | Median (ms) | Nearest-rank p95 (ms) |
| --- | ---: | ---: |
| Off | 1,015.41 | 1,382.21 |
| Normal Observe | 1,029.61 | 1,357.65 |

240 measured pairs after one discarded warm-up, alternating off/on and on/off (verified from the samples), fresh disposable homes, fixture attribution disabled, 480 verified requests and 480 outputs per arm. Median paired change +6.34 ms (+0.69%); descriptive p95 of paired percentage changes +27.16%. 95% percentile bootstrap interval (10,000 resamples, seed 0): −0.73% to +1.77%. Timing covers both `run_conversation` calls including local HTTP and concurrent writer cost; it excludes child/agent setup, plugin unload, final drain and report generation. No callback timing is cited from this run. **Caveat:** the host was not idle (a concurrent unrelated task), the large p95 reflects that noise, and the result is for the guarded loopback workload only.

Reproduce (from the TokenScope repo, with `TOKENSCOPE_HERMES_SOURCE` set to the installed `hermes-agent` and `TOKENSCOPE_HERMES_PYTHON` to the installed Hermes venv's `python.exe`): `python -m benchmarks.context --observe-idle > observe-loopback-idle-240.json`. Use an otherwise idle host.
