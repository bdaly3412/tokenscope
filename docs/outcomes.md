# Budget gate and outcome join

`check` and `outcomes` only read. `budgets suggest --write` writes `budgets.json`, and `outcome` writes the outcome store. None of
them calls a model or a network or changes Hermes, and all cost numbers are **weighted proxy units, not money** (see `diagnose.DEFAULT_WEIGHTS`).

## `tokenscope check`: budget gate for CI and cron

```text
tokenscope check [--max-5h N] [--max-day N] [--max-week N] [--max-context-pct N]
                 [--max-rebuilds-per-day N] [--max-waste-per-day N] [--strict] [--json]
                 [--context-max-age-hours H] [--wait SECONDS]
                 [--profile P ...] [--home DIR]
```

Budgets come from the flags and/or `<hermes home>/tokenscope/budgets.json`; **a flag wins over the file**, key by key.
tokenscope only reads the file. With no budget at all, an empty route object, or no rule to evaluate, the command exits 3.

```json
{"max_weighted_5h": 400000, "max_weighted_day": 1500000, "max_weighted_week": 6000000,
 "max_context_pct": 90, "max_cache_rebuilds_per_day": 5, "max_waste_tokens_per_day": 200000,
 "routes": {"anthropic": {"max_weighted_5h": 300000}}}
```

### Getting started: `tokenscope budgets suggest --write`

A fresh install has no `budgets.json`, so `check` exits 3. Let tokenscope propose one from your own history:

```text
tokenscope budgets suggest [--days N] [--percentile P] [--headroom F] [--profile P ...] [--home DIR]
                           [--json] [--write] [--force]
tokenscope budgets show [--profile P ...] [--home DIR] [--json]
```

