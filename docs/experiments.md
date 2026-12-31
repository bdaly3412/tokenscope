# Experiments: which cost lever actually saves tokens?

Proxy, not billing. Stdlib only, zero model calls. **Association, not proof**: the report shows what moved after a
change, never that the change caused it. Tokenscope never edits Hermes config; the human applies the change, the tool
only records it and reads `config.yaml` (values of five keys) to check it was really set.

```
tokenscope experiment start E1 --lever idle_compact_after_seconds=3600 --from now --profile default --decide 14d --note "..."
tokenscope experiment list
tokenscope experiment decide E1 WHEN                                            # set or move the decision date; every move stays on record
tokenscope experiment report E1 [--control PROFILE] [--results FILE ...] [--json]
tokenscope experiment stop E1
tokenscope experiment start E1 --lever ... --from now --finding R04-698fc5      # the finding this change is meant to fix
tokenscope experiment link R04-698fc5 --experiment E1 | --eval BASE HEAD | --compress NAME
tokenscope compress-audit [--days 30] [--profile P] [--json]
```

State is `~/Documents/TokenScope-Reports/experiments.json` (`--store` overrides), written atomically (temp file +
`os.replace`). `--from` is ISO-8601 (naive = local time) or `now`. `--lever KEY[=VALUE]`: a dotted name is reduced to its
last part (`compression.threshold_tokens` -> `threshold_tokens`); `=VALUE` is what you expect to be set. `--decide` is the
[decision date](#the-decision-date): days after the start, such as `14d`, or a time.

**Against a finding.** `start --finding ID` records the experiment against an `optimise` finding, and `stop` then records its
result there; `link` does the same for a suite, or for an experiment that already began, which is marked as such. The finding's
path and whether a verified improvement still holds are in `tokenscope optimise --explain ID`
([recommendations.md](recommendations.md#following-a-finding)). An id is looked up in the last 7 days over all profiles, then in the
profiles you name; add `--days`, `--project` or `--claude-dir` if it was found with them. The verdict is the one `report` gives.
Record your outcomes before you stop: the result is recorded once, and the ledger keeps its rows for 7 days (90 for calls
ingested from agent files) unless you raise `TOKENSCOPE_RETENTION_SECONDS`, so a before window longer than that is only partly there.
`stop` also keeps the result of any experiment beside it in `experiments.json`; [`tokenscope history`](history.md) lists it.
Each kept result, and `report --json`, says how it was priced (`pricing`: token weights, model multipliers, thresholds and versions). Whether an improvement still holds is
worked out with the multipliers kept there, so changing `limits.json` later does not change the answer ([stored results](measurement.md#stored-results)).
Because a kept result is final, `stop` and `link` [wait up to 60 seconds](commands.md#how-long-a-command-waits) for new agent files, and keep none while the newest usage of an agent [could not be read](commands.md#automatic-update).
The experiment is stopped all the same: run `tokenscope experiment stop NAME` again, and the result covers the time up to the first stop. With
`--no-ingest` it is worked out from what is stored. `report` then says `inconclusive (newest usage not read)`.

## Worked example

The number that matters is weighted units per verified success, so record how your tasks ended before you compare.
`experiment report` reads outcomes only on `main` so far; in release 0.10.0 it does not.

```bash
# 1. Record how each task ended: a check's exit code, or your own verdict
tokenscope outcome run --session <session-id> -- pytest -q
tokenscope outcome record --id fix-142 --passed --session <session-id>

# 2. Note the moment you change one thing
tokenscope experiment start cap-output --lever tool_output_limit --from now --profile agent:claude-code

# 3. On the decision date that `start` printed, read the new work in and compare
tokenscope init
tokenscope experiment report cap-output
```

The session id is your agent's own; for Claude Code it is the transcript's file name. For Hermes, use `--profile default` and
skip step 3's `init`. **Before a Hermes study longer than three days, run `TOKENSCOPE_STUDY=1 tokenscope init` once**
([why](#when-calls-expire)).

The report is built to resist a flattering reading. From the synthetic demo (14 days of data, all three profiles, change
marked five days back with `--decide now`), abridged:

```text
VERDICT: no detectable change
cost vs same-length before: no detectable change -0.7% (90% interval -16.4..+15.6%)
quality: unclear (cannot yet rule out a pass-rate drop over 10 points)
  before: 7/10 passed (70.0%), weighted per verified success 1,202,221.5
  after: 8/10 passed (80.0%), weighted per verified success 976,152.5
cost per accepted task: unclear (-226,069.0 units, 90% -1,067,232.8..+362,299.5)
NEXT: record more outcomes: the pass rate cannot yet rule out a drop (only those of work done up to the decision date count)
```

Cost per success looks 19% lower and more tasks passed. With ten outcomes a side that could still be noise, so TokenScope does
not call it an improvement.

## The decision date

An experiment gets its verdict on one day, fixed when it starts. A 90% interval is made for one look: where nothing changed, one look calls
the cost lower in about 6% of experiments, and a look on each of days 3 to 14 in about 21%
([measured](measurement.md#one-look-on-a-fixed-date)). With the date, looking daily finds no more than looking once.

- **`--decide WHEN`** sets it. Without it, it is 14 days after the start (whole weeks, so weekdays and weekends weigh the same on both
  sides), or earlier if the calls are not kept for that long: [three days](#when-calls-expire) for Hermes and SDK calls at the default. A
  date that does not fit is refused, and the message says the latest one that does.
- **Before it** the report shows every figure and interval, and the verdict is `not due yet`. There is no `improved`, `worse` or
  `no detectable change` in any line. What would prevent a verdict anyway, such as `inconclusive (session ids missing)`, is shown at
  once, so that you can put it right. A pass rate that has fallen is a **warning** under `NEXT`, so that you can look at the failed
  tasks early. It is no verdict: with daily looks it appears in about 15% of experiments where nothing changed.
- **From the date on** the period up to the date is judged, and as much time before the change. Calls after it are in no comparison, so a later
  report judges the same period. It can still differ when something about that period changed: outcomes you record later that belong or may belong to it, calls
  read in late, or calls that expired. `stop` keeps the verdict; run it by the time that `start` names.
- **Stopping before the date** gives `inconclusive (stopped before the decision date)`: to stop on a good day is a look like any other.
- **Moving it** (`decide`) is allowed while the experiment runs. Each move is kept, with when it was made, and is shown in the report,
  in `optimise --explain` and in the kept result.
- **Only a date fixed in advance verifies.** If it was set or moved after a tenth of the period had passed, or the start was dated back that far, the
  figures could be seen first. Then a saving reads `improved (decision date not fixed in advance)`, which stays `unconfirmed`.
- **An experiment that 0.10.0 started** has no date. It is judged up to the day you look, as before, and its best result is that same limited
  one, before and after you stop it. `decide` gives it a date, but not one fixed in advance. 0.10.0 can read a store with dates, and ignores them.

`decision` in JSON holds the date (`at`), `state` (`waiting`, `due`, `stopped_early` or `none`), `fixed_in_advance`, `set_at` and `moved`. The date fixes when you
look, not what you look at: several experiments on one change, or another `--control` or `--results` after the date, are several looks.

## Method

- **Windows.** AFTER = start .. decision date (or stop, or now, if earlier). BEFORE = the same length immediately before start. Also a 14-day
  baseline immediately before start. Only the affected profile(s) are compared.
- **Normalised metrics** (so volume does not confound): weighted units per main call; per main-session-hour; cache_write,
  cache_read and output share of weighted units; mean/median prompt per call; calls per session; sessions above 160K;
  compression events (`aux_task == 'compression'`) and the cache_write over the next two main calls; idle-gap rebuilds
  (a main call after a >1h gap that writes >=30K cache) and their tokens; active days and total calls; model mix.
  Weighted units use the default weights (uncached 1, cache_read 0.1, cache_write 1.25, output 5) and the configured
  model multipliers.
- **Compression event.** For each compression call: last answered main call before, next two after, same profile and
  `session_id`. The later call may lie after the window. "Rebuilt" (inferred) = the next call reads <10% of its prompt from
  cache. A compression that continues in a child session shows as "no call after": the recorded parent is the same for a
  continuation, a subagent and a branch, so the next call is not known.
- **Interval.** Bootstrap (stdlib `random`, fixed seed, 2000 draws, fewer above 5,000 units) resamples *sessions*, not
  calls. It describes the answered calls that reported their usage; the verdict does not come from it.
- **Verdict.** `too little data` unless >=30 sessions each side, or >=10 sessions and >=3 active days each side. Sessions and
  days count when they hold an answered call, whether or not it reported usage. Calls without a session id do not count as
  sessions, but keep their cost and their answers. Which sessions made them is unknown, and that decides how wide the interval
  is, so while a main call on either side has none there is no claim about cost (`inconclusive (session ids missing)`).
  Auxiliary calls routinely have none and withhold nothing.
  `improved` and `worse` follow the claim rules in [measurement.md](measurement.md): the direction must hold per answered main
  call and for everything consumed (failed and auxiliary calls included), with every missing number set against it.
  `improved` also needs a fall of >=10% and no rise in rebuilds after a compression.
  - A main call whose outcome was not recorded counts as an answer on the dear side of a claim and not on the cheap side
    (`outcome_unknown_calls`), so a lost outcome never makes an answer look cheaper.
  - A failed call of unknown size is assumed to have used at most a full context, which is about 1.57 million units at the
    default weights. That one call can undo a small experiment. Recording the model's context size in `limits.json` lowers
    it. `break_even_per_failed_call` is what each such call must have used to cancel the saving.
  - Rebuilds: a later call that did not report its cache reads counts as rebuilt. If no compression after the change can be
    assessed, the result is `improved (rebuild not assessed)`. A main call without a session id, in the same profile and before
    the session's next answered call, may have been the one after the compression, so it leaves the rebuild unknown unless it
    says the same.
  - A main call that Hermes counted and that is not in the ledger may have cost anything (`calls_not_in_ledger`). One such
    call, in a session that may have been active in the compared periods by Hermes' own record, before or after the change, withholds
    `improved` and `no detectable change`: the result is `inconclusive (some usage unknown)`. `worse` stays only if it holds
    whatever they cost and both periods were surely recorded alike. A missing call of a delegated child may be in the ledger of
    any profile, so `worse` then also needs calls of every affected profile before the change. A session that `state.db` never counted
    and that has no calls in the ledger withholds `improved` too. What this cannot see, and what is done about other lost records, is in
    [measurement.md](measurement.md#lost-records). The verdict is about the recorded calls, and says so (`about` in JSON).
  - An auxiliary call without a session id may be of any session that ran then, so it never makes the interval narrower.
  - `inconclusive (some usage unknown)`: only the reported numbers show the change. `inconclusive (total use disagrees)`:
    everything is known, but the total did not follow. `inconclusive (periods recorded differently)`: the share of calls read
    from transcripts differs by more than 15 points (transcripts never show failed calls), or a profile has calls only after
    the change. `inconclusive (session ids missing)`: a main call on either side has no session id. Otherwise `no detectable change`, unless unreported usage could hide a change: then it is
    `inconclusive (some usage unknown)` too. The same comparison is made against the 14-day baseline.
- **Neutral control.** The same windows on a profile the lever does not touch (busiest other profile, or `--control`; while
  counted calls are missing, a saving must hold against every profile that may have been the busiest, separately for the
  same-length and the 14-day comparison). The
  control clears a result only if it surely fell by less than the change did. If it moved the same way the result is
  `inconclusive (control moved similarly)`, or `may have moved` when usage or session ids are missing. A control that is too small, or has
  unknown usage, calls missing from the ledger or unknown rebuilds, gives `improved (control not checked)`.
  A profile that `state.db` shows was active and that has no calls in the ledger may have been the busiest: then the result is `may have moved` too, also when
  TokenScope was never installed there. Name a recorded profile with `--control`, or install it there. `start` records the control's name (`control_at_start`),
  so that one which vanishes later is missed.
- **Same models.** If a model's share of the main calls differs by more than 15 points between the periods, `improved`, `worse` and
  `no detectable change` all become `inconclusive (model mix shifted)`, and a pass rate that fell is shown as
  `(quality regressed on other models)` without rejecting the change. **When the model is the change under test**, the shift is that change:
  `worse`, `no detectable change` and a rejection on quality stay. `improved` is still withheld, because the two models did different tasks:
  compare them on the same ones with [`tokenscope eval`](eval.md). TokenScope knows this from the lever's name: `model.default`, or
  `model`, `route`, `router` or `routing` as a word in the last part of it (`model-choice`).
- **Same work.** This holds for every lever. Each side's main calls are split by [project](projects.md). If a project's share differs by more than 15 points, the
  periods did different work: `improved`, `worse` and `no detectable change` all become `inconclusive (project mix shifted)`. A
  pass rate that fell is then shown as `(quality regressed on other work)` and does not reject the change. If the projects of more than 15% of
  the calls on a side are not recorded, a shift can be neither shown nor ruled out: `improved` becomes `improved (projects not known)`, and other
  verdicts stay. That is always so for OTLP sources, for SDK events without a `project` and for work in the home folder. The 14-day baseline and the control are
  checked the same way, each with its own projects. In `--json`: `project_mix_shift_points` and `project_mix_flag`, `null` when not known.
- **Calls that were never recorded.** The verdict is followed by the [capture state](measurement.md#calls-that-were-never-recorded) of each profile. Use that the
  source counted and stored no call for is set against the claim (`capture_gap_sessions`, `capture_gap_at_most` per side). `not_checked`
  is stated and withholds nothing.
- **Calls that are no longer stored.** If TokenScope deleted calls of either period, because they expired or the ledger was full, the
  verdict is `inconclusive (calls no longer stored)`: what is left is the end of the period, not a sample of it. `no_longer_stored_before`
  per side says up to when calls may be gone (`null`: none known). A record that began inside the period, or that lost only calls from before it, keeps its
  verdict. What can still be said then: [When calls expire](#when-calls-expire).
- **Quality guard.** Outcomes (the outcome store written by `tokenscope outcome record|run`, or `--results` files) are
  joined to the ledger as in `tokenscope outcomes`. An outcome counts only if it covers at least one call of an affected
  profile (known usage or not) and ALL its calls fall inside BEFORE or inside AFTER, so its cost never crosses the start;
  an outcome whose session spans a window edge is skipped and counted. Per side: pass rate and weighted units per
  verified success (a lower bound when some calls have unknown usage, which the report says). With >=10 outcomes each
  side, the 90% Newcombe (hybrid score) interval of after - before pass rate gives `held` (lower end >= -10 points),
  `regressed` (interval entirely below 0) or `unclear`. It is `not checked` with fewer outcomes, or with no verified
  success on either side. Outcomes that share a call are not independent: the result must hold with and without them, and it
  is `not checked` when fewer than 10 others are left on a side, so record one outcome per session. Outcomes share calls when one names a
  session that may have delegated the other's, by any profile's `state.db`, also when the calls that would show it are gone. An
  outcome that names no session, also one tied to calls by its own times, may share the calls of a whole delegation tree or of
  one long session, so it can withhold the answer, and while there is one that was tested since the before window began there is no
  claim about cost per accepted task. Outcomes tied by time to main calls without a session id, or made while a session ran that is missing
  calls, count as sharing too. The whole ledger is
  read, so a session that began long before the windows shows as spanning. The top-level `VERDICT` is the cost verdict gated by
  quality: `improved` stays only when quality `held` **and** everything spent per accepted task fell (90% interval below 0,
  unsuccessful tasks included). Otherwise it reads `improved per recorded call (quality unclear)`, `(quality not checked)` or
  `(cost per accepted task unclear)`; if the cost per accepted task rose it is `rejected (cost per accepted task rose)`, a regression turns it into `rejected (quality regressed)`, and any other verdict
  gains `(quality regressed)`. `vs_same_length` keeps the ungated cost verdict. Skipped outcomes are counted by reason.
  A task without calls in the ledger may have cost anything and may belong to either side, so it blocks a fall in cost per
  accepted task and counts against `held` and `regressed`. The report names how many there are, and how little they would have
  to have used for the claim to hold (`break_even_per_unjoined_task`). Tasks tied to calls only by time block it too. So does a call
  without a session id that may be a task's. A task may also have run outside its side when its session began earlier or some of its calls are missing.
  `quality.unplaced` counts these per side, and the result must hold with and without them.
- **Next steps.** The report ends with `NEXT:` lines: keep it running, record outcomes, revert, or keep the change.
- **Config check.** The lever keys (`threshold_tokens`, `proactive_prune_tokens`, `idle_compact_after_seconds`,
  `target_ratio`, `protect_last_n`) are read at `start`. The report warns if the lever was not set at start, differs from
  the expected value, or has changed since.
- **Confounders, always listed:** model mix and project mix (each flagged above 15 points, or the reason why the projects are not known),
  different tasks inside the same projects, workload size.

## When calls expire

A report compares as much time before the change as after it, so both periods are stored whole for half as long as calls are kept:
**three and a half days for Hermes and SDK calls**, which are kept for seven, and 45 days for calls ingested from agent files. The latest
decision date leaves you a day to read the verdict: three days after the start, or 44.5. `experiment start` says until when both periods
are whole (`comparable` in JSON).

**To compare for longer, keep the calls before they expire.** `TOKENSCOPE_STUDY=1 tokenscope init` notes a
[study](everyday-use.md#study-mode) in every ledger, also for the calls that are already there. A longer `TOKENSCOPE_RETENTION_SECONDS`
helps only Hermes and SDK calls made after you set it.

After that the verdict is `inconclusive (calls no longer stored)`, however few or many calls are left, and running longer does not
help. The report then adds two things:

- **The periods that are still whole** (`stored_comparison`): the longest equal periods next to the change, for example the last two days
  before it and the first two after it. All the rules above apply to them, the task guard included. The clock alone sets their length: the time
  up to which calls are gone. Nothing the calls say moves them, and you cannot choose them. They get shorter every day, so at 12 sessions a day there is an answer until
  day 5. It is an answer about those days only. It does not replace the verdict, is not kept as the result of the experiment, and verifies no
  finding: the days just before a change may not be like the longer period. The day you look sets their length, so a saving always reads
  `decision date not fixed in advance`, and before the decision date there is no answer here either.
- **What the daily history can say** (`history`): `tokenscope history --days N`, with N the days since the change, when its sums hold every
  day of both periods. It compares a week at least. Hermes adds its calls by itself; for [SDK calls](history.md) run `tokenscope history update`
  before they expire. If it cannot answer either, the report says why.

## What "meaningful" means (declared before looking)

>=10% fewer weighted units per call, 90% interval excluding 0, no rise in compression-after-rebuilds, and pass rate
held: >=10 outcomes each side and a 90% interval that rules out a drop of more than 10 points. Quality is only as good as
the outcomes you record (tests, exit codes, reviews); with none, the verdict says `quality not checked`.

## Catalogue

| id | lever | how measured |
|---|---|---|
| E1 | `idle_compact_after_seconds=3600` on `default` | idle rebuilds count/tokens, cache_write share, wu/call |
| E2 | CCE-first / line-range reads habit | `tokenscope tools`: cce call share, repeated reads; wu/call |
| E3 | terminal output cap plugin (future) | `tools --terminal` result tokens and re-read; wu/call |
| E4 | lower base prompt on `default` | median prompt, `whatif` (g) predicted vs measured |
| E5 | compression threshold change | run only after `compress-audit` shows the current events' cost (n per profile) |

`tokenscope whatif` (g) bounds what a smaller base prompt could save (5/10/15K per call, upper bound) and (h) lists the
weighted units spent on 1M-context variants in sessions that never passed 160K. They are simulations, not experiments.
