# Release gates and decision log

1. **Discovery:** record source/version evidence and unsupported surfaces separately. Prefer observer events, host dashboard auth, tool discovery and CCE over replacements. No fork.
2. **Observe validation:** per-field coverage, lock/crash recovery and replay retention exercised. [Named-profile evidence](ledger-pilot.md#named-profile-selection-and-rollback-evidence) verifies `-p`, sticky selection, authenticated secondary-profile API routing, fail-closed invalid/stale selectors, and — in a self-contained offline install — the supported launcher with real browser profile selection in both directions, the documented `plugins disable tokenscope` transaction, file removal and replay. The [proposed single-writer storage envelope](ledger-pilot.md#proposed-single-writer-storage-envelope) passed at 240 requests/day, 60 per burst. Production ACLs and physical disk-full/power-loss behaviour remain unverified.
3. **Attribution:** one two-request loopback replay of a Chat user message is verified. CCE provenance and multimodal/other transport attribution remain unavailable. No stable fingerprint across unrelated scopes; no efficiency KPIs without trustworthy outcomes.
4. **Shadow:** offline artifact library/diagnostic fixture available. Extend critical-line preservation and add policy exclusions, retention/ACL checks, quality outcomes and retrieval-cost estimates before connecting to a runtime transform. No automatic cache for mutable commands.
5. **Performance gate: passed on an idle host (2026-12-02).** The [idle-host repeat](../benchmarks/reports/observe-loopback-idle-240-repeat2.json) of 2026-12-02 (15:15:33–15:49:56 GMT) passed every predeclared condition: 240 pairs after one warm-up, 480 requests and 480 outputs verified per arm, median paired change **+0.28%**, 95% bootstrap interval **−0.30% to +1.57%** (upper bound < +2%); CPU mean 9.53%, p95 14.98%, max 20.88%, 208 readings, numeric readings 2.0 s before launch and 7.3 s after exit, no gap > 15 s, **0 of 179** rolling five-minute windows ≥ 15%. Not pooled with earlier runs. It measures loopback overhead, not live provider-path latency. Earlier non-idle runs (+0.69%, +0.33%) and the 80-pair run stay recorded separately.
6. **Isolated subscription pilot: all offline prerequisites verified; approval draft ready (unsent, awaiting the owner).** The MVP claim is narrowed to coverage of **Hermes-accounted successful main calls**. Failed attempts are diagnostic only, and all-attempt coverage, failed-record completeness and billing accuracy are not claimed. These parts are verified offline:
   - The read-only [pilot check](pilot-check.md) (`tokenscope pilot-check`), on real installed-Hermes databases with scripted fixture truth and tamper cases.
   - The [DirectSDK route](directsdk-route.md), with the real adapter, relay and Hermes persistence, a synthetic `claude` and a loopback upstream. Live Claude Code and Anthropic behaviour are unverified.
   - The [per-turn attempt ceiling and operator stop rule](pilot-check.md#volume-limit-analysis) for the pinned `ts-pilot` profile (`max_turns 60`, `api_max_retries 2`, `auto_recovery_cycles 0`, empty fallback chain; approved by the owner 2026-12-02). Eleven cases stay within the bound when it is checked against the loopback upstream's own request count.

   `ts-pilot` now exists locally with those pins, the DirectSDK plugin copied byte-for-byte from the tested install, TokenScope enabled and its gateway parked. No live traffic has been sent.

   The [idle-host latency gate](#latency-gate-record) passed on the third 2026-12-02 attempt. The owner chose the large cap: 720/day, 180 per 5 minutes. Windows suite after the cap change: **124 passed, 0 failed, 0 skipped**. Missing evidence fails the gate. Production changes or behaviour-changing policies require separate approval.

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
| 240-pair `--observe-idle` repeat (2026-12-02, 10:52:49–11:29:35 GMT; [report](../benchmarks/reports/observe-loopback-idle-240-repeat.json)) | 240 | +0.33% | −0.53% to +1.29% | not idle (85 of 192 CPU windows ≥15%) | bound met, idle precondition unmet |
| 240-pair `--observe-idle` attempt (2026-12-02, preflight 12:19:26–12:28:07 GMT) | **0** | — | — | not qualified | **no run** |
| 240-pair `--observe-idle` attempt (2026-12-02, preflight 13:09:44–13:39:22 GMT) | **0** | — | — | not qualified (other sessions' jobs) | **no run** |
| 240-pair `--observe-idle` repeat 2 (2026-12-02, 15:15:33–15:49:56 GMT; [report](../benchmarks/reports/observe-loopback-idle-240-repeat2.json)) | 240 | **+0.28%** | **−0.30% to +1.57%** | **idle** (0 of 179 windows ≥15%) | **pass** |

**Repeat attempt, 2026-12-02.** The launching shell started the `typeperf` CPU logger (`\Processor(_Total)\% Processor Time`, 10 s samples) but no `benchmarks.context` process ever appeared. Its stdout (`.partial`) and stderr files stayed at 0 bytes, and by 08:39 the shell had only the logger as a child. No pairs ran, so there is no report, no interval and nothing to cite or pool. Over the logged window 07:53:27–08:39:49 GMT (279 samples, no gaps over 15 s), total CPU had mean 14.1%, p95 31.2% and max 38.2%. From 07:53 to about 08:13 the host carried unrelated work (an Axiom power run and a Hermes one-shot), with 5-minute means of 21–31%. Load only stayed below 15% from 08:25:29 onwards. **The host was not idle for the attempted run window**, and that run would not have satisfied the precondition even if it had executed.

### 240-pair repeat preflight, 2026-12-02 (08:59:55–09:29:55 GMT)

The verified leftover launch shell (PID 50128) and its `typeperf` child (PID 2052) were stopped. The next attempt used a scratch script, not a nested login shell. The first five-minute CPU mean was 28.35%; the final five-minute mean was 19.12% (10-second samples). Idle Playwright MCP processes were initially flagged as jobs, then excluded from the job filter without extending the deadline; CPU alone disqualified the initial window. No eligible five-minute window appeared in the 30-minute wait. **The benchmark did not launch** (0 measured pairs), so there is no report, interval, request/output count or benchmark-window CPU log for this repeat. Nothing was pooled.

### Completed 240-pair repeat, 2026-12-02

The scratch runner qualified at **14.83%** in preflight, launched at **10:52:49 GMT**, verified warm-up and measured-pair progress within two minutes, and exited successfully at **11:29:35 GMT**. The [standalone report](../benchmarks/reports/observe-loopback-idle-240-repeat.json) records 240 pairs and verifies 480 loopback requests and 480 outputs per arm from the samples. Off median / p95: **960.86 / 1,153.54 ms**; Observe: **961.41 / 1,142.63 ms**. Median paired change **+0.33%**, with a 95% bootstrap interval of **−0.53% to +1.29%**. No earlier samples were pooled.

CPU during the measured process: **16.29% mean, 24.95% p95, 34.62% max**, 221 valid readings, no gaps >15 s between valid readings. **85 of 192** rolling 30-reading windows met or exceeded 15%; the worst averaged **23.15%**. Every over-threshold window is listed in the report. The logger emitted a blank baseline before process start and its first numeric sample after start, so the pre-start numeric boundary check also did not pass. Raw CPU CSV is not committed.

**Gate status: open.** The latency interval met the numerical threshold, but the host did not remain below the CPU threshold. Reserve a host for the entire benchmark, and wait for a valid numeric CPU sample before launching the next run.

### Preflight, 2026-12-02 afternoon (12:19:26–12:28:07 GMT)

This was the session's single attempt. It used a scratch runner that logged `typeperf` at 10 s from the start of preflight, and it reserved the host: no agents, tests or builds ran during it. The CPU logger produced 53 numeric readings with no gaps over 15 s: mean **17.07%**, max 28.59%. **None of the 24** rolling 30-reading windows fell below 15%; they ranged from 16.26% to 17.71%. Throughout, an orphaned `find.exe / -maxdepth 6 -name playwright-core` (PID 23368, started 11:11:58, parent gone, roughly one logical core busy) was flagged as a competing heavy job. It was not killed, because its origin was not established. At 12:28, the owner authorised using the full CPU for other work. Because the host could not qualify, the preflight was stopped before its 30-minute deadline, rather than holding the host idle for the remainder. **The benchmark did not launch** (0 pairs), so there is no report, interval or benchmark-window CPU log. Nothing was pooled, and no rerun was attempted this session.

**Gate status: still open.** Next: end or identify the orphaned `find.exe`, reserve the host, and rerun the same runner (`bench_runner.py` + `bench_analyze.py`). The analyzer was validated by reproducing the committed repeat's figures exactly. Its pass rule: exit 0, numeric CPU readings within 15 s before launch and after exit, no gap over 15 s, every rolling 5-minute mean below 15%, and an interval upper bound strictly below +2%.

### Second preflight, 2026-12-02 (13:09:44–13:39:22 GMT)

This attempt used the same runner, after the orphaned `find.exe` had been stopped with the owner's approval. It ran 30 minutes and did not qualify.

- 174 numeric readings. Total CPU mean **41.49%**, max 98.47%.
- **0 of 145** rolling 30-reading windows were below 15%; the lowest was 15.80%.
- 148 readings coincided with known heavy jobs from another workstream on the same host (`hermes -p coder chat --oneshot` runs launched by the gateway). They were not killed: they were unrelated, and the brief forbids it.
- One gap between readings was longer than 15 s (17.1 s).
- **The benchmark did not launch** (0 pairs). There is no report, and nothing was pooled.

**Gate status at the time:** still open.

### Idle-host pass, 2026-12-02 (15:15:33–15:49:56 GMT)

The owner paused other agent work on the host. The same runner qualified in preflight (last-30 mean about 6%, no competing jobs) and launched the benchmark at 15:15:33. It verified the warm-up and the start of measured pairs within 12 s. The benchmark exited 0 at 15:49:56, and a trailing CPU reading was captured. An analyzer, written separately from the benchmark, recomputed every figure from the samples and asserted that each one matches the benchmark's own report: medians, nearest-rank p95, paired median, a seeded 10,000-resample bootstrap interval, and request/output counts. Results:

- Off median / p95: **858.69 / 989.84 ms**. Observe: **865.35 / 989.43 ms**. Median paired change **+0.28%**, 95% interval **−0.30% to +1.57%**.
- CPU (typeperf, 10 s): mean **9.53%**, p95 14.98%, max 20.88%, 208 readings. The boundary readings were 2.0 s before launch and 7.3 s after exit. No gap was longer than 15 s, and **0 of 179** rolling five-minute windows reached 15%.

**Gate status: passed.** Every predeclared condition held: completed run, valid CPU coverage, no gaps, every window below 15%, and an upper bound strictly below +2%. The report is standalone, contains no raw CPU CSV, and is not pooled with any earlier run. It is a loopback measurement; live provider-path overhead is not claimed.

## Verification, 2026-12-02 afternoon

The full Windows suite ran from the repo root with `TOKENSCOPE_HERMES_SOURCE` set to the installed `hermes-agent` (rev `caafe5389a`), `TOKENSCOPE_HERMES_PYTHON` set to the installed Hermes venv interpreter, and `PLAYWRIGHT_BROWSERS_PATH` set to the scratch `pw-shim` (Chromium 1248 aliased as 1255). Command: `UV_OFFLINE=1 uv run --no-project --with pytest --with fastapi --with httpx --with playwright python -m pytest -q -p no:cacheprovider -rs tests`. Result: **114 passed, 0 failed, 0 skipped**, in 172.70 s. After the attempt-bound work (commit `7bc8c96`), the same command gave **124 passed, 0 failed, 0 skipped** in 277.74 s. The installed-host tests and the browser tests all ran.

New suites:

- `tests/test_pilot_check.py`: unit tests plus installed-Hermes fixture and tamper tests.
- `tests/test_directsdk_route.py`: DirectSDK replay.

A separate QA pass ran the pilot-check, DirectSDK and Hermes integration files:

- 27 passed with the installed-Hermes variables set.
- 9 passed and 18 skipped without them; the skipped tests are the opt-in installed-host tests, not a verified pass.
- 26 adversarial probes passed, including byte-identical input databases and no ID leakage in the output.

The QA review led to two follow-up corrections, both covered by tests in the suite above:

- A NULL `api_call_count` is now reported as missing evidence.
- Token faults are now judged per session as well as in total.
