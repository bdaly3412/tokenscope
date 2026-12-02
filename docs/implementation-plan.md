# Release gates and decision log

1. **Discovery:** record source/version evidence and unsupported surfaces separately. Prefer observer events, host dashboard auth, tool discovery and CCE over replacements. No fork.
2. **Observe validation:** per-field coverage, lock/crash recovery and replay retention exercised. [Named-profile evidence](ledger-pilot.md#named-profile-selection-and-rollback-evidence) verifies `-p`, sticky selection, authenticated secondary-profile API routing, fail-closed invalid/stale selectors, and — in a self-contained offline install — the supported launcher with real browser profile selection in both directions, the documented `plugins disable tokenscope` transaction, file removal and replay. The [proposed single-writer storage envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) passed at 240 requests/day, 60 per burst. Production ACLs and physical disk-full/power-loss behaviour remain unverified.
3. **Attribution:** one two-request loopback replay of a Chat user message is verified. CCE provenance and multimodal/other transport attribution remain unavailable. No stable fingerprint across unrelated scopes; no efficiency KPIs without trustworthy outcomes.
4. **Shadow:** offline artifact library/diagnostic fixture available. Extend critical-line preservation and add policy exclusions, retention/ACL checks, quality outcomes and retrieval-cost estimates before connecting to a runtime transform. No automatic cache for mutable commands.
5. **Performance gate: criterion met on a non-idle host.** The independent fixed 240-pair [`--observe-idle` report](../benchmarks/reports/observe-loopback-idle-240.json) gives a median paired change of +0.69% (95% interval −0.73% to +1.77%); the upper bound is below +2%. The predeclared idle-host precondition was **not** met: an unrelated user workload ran on the host throughout, so this is not an idle-host pass. The earlier 80-pair run (+0.64%, interval −1.22% to +2.91%) is not pooled. Neither run measures real-provider or production overhead.
6. **Isolated subscription pilot: no-go; approval not requested.** The [pilot design](subscription-pilot.md) fixes scope (one isolated `ts-pilot` profile, fixture attribution off, one writer, ≤240 main requests/day and ≤60 in any 5 minutes, 75% quota-window stop), pass/fail criteria, independent sources, stop conditions, rollback, retention and the draft approval request. The [idle-host latency gate](#latency-gate-record) remains open: the first preflight timed out, and the later 240-pair repeat completed with an upper bound of +1.29% but exceeded the CPU threshold during measurement. The [counter mapping test](subscription-pilot.md#pre-flight-blockers-offline-before-approval-is-acted-on) found that `sessions.api_call_count` omits failed attempts, leaving criteria 1–2 unverifiable. The Windows suite passed **90 tests, 0 failed, 0 skipped**. Missing evidence fails the gate. Production changes or behaviour-changing policies require separate approval.

## Normal-Observe benchmark protocol

With the [installed Hermes paths](core.md#verification-and-evidence) set, run from the repository root:

```sh
python -m benchmarks.context --observe
python -m benchmarks.context --observe-idle
python -m benchmarks.observer
```

Predeclared protocol: discard one warm-up pair, then run 80 measured pairs, alternating off/on and on/off. Use fresh disposable homes for every arm. Do not extend or stop on a promising interval; abort on a failed correctness check. Each arm must return both expected outputs, issue exactly two guarded loopback Chat requests, and replay the expected physical slot. Normal Observe must write two request rows, without fixture attribution. Report arm medians and nearest-rank p95s, the median paired percentage change `(on - off) / off × 100`, and the two-sided 95% percentile bootstrap interval over paired changes (10,000 resamples, seed 0). The gate requires the interval's upper bound to be strictly below +2%.

`--observe-idle` predeclares a fresh **240-pair** run after one discarded warm-up pair. Reserve the host from other heavy work; wait up to 30 minutes for a 5-minute mean below 15% (10-second CPU samples) before launching. Use a scratch script that starts `typeperf` before launching the installed interpreter, writes benchmark stdout to `.partial` and stderr separately, verifies launch and warm-up progress within two minutes, and renames the report only on exit 0. Keep logging through benchmark exit; a missing boundary sample, a gap over 15 seconds or any 5-minute CPU mean at or above 15% leaves the gate open. All other checks and the stopping rule are unchanged. Do not pool with either earlier run or stop based on the measured interval.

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

## Latency gate record

Runs are recorded separately and never pooled.

| Run | Pairs | Median paired change | 95% bootstrap interval | Host | Verdict |
| --- | ---: | ---: | --- | --- | --- |
| 80-pair `--observe` | 80 | +0.64% | −1.22% to +2.91% | not idle | upper bound ≥ +2% |
| 240-pair `--observe-idle` (2026-12-01) | 240 | +0.69% | −0.73% to +1.77% | not idle (concurrent unrelated task; no load log) | bound met, idle precondition unmet |
| 240-pair `--observe-idle` repeat (2026-12-02, launched 07:53:17 GMT) | **0** | — | — | **not idle** (see below) | **no result** |

**Repeat attempt, 2026-12-02.** The launching shell started the `typeperf` CPU logger (`\Processor(_Total)\% Processor Time`, 10 s samples) but no `benchmarks.context` process ever appeared. Its stdout (`.partial`) and stderr files stayed at 0 bytes, and by 08:39 the shell had only the logger as a child. No pairs ran, so there is no report, no interval and nothing to cite or pool. Over the logged window 07:53:27–08:39:49 GMT (279 samples, no gaps over 15 s), total CPU had mean 14.1%, p95 31.2% and max 38.2%. From 07:53 to about 08:13 the host carried unrelated work (an Axiom power run and a Hermes one-shot), with 5-minute means of 21–31%. Load only stayed below 15% from 08:25:29 onwards. **The host was not idle for the attempted run window**, and that run would not have satisfied the precondition even if it had executed.

### 240-pair repeat preflight, 2026-12-02 (08:59:55–09:29:55 GMT)

The verified leftover launch shell (PID 50128) and its `typeperf` child (PID 2052) were stopped. The next attempt used a scratch script, not a nested login shell. The first five-minute CPU mean was 28.35%; the final five-minute mean was 19.12% (10-second samples). Idle Playwright MCP processes were initially flagged as jobs, then excluded from the job filter without extending the deadline; CPU alone disqualified the initial window. No eligible five-minute window appeared in the 30-minute wait. **The benchmark did not launch** (0 measured pairs), so there is no report, interval, request/output count or benchmark-window CPU log for this repeat. Nothing was pooled.

### Completed 240-pair repeat, 2026-12-02

The scratch runner qualified at **14.83%** in preflight, launched at **10:52:49 GMT**, verified warm-up and measured-pair progress within two minutes, and exited successfully at **11:29:35 GMT**. The [standalone report](../benchmarks/reports/observe-loopback-idle-240-repeat.json) records 240 pairs and verifies 480 loopback requests and 480 outputs per arm from the samples. Off median / p95: **960.86 / 1,153.54 ms**; Observe: **961.41 / 1,142.63 ms**. Median paired change **+0.33%**, with a 95% bootstrap interval of **−0.53% to +1.29%**. No earlier samples were pooled.

CPU during the measured process: **16.29% mean, 24.95% p95, 34.62% max**, 221 valid readings, no gaps >15 s between valid readings. **85 of 192** rolling 30-reading windows met or exceeded 15%; the worst averaged **23.15%**. Every over-threshold window is listed in the report. The logger emitted a blank baseline before process start and its first numeric sample after start, so the pre-start numeric boundary check also did not pass. Raw CPU CSV is not committed.

**Gate status: open.** The latency interval met the numerical threshold, but the host did not remain below the CPU threshold. Reserve a host for the entire benchmark, and wait for a valid numeric CPU sample before launching the next run.