For each rule with a per-period value (`weighted_5h`, `weighted_day`, `weighted_week`, `cache_rebuilds_per_day`,
`waste_tokens_per_day`) it observes that value over rolling periods ending now across the last `--days` (default 28),
using the same computation `check` uses, takes the `--percentile` (default 95, nearest rank), multiplies by
`--headroom` (default 1.2) and rounds up to 2 significant figures. For the daily and weekly weighted rules the periods can be
[whole UTC days](#days-whose-calls-have-expired) instead. Periods before an agent's record begins are not covered
and are excluded; periods whose usage is unknown are excluded and counted, never treated as 0. If counting them
at the least they surely used gives a higher percentile, that one is taken. A rule with fewer than 7
covered periods (2 for the weekly rule), or whose percentile is 0, gets no suggestion and the reason is printed, with what you
can do when it is too little history: which agent holds the rule back, from which day on there can be enough, or what to change. A
budget of 0 is never suggested. `max_context_pct` (a current reading, not a per-period value) and per-route limits are
not suggested: add them by hand. Weighted units are a proxy, not billing. There is one `budgets.json` for the whole Hermes home:
a suggestion made with `--profile` is sized for those profiles, so run `check` with the same `--profile` (a plain
`check` sums every profile and can breach limits sized for one).

Without `--write` it only prints the per-rule explanation and the JSON. `--write` creates
`<hermes home>/tokenscope/budgets.json` (the only file it ever writes; exactly the schema above, no extra keys). It
exits 2 if the file exists unless `--force`, and 3 if no rule could be suggested or the newest usage of an agent [could not be read](commands.md#automatic-update). `budgets show` prints the file and
whether `check` would accept it (exit 3 when missing or invalid).

#### Days whose calls have expired

Hermes and the SDK keep calls for 7 days, so their ledger never holds 7 whole days or 2 whole weeks before now. The [daily history](history.md) keeps
the sums of each UTC day for longer. `weighted_day` and `weighted_week` use it when that gives them more measured periods than the
ledger alone:

- **The periods are then whole UTC days**, or 7 of them in a row, and the last one is yesterday. A day whose calls are all still in the ledger is
  read from there, any other from the history. The history cannot be cut at another hour, and a rolling 24 hours beside a UTC day could hold the same
  call. So one rule never has both kinds: each call is in one period, or, if it was made today, in none yet.
- **Unknown stays unknown.** A day that the history marks as not wholly recorded, for any agent, and a day with a call of unknown size are left out and
  counted as unknown. What they surely used can raise the percentile, as above. A day before the record of an agent with calls begins is not covered.
  A recorded day without calls is a 0.
- **Prices are today's.** The history holds tokens and models, so your multipliers of now apply. A day is unknown if calls were stored without a model and
  a multiplier could apply to them.
- **`weighted_5h`, `cache_rebuilds_per_day` and `waste_tokens_per_day` use the ledger only.** A day's sums do not say what 5 hours used, how many
  calls wrote 30,000 cache tokens, or what was waste. To get 7 whole days for the last two, keep calls for 8 days or more
  (`TOKENSCOPE_RETENTION_SECONDS=691200`), or set the limit yourself.

**`check` can see more in 24 hours than any whole day held.** It judges the 24 hours before the moment you run it, and counts failed calls too. Work across midnight
UTC is split over two days, so the busiest 24 hours can use up to twice as much as the busiest day, and the same goes for weeks. Rolling periods
have this limit too: they are cut at the hour you ask. A percentile of either is about a usual busy period, not the largest one. So for
limits from UTC days, `suggest` also looks for the busiest 24 hours (or 7 days) among the calls still in the ledger. If they
used more than the limit, it says when, and that `check` would have reported a breach. Raise `--headroom` if that was normal work. For days whose calls
have expired this cannot be told.

`--json` gives, beside `budgets`, one entry in `rules` for each rule:

| Field | Meaning |
| --- | --- |
| `periods` | `rolling`, or `utc_days` for whole UTC days; `null` for `max_context_pct` |
| `periods_used`, `excluded_not_covered`, `excluded_unknown` | periods with a value, outside the record, and with unknown usage |
| `percentile_value`, `limit` | the percentile of the periods and the suggested limit, or `null` |
| `reason`, `advice` | why there is no limit; what holds the rule back and what to do, when it is too little history |
| `busiest_rolling` | for `utc_days` with calls in the ledger: `weighted`, the least that its busiest 24 hours or 7 days used, and `until`, when they ended |
| `not_recorded_profiles` | agents whose record does not reach back over every period |

At the top level, `daily_history` has the first and last day taken from the history for each agent, and `daily_history_ends` says why it
could not be read further back.

| Rule | Observed value |
| --- | --- |
| `weighted_5h` / `weighted_day` / `weighted_week` | weighted units in the rolling 5 h / 24 h / 7 d window (all routes; `routes` entries use one provider) |
| `context_pct` | the fullest fresh main chat of those `tokenscope context` shows, for every agent, as a percent of its context size ([rules](context-alert.md#context-status)); the reason names its profile and session. Fresh means read within `--context-max-age-hours` (default 6). Subagent calls never count. Unknown when no chat is fresh. Also unknown, unless a fresh chat already breaches, while a recently active ledger has no reading (no prompt size, SDK or OTLP events, session record not found). `--profile` narrows the ledgers |
| `cache_rebuilds_per_day` | calls in the last 24 h that wrote >= 30,000 cache tokens; unknown if any call that day has no `cache_write_tokens`, or is from a provider that [never reports them](measurement.md), such as Codex (unless the known calls already breach) |
| `waste_tokens_per_day` | `waste` finding tokens for the last 24 h, heuristic findings excluded; findings can overlap, so read it as an upper bound; unknown while a call that may have come after an idle gap (over 5 min) did not report its cache write, or tool output was not read, unless what was seen is already over the limit |

Each rule is `ok` (observed <= limit), `breach` (observed > limit) or `unknown`, with `observed`, `limit` and a one-line
`reason`. Unknown means no data: no ledger rows in the last 7 days (or none for that route), no context reading,
`cache_write_tokens` not recorded, or waste whose tool output was not all read. Unknown is never treated as zero. A
quiet day with ledger rows older than 24 h is a real 0. Weighted rules count every attempt, failed calls included. Missing usage gives an interval ([measurement.md](measurement.md)): the rule is `ok` only if the most it could be is within the limit, `breach` if the least it could be is above it, and otherwise `unknown`, with `observed_max` and `headroom_per_unknown_call` (what each unreported call may have used without breaking the limit).

**Calls known to be missing.** When the totals of Codex or OpenCode hold more than their recorded calls ([known gap](measurement.md#calls-that-were-never-recorded)), the reason names it, and `capture_gap_sessions` has the number of sessions. It never raises `observed`, so it proves no breach, but `ok` must hold with it:

- **Weighted rules:** the gap is added to `observed_max`, in full in every window that its session touches (`capture_gap_at_most`). A gap that still fits stays `ok`. One of unknown size leaves no upper end, so the rule is `unknown`. The gap does not say which provider was used, so it counts for the limit of every route.
- **`cache_rebuilds_per_day`:** a missing call may be a rebuild. The rule is `unknown` when the missing cache writes have room for enough rebuilds of 30,000 tokens to pass the limit. Where the cache writes are not known, the whole missing prompt counts as written.
- **`waste_tokens_per_day`:** missing cache writes of 30,000 tokens or more count as idle rebuilds. A session with a gap and no recorded call that day makes the rule `unknown`, because its tool output is not checked.

`state` says why a rule has its status:

| `state` | `status` | Meaning |
| --- | --- | --- |
| `compliant` | `ok` | the whole window was recorded and the most it could be is within the limit |
| `breach` | `breach` | the least it could be is above the limit, even if part of the window is missing |
| `insufficient_coverage` | `unknown` | recorded use is within the limit, but a profile's record starts inside the window (`covered_hours`, `partly_recorded_profiles`) |
| `measurement_unavailable` | `unknown` | something the rule needs was not recorded or could not be read, calls that are known to be missing could break the limit, or the newest usage of an agent is missing |

`check` first [reads new agent files](commands.md#automatic-update). If that did not finish or did not work, a limit may already be broken by calls it has not seen, so every rule that is not a breach is `unknown`. The reason names the agent, the last line says why and what to do, and `not_up_to_date` in `--json` has both. With `--strict` it waits up to 60 seconds for the files, else 2; `--wait SECONDS` sets another limit ([how long a command waits](commands.md#how-long-a-command-waits), also for hooks). In a CI or cron job, read the files first, which has no limit:

```sh
tokenscope ingest claude-code && tokenscope ingest codex && tokenscope check --strict
```

So on a new ledger `--strict` exits 4 for a weekly rule until every profile has a week of history; start with `--max-5h`
or `--max-day`, or leave a new profile out with `--profile`. The waste rule reads tool results as `waste` does ([mcp.md](mcp.md) lists where from). It is unknown unless the output of every session with calls in the last 24 h was read (Hermes `state.db`, Claude Code transcripts, Codex and OpenCode files), unless the waste that was seen already breaches. A profile with no reader (an SDK or OTLP agent) leaves it unknown. `budgets suggest` leaves out, and counts as unknown, every period whose output was not all read.

| Exit | Meaning |
| --- | --- |
| 0 | every rule ok (unknown rules are reported but do not fail, unless `--strict`) |
| 1 | at least one breach (wins over everything else) |
| 3 | config error: invalid `budgets.json` (bad JSON, wrong type, negative or non-finite number, unknown key, empty route object), bad flag value, no budgets, or no rule to evaluate. Details on stderr |
| 4 | nothing breached, some rule unknown (`insufficient_coverage` or `measurement_unavailable`), and `--strict` was given |

Argument-parser usage errors (an unknown flag) exit 2, as for every other command, so CI can tell a typo from missing data. `--json` prints
`{label, strict, exit_code, counts, rules: [{rule, route, status, state, observed, limit, reason, ...}], not_up_to_date: [{agent, label, state, updated_at, note}]}`.

## `tokenscope outcomes`: cost per verified success

```text
tokenscope outcomes [--results FILE ...] [--since DAYS] [--group-by model|profile|kind|label:KEY] [--format auto|jsonl|junit|promptfoo]
                    [--baseline FILE ...] [--seed 0] [--resamples 2000] [--json] [--profile P ...] [--home DIR]
```

Ingests pass/fail from a runner you already use (or, without `--results`, from the outcome store below) and joins it to the ledger. It does not run anything. Task ids must be
unique; `--format auto` picks by content.

| Format | Task | Join key |
| --- | --- | --- |
| JSONL, one object per line | `{"id": str, "passed": bool}` | `"session_id"`, with an optional `"profile"`; or `"started_at"` + `"ended_at"` (ISO-8601, naive = local time, or epoch seconds) |
| JUnit XML | `classname.name` (just `name` without a classname) is the id; `failure`/`error` = failed; `skipped` ignored | `<property name="hermes_session_id" value=.../>` on the testcase, with an optional property `hermes_profile`; else `timestamp` + `time` attributes of the testcase |
| promptfoo JSON | `results.results[]` with boolean `success` (id from `id`, `description`, else `test-<testIdx>`) | `metadata.hermes_session_id`, or `vars.hermes_session_id` (also under `testCase`), with an optional `hermes_profile` in the same places |

XML is parsed with `xml.etree.ElementTree`. Any `DOCTYPE` or `ENTITY` declaration is rejected (text check plus an
expat-level handler), as is any declared encoding other than UTF-8 or ASCII.

**Join.** A task with a session id costs that session plus every delegated descendant (state.db parent links, across
profiles). A task with a time window costs every call whose start falls inside it (all profiles, or `--profile`;
`--profile` limits only window joins, a session join always follows delegation across profiles). A task that cannot be
tied (no key, session without ledger rows, empty window) is **unjoined**: counted and listed with a reason, never given
a cost. `links` counts the tasks tied by session, by time only, and not at all. A link by time is inferred: another agent's
calls fit the window too. A call's weighted units are known only when all four token counters are reported; without them
the call is never added as 0. A task with some such calls is counted in `partially_unknown`, one with no other calls in
`unknown_usage`. Both stay in the group, `lower_bound` is true, and every cost is then "at least" (not when it holds calls
tied by time only: see [measurement.md](measurement.md#tasks)). Failed attempts count as
calls. A task on a session id that several profiles use (in their ledgers or their `state.db` files) is unjoined,
unless it names the profile.

**Which profile.** Two profiles can use the same session id. Name the profile beside the session id, as reports name it: `default`, a
Hermes profile, or `agent:NAME`. The task then costs that profile's session and its delegated children only. A pair that no
ledger has is unjoined, with a reason: TokenScope never falls back to the session id alone. Without a profile, an id that several
profiles use is unjoined as before, and the report names the profiles it could mean (`unjoined_tasks[].profiles`) and what settles it
(`settle`). For outcomes in the store that is `tokenscope outcome set-profile`; in a result file, add the profile there. An id that one profile
uses needs none. A profile without a session id is ignored.

**Calls that were never recorded.** Use of a task's session that its source counted and [stored no call for](measurement.md#calls-that-were-never-recorded)
raises the upper bound of its cost. The task is counted in `tasks_with_capture_gap`, the cost is a lower bound and `capture` says which
ledgers were compared with a total.

**Coverage.** A task that began before its profile's first ledger row (also because retention removed its first calls), or
that includes a recorded session without rows, is a lower bound (`partly_recorded_tasks`). Session starts come from
`state.db`; transcript and SDK sessions have none, so such tasks are counted in `start_not_recorded_tasks`. If such a session
is first seen within an hour of its profile's first row, it may have begun before it (`maybe_started_before_record_tasks`): its
cost has no upper end, so it cannot support a claim of being cheaper. The same holds for every task when a call other than an
auxiliary one without a session id was made at any time after they began (`tasks_beside_sessionless_calls`). By model or profile, such tasks
and partly recorded ones are not placed (`unknown usage`). Calls made after
a task's result was recorded are counted in its cost and shown in `after_result`: whether they were still that task is not
recorded. A hand-over to another agent is followed only if a parent session was recorded. Codex names the parent of a
subagent's thread, but the ledger has no column for it: that use shows up as tied to no task.

**Deleted calls.** TokenScope deletes calls that expired, and a full ledger does not keep the oldest. What is left of a task then looks
cheaper than the task was. So the ledger notes which sessions lost calls and when the first of those was made. A task with such a
session is counted in `tasks_with_deleted_calls`. Its cost has no upper end and it counts against every claim: `--baseline` gives no
direction, and by model or profile it is not placed. Earlier versions deleted calls without that note. Then a task counts when its
session may have begun before the last of those calls, or, if its start is not recorded, when its first call is less than 30 days after
it. Calls deleted from before a task's session began change nothing. Calls that
`ingest --since` left out count like deleted ones until an `ingest` without it, or with a longer time, has stored them. To keep the
calls that a comparison needs, begin a [study](everyday-use.md#study-mode) (`TOKENSCOPE_STUDY=1`) before its first task.

**Overlap.** Tasks that share calls (the same session twice, a task on a session and another on its delegated child, or
overlapping windows) are counted in `overlapping_tasks`. Each ledger call counts once in `total_weighted` and in weighted
per success, but each task's own cost (mean per task) includes the shared calls. A bootstrap over those per-task costs
would not describe the deduplicated total, so when any tasks overlap no interval is reported
(`weighted_per_success_ci95: null`, text `no interval: tasks share calls`).

**Report.** In this order ([measurement.md](measurement.md), "Tasks"): total; **per accepted task** (`weighted_per_success` =
total / accepted tasks that have calls); per attempted task; acceptance rate with a Wilson 95% interval; per answered
response and per attempt, which are diagnostic. A single number describes the tasks that have calls, and the same line says
how many have none. Its `_bounds` describe the whole group: a task without calls, or tied by time only, costs from 0 up with
no upper end. `null` with text `undefined: 0 joined successes` means no accepted task has calls. The 95% percentile bootstrap
interval (resample tasks with replacement, `random.Random(seed)`, undefined resamples skipped and counted) is given only when
every cost is known, every task is tied by session, no tasks share calls and there are at least 2. Not recorded, and never
derived: whether a rejected task was completed, and human correction time. Same inputs and seed give identical output.

**All use.** `use` splits everything recorded, in every profile, into use tied to these tasks (each call once, `--baseline`
tasks included) and use tied to none. With `--since` it covers calls from that time on.

**`--baseline`.** A second result set (joined against the same ledger). Over the task ids in both sets it reports the
difference in cost per accepted task (current minus baseline; `no paired tasks` without a common id). If any of these tasks
has unknown usage, no calls, is recorded only in part, or may have lost calls that were deleted, the difference is `not known`: the pairs that reported are never
compared alone. `difference_bounds` say what it can be. `direction` is `lower` or `higher` only when that holds whatever the
missing numbers were (`claims.cheaper`) and both sides were recorded the same way: Claude Code and Codex transcripts never
show failed calls. There is also no direction with fewer than two independent units on a side, or when a task is in one set
only (then no interval either). It is an association, not proof: nothing else is held fixed.

Exit 0 on a report, 3 on unreadable or invalid input (stderr has the reason).

## Recording outcomes: `tokenscope outcome`

```text
tokenscope outcome record --id ID (--passed|--failed) [--score X] [--kind test|exit|review|user|eval]
                          [--label KEY=VALUE ...] [--session SID [--profile P] | --start T --end T] [--replace] [--home DIR]
tokenscope outcome run [--id ID] [--kind exit] [--session SID [--profile P]] [--label KEY=VALUE ...] [--home DIR] -- CMD [ARGS...]
tokenscope outcome set-profile --id ID [--id ID ...] --profile P [--home DIR]
```

These are the only commands that write, and only to `<hermes home>/tokenscope/outcomes.jsonl` (file created 0600 where the OS supports it; the directory is 0700 only if this command creates it, and it usually already exists from the observer). One JSON line per outcome: the JSONL task schema plus `score`, `kind`, `labels`, `recorded_at`.
`score` is a finite number in [0, 1]; `labels` are at most 16 identifier pairs (letters, digits, `_.:/@+-`; a repeated key is rejected). Identifier-shaped values only (ids, labels, session ids); they may still contain names, e-mail addresses or paths.
`--session` takes the id as the agent names it (Claude Code: the transcript file name). It also takes the 8-character short id that `sessions` and the other reports print: when exactly one recorded session has it (of `--profile`, if given), the full id is stored and the command says which session that was, on stderr. A short id that several sessions or none have is stored as given, with a warning that it will not be joined. `latest` is not taken here.
`--profile` says [whose session](#tokenscope-outcomes-cost-per-verified-success) it is; it is needed only when several profiles use the id. `outcome set-profile` adds it to outcomes already in the store, or changes it. All else about them stays, `recorded_at` included. If one of the ids is not in the store or names no session, it exits 3 and changes none. An outcome without a profile keeps working. A version before this one ignores the field.
`kind=review` is a human or agent accept/reject of a change. Invalid input exits 3 with the reason on stderr; an id already in
the store exits 2 unless `--replace` (rewrites the store through a temp file and `os.replace`, keeping mode 0600). `outcome run` also takes `--replace` and checks the id **before** launching the command. Check and write happen under an advisory lock on `outcomes.jsonl.lock` (`msvcrt.locking` / `fcntl.flock`); after ~10 s without the lock the command exits 3 with the reason. A torn last line gets a newline before the next append; the reader skips lines that are not JSON at all and counts them as `unreadable_lines`, and `--replace` drops them. Each write re-reads the store under the lock, so it costs O(store size). If the store directory path is a file, that is exit 3 (not 'already recorded'). The reader keeps the **last** line per id and reports `duplicates_ignored` (a crash or an older tool may leave duplicates). The store and `--results` files are limited to 64 MiB and deeply nested JSON is an input error (exit 3).

`outcome run` runs CMD (argv list, **no shell**; CMD is resolved with `shutil.which` first; on Windows batch files (`.bat`/`.cmd`) would be parsed by cmd.exe, so they are refused with exit 3: use `outcome run -- cmd /c script.bat` explicitly), records passed = exit code 0 and the wall-clock window around
it, and returns the command's own exit code **verbatim**: 127 if not found on PATH, including an existing file that is not executable (recorded as failed), 126 if it cannot be started, 130 on Ctrl-C (recorded as failed), 128+N when a POSIX signal N kills it. Because of that, the child's own 2 or 3 cannot be told apart from tokenscope's; tokenscope's own pre-launch errors (exit 2 id exists, 3 invalid) print `tokenscope outcome:` on stderr.
When it has recorded, it says so on stderr: `tokenscope outcome: recorded <id>: passed (exit 0)`. The default
id is `run-<UTC time>-<8 hex>`. A time-window join counts every ledger call that started in the window, **including unrelated
concurrent work**; pass `--session` when you know it. If the store write fails the command's exit code is still returned and a warning is printed.

`tokenscope outcomes` with no `--results` reads that store (exit 3 if missing or empty); `--since DAYS` keeps rows recorded in the
last DAYS days (store only); a `recorded_at` more than 300 s in the future is excluded and counted in `future_recorded_at`. The store is validated strictly (an invalid line is an input error naming it). JSONL `--results` files may carry the same optional `score`/`kind`/`labels`, but an invalid value there is left unset and counted in `ignored_fields` (`score`, `kind`, `labels`, `recorded_at`), so an existing runner's file keeps working. promptfoo `score` is used when numeric and within [0, 1]; otherwise it is left unset and counted in `score_out_of_range`
(promptfoo scores can exceed 1; they are not clamped). JUnit has no score.

**Tasks that span agents.** `tokenscope task show` ([v2-attribution.md](v2-attribution.md#tasks-across-agents)) lists the outcomes whose id is the task's, or whose label
`task_id` names it (`--label task_id=ship --label attempt=2` for one attempt). It reads them beside the cost and derives neither from the
other. `outcomes` itself still joins by session or time only, not by task bindings.

## Quality-adjusted benchmarks

- `weighted_per_quality_point` = total weighted units of the tasks with calls **that have a score** / sum of their scores, with `scored_tasks`
  and a bootstrap interval (same machinery, withheld in the same cases). `null` with text `undefined: no scored tasks` or
  `undefined: scores sum to 0`. Unscored tasks are neither in the numerator nor the denominator.
- `small_sample: true` (and a printed WARNING) when fewer than `MIN_RELIABLE_N = 30` tasks joined. A rule of thumb, not a test:
  the numbers are still shown. Every cost ratio is printed beside its sample size.

## Grouping: `--group-by model|profile|kind|label:KEY`

Each group gets tasks, passed, joined / unjoined / unknown-usage counts, joined successes, pass rate with Wilson interval (over **all** the group's tasks), weighted per success and per quality
point with intervals, and `small_sample`. A task's model (or profile) is the one that carries at least 0.8 of its weighted
units whatever its unreported calls used; when none can, the task goes to `mixed`. For model/profile, tasks without calls go to `unjoined` and tasks whose model depends on calls without usage go to `unknown usage`. Both may belong to any other group, so they widen its intervals (`unplaced_tasks`).
For kind and label every task is grouped by its kind/label whether joined or not: pass rate covers all of them, cost metrics only those with calls (each beside its n). A missing kind is `unspecified`, a missing label `(none)`. A call whose model is not recorded counts as model `unknown`. Unknown usage is never
summed as 0. **Cost per accepted change** = `--group-by kind`, the `review` group (its weighted per success, over its joined tasks; read it with the group's joined/unjoined counts).

## Limitations

- Weighted units are a proxy; no price, discount or savings figure is derived.
- Intervals describe your sample of tasks, not the runner or model in general; small samples give wide intervals.
- Time-window joins can mix in unrelated work running in the same window (including from `outcome run`); prefer session ids.
- Scores are as recorded; tokenscope does not judge them. Groups are small: read each group's sample size first. Model/profile grouping is by dominant share, so mixed tasks are not attributed.
- Pass/fail is taken as the runner reports it; tokenscope does not check the verifier.
