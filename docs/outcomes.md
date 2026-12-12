# Budget gate and outcome join

Two read-only commands. They never call a model or a network, never change Hermes, and all cost numbers are
**weighted proxy units, not money** (see `diagnose.DEFAULT_WEIGHTS`).

## `tokenscope check`: budget gate for CI and cron

```text
tokenscope check [--max-5h N] [--max-day N] [--max-week N] [--max-context-pct N]
                 [--max-rebuilds-per-day N] [--max-waste-per-day N] [--strict] [--json]
                 [--profile P ...] [--home DIR]
```

Budgets come from the flags and/or `<hermes home>/tokenscope/budgets.json`; **a flag wins over the file**, key by key.
tokenscope only reads the file. With no budget at all the command exits 3.

```json
{"max_weighted_5h": 400000, "max_weighted_day": 1500000, "max_weighted_week": 6000000,
 "max_context_pct": 90, "max_cache_rebuilds_per_day": 5, "max_waste_tokens_per_day": 200000,
 "routes": {"anthropic": {"max_weighted_5h": 300000}}}
```

| Rule | Observed value |
| --- | --- |
| `weighted_5h` / `weighted_day` / `weighted_week` | weighted units in the rolling 5 h / 24 h / 7 d window (all routes; `routes` entries use one provider) |
| `context_pct` | context of the latest main call as a percent of the meter cap (`tokenscope alert --cap`) |
| `cache_rebuilds_per_day` | calls in the last 24 h that wrote >= 30,000 cache tokens |
| `waste_tokens_per_day` | `waste` finding tokens for the last 24 h, heuristic findings excluded; findings can overlap, so read it as an upper bound |

Each rule is `ok` (observed <= limit), `breach` (observed > limit) or `unknown`, with `observed`, `limit` and a one-line
`reason`. Unknown means no data: no ledger rows in the last 7 days (or none for that route), no context reading,
`cache_write_tokens` not recorded, or no rows and no tool results to measure waste. Unknown is never treated as zero. A
quiet day with ledger rows older than 24 h is a real 0. Waste from tool results needs `state.db`.

| Exit | Meaning |
| --- | --- |
| 0 | every rule ok (unknown rules are reported but do not fail, unless `--strict`) |
| 1 | at least one breach (wins over everything else) |
| 2 | nothing breached, some rule unknown, and `--strict` was given |
| 3 | config error: invalid `budgets.json` (bad JSON, wrong type, negative or non-finite number, unknown key), bad flag value, or no budgets. Details on stderr |

Argument-parser usage errors (an unknown flag) also exit 2, as for every other command. `--json` prints
`{label, strict, exit_code, counts, rules: [{rule, route, status, observed, limit, reason}]}`.

## `tokenscope outcomes`: cost per verified success

```text
tokenscope outcomes --results FILE [--results FILE ...] [--format auto|jsonl|junit|promptfoo]
                    [--baseline FILE ...] [--seed 0] [--resamples 2000] [--json] [--profile P ...] [--home DIR]
```

Ingests pass/fail from a runner you already use and joins it to the ledger. It does not run anything. Task ids must be
unique; `--format auto` picks by content.

| Format | Task | Join key |
| --- | --- | --- |
| JSONL, one object per line | `{"id": str, "passed": bool}` | `"session_id"`, or `"started_at"` + `"ended_at"` (ISO-8601, naive = local time, or epoch seconds) |
| JUnit XML | `testcase` name is the id; `failure`/`error` = failed; `skipped` ignored | `<property name="hermes_session_id" value=.../>` on the testcase, else `timestamp` + `time` attributes of the testcase |
| promptfoo JSON | `results.results[]` with boolean `success` (id from `id`, `description`, else `test-<testIdx>`) | `metadata.hermes_session_id`, or `vars.hermes_session_id` (also under `testCase`) |

XML is parsed with `xml.etree.ElementTree` after any `DOCTYPE` or `ENTITY` declaration is rejected (no entity
expansion).

**Join.** A task with a session id costs that session plus every delegated descendant (state.db parent links, across
profiles). A task with a time window costs every call whose start falls inside it (all profiles, or `--profile`);
overlapping windows count a call once per task. A task that cannot be tied (no key, session without ledger rows, empty
window) is **unjoined**: counted and listed with a reason, never given a cost.

**Report.** Tasks, passed, failed, unjoined; total and mean weighted units over joined tasks; **weighted per verified
success = total / successes**, which is `null` with text `undefined: 0 successes` when there are none (the same
holds for an interval); a 95% percentile bootstrap interval of that ratio (resample joined tasks with replacement,
`random.Random(seed)`, resamples where the ratio is undefined are skipped and counted, no interval with fewer than 2
joined tasks); a Wilson 95% interval for the pass rate over all tasks. Same inputs and seed give identical output.

**`--baseline`.** A second result set (joined against the same ledger). Over task ids joined in both it reports the
difference in weighted per success (current minus baseline) with a paired bootstrap interval (pairs resampled together).
It is an association, not proof: nothing else is held fixed.

Exit 0 on a report, 3 on unreadable or invalid input (stderr has the reason).

## Limitations

- Weighted units are a proxy; no price, discount or savings figure is derived.
- Intervals describe your sample of tasks, not the runner or model in general; small samples give wide intervals.
- Time-window joins can mix in unrelated work running in the same window; prefer session ids.
- Pass/fail is taken as the runner reports it; tokenscope does not check the verifier.
