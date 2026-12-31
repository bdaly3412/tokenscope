# Measurement rules

What a TokenScope number means, and what it may be used to conclude. This is the authority: `tokenscope/measure.py` implements it, and a report that disagrees with it is a bug.

## Weighted units

`cost = uncached x 1 + cache read x 0.1 + cache write x 1.25 + output x 5`, times the model multiplier if one is configured. `input_tokens` in the ledger is the **total** prompt, so `uncached = input - read - write`; adding the cache counters to it would count them twice. Reasoning tokens are part of output and are never added.

Weighted units are a proxy for relative use. They are not money, and not a provider's quota.

## What a call can be

| State | When | Weighted cost |
|---|---|---|
| Observed | all four counters reported, `read + write <= input` | one number |
| Observed zero | all four reported as 0 | exactly 0 |
| Partly observed | input and output reported, a cache counter missing | an interval with both ends |
| Lower bound only | input or output missing | at least what was reported; no upper end |
| Contradictory | `read + write > input` | nothing can be said: from 0, no upper end |
| Not applicable | no call was made | an exact 0 for that period |
| Not covered | before the profile's first row | `null`, not 0. A period that starts earlier is partly recorded: no change figure, `covered: false`, and `check` says how many hours it measured |

A cache-read percentage does not require a cache-write counter: `optimise` reports the share over consistent calls with a reported cache-read count and labels partial input coverage. When no such nonzero input exists the share is unknown. Weighted usage still follows the four-counter rules above. The Codex cache-read reporting correction was contributed by [KingDing](https://kingding.co.uk/).

Estimates (what-if, cache simulation, counterfactuals) are separate reports and are labelled as estimates. They are never added to observed totals.

## Intervals

For a call with input `I`, let `rest = I - known cache parts`. Each token of `rest` was uncached or in a cache bucket whose counter is missing. Cost is linear in that split, so the extremes put all of `rest` in the cheapest or the dearest allowed bucket. For example, 100,000 prompt tokens with no cache counters cost between 10,000 and 125,000.

- **Sum:** add the low ends and add the high ends. One call without an upper end leaves the total without one.
- **Change** from `[b1, b2]` to `[a1, a2]`: from `a1 / b2 - 1` to `a2 / b1 - 1`. A drop is established only if the upper end is below 0.
- **Limit** `L`: `ok` if the high end is at most `L`, `breach` if the low end is above it, otherwise `unknown`.

In JSON, `weighted_bounds` is `[low, high]`, and `high` is `null` when there is no upper end. `weighted` stays the sum of the calls that could be weighed: read it together with the unknown-call count beside it.

## Which calls are counted

One ledger row is one **attempt**. Main-call retries are separate rows, one for each failure and one for the answer.

- **Totals** (`today`, `week`, `models`, `sessions`, `projects`, `trend`, `windows`, `check`, `outcomes`, `experiment`, `diagnose`, MCP usage) cover every attempt. Failed calls usually report no usage, so they make a total a lower bound.
- **Reports about answers** (latency, prompt size, cache behaviour, `optimise` rules, `anomalies`) cover answered calls only.

## Calls that were never recorded

That every recorded call reports its counters says nothing about calls that were never recorded. Each ledger has a **capture state** for that, apart from its counter coverage:

| State | Means |
|---|---|
| `reconciled` | the source keeps a total of its own, every session was compared with it, and the recorded calls account for all of it |
| `partly_stored` | every session was compared and nothing was missing from the calls that were read, but the ledger does not hold all of them |
| `known_gap` | the source's own total of at least one session holds more than its recorded calls |
| `not_checked` | anything else: the source keeps no such total, or not every session could be compared. Never read it as complete |

**Which sources.** OpenCode's session totals and Codex's running total are compared at `ingest`. The ledger keeps, per session, only what is missing: four token counts, two times and a hash of the session id. A total that holds less than the recorded calls can vouch for nothing, so its session reads as not compared. A session that made calls and left no number at all has a gap of unknown size. Claude Code, OTLP and SDK ledgers have no total, so they are always `not_checked`. So are Hermes ledgers: Hermes counts calls and not tokens, and that count has a rule of its own ([Tasks](#tasks), [Claims](#claims)).

**`partly_stored` is not a gap in what was recorded.** An older ledger reads this way without anything being wrong: calls read from an agent's files are kept for 90 days. `tokenscope health` then says "yes, when they were read", and from when the calls are stored. `capture` there has that time (`stored_from`), the number of sessions it concerns (`sessions_partly_stored`) and the reason (`not_stored_because`): `expired`, `ledger_full`, or `not_read` when an ingest was told to begin later (`--since`) and the files were never all read. It is no reason in the data line, which names a window that starts before the stored calls ([Data health](#data-health)). A report asks only about its own window, so one whose window lies inside the stored time reads `reconciled`. `known_gap` and `not_checked` come first when they apply too. `history` keeps the sums of calls that expired, so it leaves this out.

**A known gap is set against the claim,** in `check`, `history`, `experiment`, `outcomes`, `counterfactual`, `route simulate`, `route recommend`, `optimise` (tasks), `eval` and `compress-experiment`:

- **Size known: it is the bound.** The missing tokens are priced by the interval rules above and with the dearest configured model multiplier, because the model is not known. That amount is added to the *most* the side can have used, and never to the least. So a small gap leaves a clear saving standing, and a gap that could reverse the claim withholds it.
- **Size unknown: no upper end.** The report says so.
- **The count stays that of the stored answers.** A missing call adds to the cost and never to the calls it is divided by. Otherwise a change that moves work into calls the source does not store would look like a saving.
- **When a missing call ran is not known.** The gap counts in full in every period that its session touches.
- **A budget is a claim too.** `check` says `ok` only when the limit holds with the gap, and a gap never proves a breach. It may belong to any route. A missing call may be a cache rebuild, or an idle one that was waste, if the missing cache writes are large enough for it ([rules](outcomes.md#tokenscope-check-budget-gate-for-ci-and-cron)).
- **Another model may have cost more.** `route simulate` prices a gap that the policy could move at its most on the new model, with nothing read from cache, and takes nothing off for what it cost before ([rules](routing.md#policy)). `route recommend` applies this to the training window and the holdout. A task whose gap could change which model it ran on is no evidence for any model.
- **`compress-experiment` is stricter.** A gap of any size there makes the cost of the pair unknown, so no saving is shown. Its paired interval can become narrower when one ratio moves, so the two ends of a gap do not bound the result.

**`not_checked` withholds nothing.** It is stated beside the verdict instead (`check`, `counterfactual` and `route` state it in `data_trust.capture` of `--json`). No evidence that a call is missing is not evidence that one is, nothing says how much it could be, and a rule that withheld on it would end every comparison for the sources that keep no total. The claim is then about the recorded calls. A *known* gap differs: there the source itself says that something is missing.

**Not covered.** Gaps do not reach the context rule of `check` (it judges the last recorded call of a chat), `budgets suggest`, the prices per model and the plain totals of `today`, `week` and the like: these are about recorded calls, and the reports with a data line name the gap there. A request that the source leaves out of its own total as well cannot be seen. Codex does that with the request that compacts a session: it is recorded but not in the total, so one that was lost leaves no trace. Neither can calls of a session whose files were deleted before they were read. Comparisons are kept for 400 days, like the history. A ledger filled by an earlier version is `not_checked` until the next `ingest`. When several shorter ingests came before the first full one, only the start of the first is known, not a gap between them.

## Shares

A share of the window is "part of everything used". When a call cannot be counted, the counted total is only a lower bound, and a share of it would be too high. So in `optimise` a share of window input or weighted units is `null` unless every call of the window reported what the total needs (the largest project is then not named either), and a threshold on such a share is tested against the least it can be: the part against the most the other calls allow (`measure.bounds`). A comparison of rates between groups is made with this group's least against the others' most. Sequence rules (context growth, cache rebuilds) do not compare two calls across one whose prompt size is unknown.

The other reports follow the same rule:

- **A share of an incomplete total** is withheld, given as an interval, or says what it is a share of: `share_basis` is `total` or `known usage`. A share of known usage never starts a recommendation.
- **A rate** over the calls that reported both its halves (`measure.cache_read_share`) is allowed, because both halves describe the same calls. It is not a share of the window.
- **Order.** Models, sessions, projects and flagged sessions are listed by the least they can have used (`weighted_bounds[0]`), so a large session with a missing cache split is not listed last.
- **A partial sum** is printed as `at least`. A weighted total includes what its incomplete calls did report, so it reads `at least N`, or `between N and M` when only the cache split is missing.

## Adding a report

Use `tokenscope/measure.py`: `add` and `bounds` for weighted units, `total` and `tally` for one counter, `public` and `figure` to show them. `tests/test_measure_inventory.py` fails when a function in the package

- calls the row price (`diagnose.weighted`, which refuses a row of unknown usage), or
- adds up, averages or reads as 0 a raw counter, in Python or SQL,

and is not listed there with what it does about calls that did not report. The check follows names inside one function, so a sum split over two functions can escape it. The hiding tests are the second guard: in that file for `optimise`, in `tests/test_report_contract.py` for the other reports that compare, rank or gate, and in `tests/test_claims.py` and `tests/test_evidence_placement.py` for outcomes, experiments and routing.

Outside the contract, on purpose: source readers and `export` (they pass on each counter, or null), latency (a rate over calls that reported), and `whatif` and `route simulate` (labelled simulations over known calls, with the others counted).

## Identity

A session is `(profile, session id)`. Ids are not assumed unique across profiles. Project, model and parent come from the session's own `state.db` when several profiles share an id, and the parent is the session of that `state.db`. A shared id that its own `state.db` does not have is in no project and is a delegation tree of its own. A task outcome can name the profile beside the id; it is then joined to that session only, and is unjoined when no ledger has the pair. For an outcome with the bare id of a shared session TokenScope does not guess: the task is unjoined, and the report names the profiles it could mean.

A ledger that exists but cannot be read is named in `unreadable_ledgers`. Totals are then lower bounds, `check` cannot answer `ok`, and `outcomes`, `experiment report`, `counterfactual` and `route` refuse to conclude. When the update before a report could not read the newest usage of an agent, [no verdict is given either](commands.md#automatic-update); totals are then those of the time the report names.

## Who is counted

Decide who belongs to a figure from identity, time, kind and outcome only, **never from whether usage was reported**. An item without usage stays in the figure: as a wide interval in the cost, and as one in the count. Leaving it out makes missing evidence look like a saving.

- **Totals.** `null` when there were calls and none reported usage; 0 only when there were none, or every one was observed zero. A total covers failed attempts, or says how many it leaves out.
- **Counts that depend on a counter** (prompts over a cap, cache rebuilds). Each item says yes, no or nothing. The count is the number of yes, with the number that said nothing beside it (`..._unknown`); it is `null` when none of them said (`measure.tally`).
- **A 0 that says nothing.** Codex sends 0 cache writes with every answer. So when a provider and model read from cache but never report a write in the calls at hand, their writes count as not reported, and every rebuild count and limit on them is unknown, not 0 (`measure.silent_writers`). One write above 0 makes their other zeros real. Token totals and weighted units still use the 0 as sent.
- **Answered** means `measure.answered`. A stream handed off before it finished is an attempt, not an answer.
- **Coverage is per profile.** A profile's record starts at its own first row; before that its use is unknown, not 0. Calls do not always expire in the order they began: after a lowered `TOKENSCOPE_RETENTION_SECONDS`, or with two processes that set their own, newer calls can go while older ones stay. The record is then whole only from the last deleted call on. The older calls stay in every report, as a lower bound. A change figure needs every profile with calls in the later period to be covered from the start of the earlier one; otherwise it is `null` and the profile is named. A profile that has calls in the earlier period and none in the later one is named beside the figure: it may have stopped working or stopped recording.

## Tasks

- **Tied to a task.** By the recorded session id, or by a recorded parent session: established. By running at the same time: **inferred**, because another agent's calls fit the window too. Reports count tasks by kind of link. An inferred link can be reported, but it cannot support a claim.
- **Cost of a task** is the sum of the intervals of its calls. A task whose calls reported nothing costs "at least 0", and stays in the group. A task that starts before its profile's first row is a lower bound. When a session's start is not recorded and it is first seen within an hour of that row, it may have begun earlier: it has no upper end either. The hour is fixed, for the reason given under Claims. A start is taken only from the profile's own `state.db` entry, never from another profile's session with the same id.
- **Hermes' own call count.** `state.db` counts the answered main calls of each session (`api_call_count`). If the ledger holds fewer, calls are missing: the task has no upper end and may have run at another time. A count that agrees does not say when a task began: Hermes does not count failed calls, so an earlier one may be lost. The recorded session start decides that. A count of 0 or none says nothing (transcript and SDK sessions, older Hermes versions), except that a session with a count of 0 and no messages was opened and never used, so it has lost nothing.
- **Deleted calls.** When a ledger deletes calls that expired, or a full one does not keep the oldest, it notes for each session when the first and the last of them were made (the session as a hash). An `ingest --since` notes the calls it leaves out in the same way, until an ingest reads them. A task whose sessions lost calls has no upper end and counts against every claim, whatever is left of it: in `outcomes`, `counterfactual`, `route` and `optimise`. `task show` says `at least`, and `anomalies` does not place the task on a day. Calls that an earlier version deleted have no such note. Then a task is affected when a session of it may have begun before the last of them: by its recorded start, or without one when its first call in the ledger is less than 30 days later. The 30 days are fixed. A deleted call that names no session may be anyone's, like one that is still there (below).
- **Which group.** A task the record may hold only in part (any case above, or the next point) is not placed by the calls that survive: by model or profile it goes to `unknown usage` and counts against every group, in `--group-by`, R10, R16 and the counterfactual.
- **Calls without a session id.** A call other than an auxiliary one, made at any time after the compared tasks began (from an hour before the first started), may belong to any of them: a session can go on days after its result was recorded. None of their costs has an upper end then. One such call (an SDK call that passed no session id is enough) can therefore withhold R10, R16, the counterfactual, `route recommend` and an `outcomes --baseline` direction. Auxiliary calls (titles, compression) routinely have no session id and are not counted: they give the cost of the tasks that may have made them a higher upper end in `experiment`, and a lost one is not detected. A call made before that period does not block.
- **Delegation and shared ids.** An id that two `state.db` files list, or two ledgers use, is shared: a task named by it alone is unjoined, even when one profile's calls are gone. A task that names the profile too is joined to that profile's session. A child's parent is read from the entry of the profile whose ledger holds its calls. If the possible parents still differ, the child is added to none of them and none of them has an upper end.
- **Cost per accepted task** is everything the group's tasks used, accepted or not, each call once, divided by the accepted tasks. The single number describes the tasks that have calls in the ledger, and says how many have none (unjoined). Its bounds describe the whole group: an unjoined task costs from 0, with no upper end. Whenever an upper bound is `null`, `lower_bound` is true and the text says `at least`, except when the figure holds calls tied by time only (next point); where the whole group can be below that figure, `all tasks:` gives the range.
- **Calls tied by time only** may be another agent's. They are shown in the figures, marked as tied by time, and never raise an `at least` figure: a figure that holds any has `lower_bound` false and no `at least`, its `_bounds` start from the calls tied by session, and `weighted_per_passed_at_least` counts those only. `all recorded use` counts every call once, tied or not.
- **In a claim**, an unjoined task, or one with an inferred link, also costs from 0 with no upper end. It is not left out: otherwise losing the link of an expensive rejected task would look like a saving. Tasks that share calls count as one unit. `outcomes.claim_units` does all of this.
- **Nothing disappears.** Use in a period = use tied to a task (each call once) + use tied to none. Both parts are shown.
- **Order of a report about efficiency:** total; per accepted task; per attempted task; acceptance rate; per answered response; per attempt. Per-call figures are diagnostic. Whether a rejected task was *completed*, and human correction time, are not recorded, and are never derived.

## Claims

A claim is a direction: improved, worse, cheaper, regression. `tokenscope/claims.py` is the only test for one, and experiments, `eval` and paired outcomes all use it.

**A damaged outcome store supports no claim.** A torn (not JSON) line, or a result without `recorded_at`, could be any task, an expensive rejected one included; with a `--since` or `--days` window, so could a result dated in the future. Then `outcomes --baseline` (store as the current side), `counterfactual`, `route simulate`'s quality gate, `route recommend` (and `--write`), `optimise` R05/R10/R16 and the experiment quality guard withhold and say why; a cost-per-call `improved` reads `inconclusive (outcome store damaged)`. The store is append-only, so a torn line before a result recorded before the requested window is older than the window and does not block. `--replace` keeps torn lines; to clear one, check it and remove it by hand. `--results` files are not the store.

**Holdout and cut.** `route recommend` refuses when the holdout outcomes contradict the target, or could once rejected tasks whose model is not established are counted on the target. For the training evidence, a sessionless call after the cut counts like any other: tasks that may have gone on past the cut are not evidence for a model. A task whose first deleted call was made before the cut, or at an unknown time, may straddle it: it counts in the holdout only against a model.

1. **Every missing number is set against the claim**: the least possible on the side said to be dear, the most possible on the side said to be cheap. No upper end on the cheap side means no claim.
2. **One assumption:** a *failed* call of unknown size used at most a full context written to cache plus a full answer (1,000,000 and 64,000 tokens, or the model's recorded context). It is a fixed limit, not the largest call seen: a limit read from the data falls when a large call loses its usage, and that alone could create a saving. `break_even_per_failed_call` says how small these calls would have to be for the saving to hold. Totals and `check` do not use the assumption.
3. **At least two independent units on each side.** Resampling one unit shows no spread, so any gap would pass. Tasks that share calls are one unit.
4. **A task in one result set only withholds the direction** of a paired comparison: the other set proves that the task exists.
5. **Both sides must be recorded the same way.** Transcript sources never show failed calls. A comparison between a source that shows them and one that does not is `inconclusive`.
6. **A period whose calls were deleted supports no claim.** TokenScope deletes calls that expired, and a full ledger does not keep the oldest. What is left of a period is its end, not a sample of it: 20 days that cost the same as the next 20 can look 30% dearer when only their last 4 are left. So `experiment` says `inconclusive (calls no longer stored)`. Beside that it compares shorter periods that are stored whole, [set by the clock and never by the data](experiments.md#when-calls-expire), and says which; that result verifies nothing. An `eval` attempt has an unknown cost. This needs a sign that calls of the period itself may be gone: the [history](history.md) saw more calls on a day than are left, or it is not known when the deleted ones ran. A record that began inside the period lost nothing, and calls deleted from before the period change nothing. `week`, `trend` and `check` need a record that covers the whole period, whatever the reason; a task without its calls has no upper end; `history` compares the sums it kept.

**Removing evidence cannot create a claim.** Keep the rows, and each row's profile, session, kind, outcome, model and time. For experiments, keep each session's recorded folder too: without it a shift of projects no longer shows, and the result can read `improved (projects not known)`, which is never a verified improvement. Blank any counter or usage block, or remove a task's link to its calls. Then every reported interval still contains the old one, and no claim appears or changes direction. It holds because the resampled units stay the same, and in every resample the difference at the ends is at least the difference at any possible value.

**Where something belongs is evidence too.** Which side of a change, which day, which session or which model a task or call belongs to is not read off the calls that happen to survive. If a recorded session start, a session without calls or a call without a session id shows that it may belong elsewhere, a claim must hold with it there as well:

- **Experiments:** a task that may also have run outside its side is counted in `quality.unplaced`; `held`, `regressed` and any claim about cost must hold with and without it. One call without a session id can put at most one task in doubt, but any task, so while one does there is no claim about cost. A task with a session that has no calls, whose other calls are in other profiles only, counts as a task without calls: a child's calls may be in any profile's ledger, not only in that of the profile that lists it. Outcomes that share calls are not independent, so the result must also hold with and without those. How the calls of a task without any were recorded is unknown, so there is no claim about cost if they could have made the two sides differ (rule 5). A main call that Hermes counted and the ledger lacks (`calls_not_in_ledger`) may have cost anything, in every period its session may have reached: from its recorded start to an hour after `state.db` last saw it active, or without an end when that is not recorded or lies before the start. While one is missing on either side there is no `improved`, because the model mix, the rebuilds and how the calls were recorded can be read only from the calls that are left. The calls that survive never narrow this. Only a delegated child may have been logged by another profile; calls under the id of any other session are not that session's. The control is the busiest unaffected profile; while calls are missing, a saving must hold against every profile that may have been it, in each comparison. A delegated child without a call in any ledger counts from the first row that a hook wrote in any profile, also when the profile that ran it never had TokenScope: that looks the same as a lost record, so one such child withholds `improved` for a profile that is recorded in full. It may have been logged by any affected profile, so there is no `worse` either unless all of them have calls before the change. An outcome that names no session may have named the one that delegated others, or that others ran in, also when its own times tie it to calls. It puts every task of one delegation tree in doubt, and there is no claim about cost, because which tasks are one unit is not known. While a main call on either side has no session id, there is no `improved`, `worse` or `no detectable change`: which session made it decides how wide every interval is, and the report reads `inconclusive (session ids missing)`. While the control has one, it cannot be cleared. A session that has no count of its calls in `state.db` is missing some, how many unknown, when it has no row or was active more than an hour after its last one. What else can be lost is under [Lost records](#lost-records).
- **`anomalies --outcomes`:** a task that may have begun on another day is counted in `unplaced_tasks` and set against each verdict. If none holds, the verdict is `record incomplete`.
- **Sessions and project days:** a flag must hold wherever the calls without a session id, or without a project, belong. Auxiliary calls routinely have no id and are left out of this.
- **A ledger that cannot be read** belongs in every baseline, so `anomalies`, `profile` and `optimise` R08 flag nothing and say so. Ask for the other profiles with `--profile` to have them judged alone.
- **`route recommend`:** a task without calls counts in every part (training, holdout) it may have run in. A result recorded after the cut does not show that the task ran after it.
- **`route simulate`:** a call whose position in its session is uncertain is left out of the prices when that decides its route or its cache, and set against the saving (`calls_of_unknown_position`). That includes sessions with fewer calls than Hermes counted and, without a count, sessions whose first call came more than 30 seconds after they were opened. A main call that Hermes counted and the ledger lacks may have cost anything on the new model, so there is no saving (`calls_not_in_ledger`) while the policy could move one. Another profile's calls under the same id do not stand in for it, unless the session is a delegated child. This looks at the whole ledger, not only `--days`: when the missing call ran is unknown, so one such session withholds the saving until its rows are pruned. A profile without any row may never have been recorded: without `--profile` the report is about the others and names it (`profiles_not_recorded`); name it with `--profile` to set its calls against the saving. A delegated child without a call in any ledger is set against the saving in every report, because any profile may have logged it. **Not covered:** a session without any row that began before its profile's first row, because it looks the same as one from before TokenScope was installed; a session cut by retention; lost auxiliary calls, which nothing counts; a lost first call when Hermes has no count and the next came within 30 seconds of the start; and a lost call when the ledger holds more answered calls than Hermes counted, as it can when a reply was cut off at its length limit. The 30 seconds work the other way too: without a count, complete sessions that were opened long before their first call establish no saving.
- **`optimise` and `profile`:** a ledger that cannot be read may hold calls of any task, so no comparison or cost of tasks is given, whichever profiles were asked for.

### Lost records

What `experiment` does when records are gone (#279):

- **A control that lost every call.** A profile that `state.db` shows was active, and that may have made more calls than the busiest recorded one, may have been the control: the result is `inconclusive (control may have moved similarly)`. A profile that never had TokenScope looks the same. Name a recorded one with `--control`. `experiment start` also keeps the control's name and its last call before the change (`control_at_start`), so one that vanishes with its `state.db` is missed too.
- **Calls of unknown session.** An auxiliary call without a session id may be of any session of its profile that ran then (from its recorded start to an hour after `state.db` last saw it active, or without an end). It is no unit of its own: the cost of these calls is shared out so that no way of giving each to a session would spread the sessions further around the ratio, and the claim must hold with that. The calls a task may have made are added to the most it can have used.
- **Sessions of unknown parent.** A session with calls, where `state.db` has no entry for it or for one above it, may have been delegated by any task that began before it ended: there is no claim about cost per accepted task, it doubts one task's side, and a task seen only in other profiles counts as one without calls when such a session ran in an affected profile. Claude Code and SDK sessions name no parent, so theirs says nothing. Nor does a home without any `state.db`: its projects are not known either, so the best it can say is `improved (projects not known)`, which verifies nothing.
- **An id of two ledgers.** A child that an affected profile lists, and whose calls are only in another profile's ledger, may have lost its own: its task counts as one without calls instead of leaving the quality guard.
- **A session that `state.db` never counted** and that has no calls, or was active more than an hour after its last one, withholds `improved` as a counted call does. A count of 0 does not: Hermes then says that nothing was answered.

**A verdict is about the recorded calls.** Calls that are gone and that their source did not count leave nothing to see: failed and auxiliary calls, any call of a session without a count, also when all but one of them are gone and no later activity time shows it. So the report says `improved per recorded call`, and `about` in JSON and text says what is not noticed. Why it does not withhold: in 300 complete synthetic homes, `improved` in any form was given 103 times. Withholding it when a session has no count would have taken all 41 of older Hermes versions and of ledgers without a `state.db`, and none of the 62 of a Hermes that counts. Withholding it when a failed or auxiliary call could be missing would have taken all 103, because no source counts those. Taking a count of 0 for a missing one would have taken 21 of the 62, for one session that was opened and never answered. The [daily history](history.md) does notice such a loss once it has summed the day: the verdict is then `inconclusive (calls no longer stored)`.

**Still not covered, on purpose:** a delegated child that only another profile's `state.db` lists, when an affected profile loses the calls it made under the same id: nothing there names the id any more, so its task looks like any other task of that profile. The same goes for a child with as many calls left under its id in another ledger as its own profile counted, when its task has other calls in an affected profile: it looks like a child that ran there, which is ordinary. Withholding on either would silence every home in which profiles delegate. The daily history notices the calls that are gone in both. A task's auxiliary call on the other side of the change that lost its id no longer shows that the task spans the change either.

**Unusual use is said of what was judged.** `anomalies`, the dashboard and `optimise` R08 count the days and sessions that could be judged, and name the others with the reason. None judged is unknown (`null`), not 0 unusual. Days whose calls have expired are judged by the sums of the [daily history](history.md), as long as every day since is wholly recorded ([anomalies.md](anomalies.md#days-whose-calls-have-expired)).

**Anomaly flags** follow the same rule, for high flags and for flagged days in either direction. Every baseline session, day and project day is kept, as the interval its counters allow (weighted units; peak prompt, with no upper end if a call lacks its input; rebuild rate, up to every call with no cache-write counter; cache-read share). A flag must hold with the nearer end of the value, against the nearer end of the median's range, over the largest spread those intervals allow; where the values could all be equal, or could have a median deviation of 0, it must also survive that case. Otherwise the reason is `too uncertain: unknown usage`. Consequence: a baseline that is mostly unknown flags nothing, and neither does a near-constant or near-zero baseline with a single member of unbounded size. A prompt of 0 tokens is assumed not to happen. `tests/test_anomalies_monotone.py` checks this on random populations. **Not covered:** calls that are gone from the ledger, also when Hermes counted them. Without the dear calls of the baseline an ordinary session or day can be flagged, and `anomalies` does not compare the ledger with Hermes' count. Nor is an auxiliary call that lost its session id: its session looks smaller, and such calls routinely have none, so they do not withhold a flag.

## Experiments

`improved` needs all of these, on the [decision date](#one-look-on-a-fixed-date):

1. A drop of at least 10% per main call, with a 90% bootstrap interval that excludes 0.
2. The same drop in **everything consumed per answered main call** (failed and auxiliary calls included), with every missing number set against the claim: the least possible before the change, the most possible after it.
3. Pass rate held, and less spent **per accepted task**, unsuccessful tasks included. Without task outcomes the result reads `improved per recorded call (quality not checked)`: cheaper calls are not a cheaper task, because the change may need more of them.
4. The rebuild and control checks described in [experiments.md](experiments.md).
5. The same work: no model's and no [project's](projects.md) share of the main calls differs by more than 15 points. With other projects or models there is no `worse` and no `no detectable change` either, unless [the model is the change under test](experiments.md). If the projects are not recorded, the result is `improved (projects not known)`.

`worse` must pass the same worst-case test the other way round. If a claim holds only when missing numbers are ignored, the result is `inconclusive`, and `break_even_per_failed_call` says how much each failed call would have to have used to cancel the saving.

An experiment compares two periods. It describes a difference; without a control it does not show the cause. **Not covered:** other tasks inside the same projects.

### One look, on a fixed date

The 90% interval is made for one look. Every further look is another chance to be wrong, so each experiment has one
[decision date](experiments.md#the-decision-date), recorded when it starts. Before it there is no verdict, and from it on the
period up to it is judged, whenever you look.

**The stated rate.** Where nothing changed, plain `improved`, the only verdict that counts as verified, comes in at most 5% of experiments, however often you look: 0.1% (0.0% to 0.4%) measured. The limited
`improved per recorded call (quality not checked)`, without outcomes and without a control, rests on cost alone and comes in about 6%, a little above the 5% that a 90% interval promises, because the bootstrap is slightly narrow when sessions are uneven.
`python benchmarks/experiment_looks.py` measures both with the shipped tests on 2,400 synthetic ledgers in which nothing changed (6 sessions a day, decision on day 14; [report](../benchmarks/reports/experiment-looks.json)).
Share with a false answer, and its 95% range:

| | One look, on day 14 | A look on each of days 3 to 14, without a date | Daily looks with a date |
|---|---|---|---|
| Cost alone (`claims.cheaper`, 10% threshold) | 6.3% (5.4% to 7.3%) | 20.6% (19.1% to 22.3%) | the same as one look |
| Whole verdict, `improved` in any form | 0.4% (0.2% to 0.7%) | 2.5% (2.0% to 3.2%) | 0.4% (0.2% to 0.7%) |
| Whole verdict, plain `improved` | 0.1% (0.0% to 0.4%) | 1.1% (0.7% to 1.6%) | 0.1% (0.0% to 0.4%) |

The whole verdict is rarer than the cost claim, because the control, the rebuilds, the pass rate and the cost per accepted task have to agree. It also finds less: with 84 sessions a side, a true saving of 25% read `improved` in 8.0% (5.4% to 11.6%) of 300 experiments. `no detectable change` is no evidence that there was none.

**Why a date, and not a test that stays valid at every look.** Such a test needs wider intervals at every look, also for those who look once, and has to hold for four
checks together (cost, pass rate, cost per accepted task, control). Hermes calls are kept for seven days, which leaves three to judge: too little to pay for it. A date is also easy to check: it is in the record.
**The date itself** may be set until a tenth of the period has passed. Keeping or shortening the period by what the first day showed gave 6.0% (5.1% to 7.0%) for the cost claim.

**Not covered.** The simulated sessions do not resemble each other within a day, and the work does not drift over the weeks. Real sessions may do both. That makes every interval too narrow, for one look as well.
Two experiments on one change, or a second report with another control, are two looks.

**What has no date.** These have no natural end, so each look is one look, and the rate above does not hold for repeated ones:

- `history` compares two periods that move every day. A look on each of 14 days found a saving of 10% in the cost of unchanged work in 40.8% (38.9% to 42.8%), and one look in 6.5% (5.6% to 7.6%). Its answer describes those periods. It verifies nothing, no finding uses it, and it says so beside a `yes` or `no`.
- `experiment.monitor` (next section) is an alarm. When the saving had shrunk to exactly 10%, the edge of the claim, daily looks over four weeks said `no_longer_holds` in 20.7% (19.1% to 22.3%), and one look in 5.2% (4.3% to 6.1%); with a true saving of 20% that lasted, 3.6% (2.9% to 4.4%). So test again before you act on one. `holds` never verifies anything.
- The dashboard's **Before and after** gives differences and no verdict.

### Does an improvement still hold?

`experiment.monitor` asks it for a finding's verified before/after experiment, about the calls made since the period it was judged on. There is no new test: cost goes through `claims.cheaper`, the pass rate through the quality guard.

- **`no_longer_holds`** needs one of two things shown. Either cost per answered call is surely above 90% of the period before the change, per answered main call and for everything consumed, with every missing number set against that answer; the claim was "at least 10% less", so this refutes it. Or the pass rate surely fell since the measured period (90% interval below 0).
- **`holds`** needs what `improved` needs against the period before the change, and the pass rate held.
- **`cannot_tell`** is everything else: too little data, unknown usage that could change the answer, a shifted model or project mix, projects that are not recorded or were [stored by an older version or under another key](projects.md), a control that may have risen by 10% as well, another linked change that began while the experiment ran.

A dearer period than the measured one is not enough: part of the gain may be left. The numbers of the period before the change are kept with the result, per session and without ids, and later calls are priced with the multipliers kept there, so a changed multiplier alone never changes the answer. If the result was kept without them or under other rules ([stored results](#stored-results)), cost says nothing and only the pass rate can end the improvement. **Not covered:** a change of work inside the same projects; a lever or model version that changed without a record (a changed Hermes lever is named beside the answer); and [repeated looks](#one-look-on-a-fixed-date), which are not corrected for.

## Stored results

A result that outlives its calls is a number that was priced once: an `eval` run, or the period before the change that is kept with an improvement. A multiplier in `limits.json` that changed since would look like a changed cost. So each of them stores a **pricing record** (`pricing`; `tokenscope/pricing.py`):

| Field | Holds |
|---|---|
| `weights`, `multipliers` | the token weights, and the model multipliers of `limits.json` with their model names |
| `thresholds` | every threshold and assumed limit that decides a stored number or a verdict about it |
| `rules` | the version of the measurement rules ([when it is raised](../CONTRIBUTING.md#measurement-rules-version)) |
| `readers` | per agent whose calls were counted, the version of the reader that took the counts out of its files |
| `tokenscope` | the version that made the result. It is there to read; a different one alone withholds nothing |

It holds no path, session id or time. An attempt of `eval` also stores its units per model before the multiplier (`by_model`). Two results are then compared like this:

- **Priced alike:** compared as stored. A multiplier of a model that neither used does not count as a difference.
- **Other multipliers:** every result is priced again with one set, that of the newest one that says what every model costs, and the report says so (`priced again`). `experiment.monitor` prices later calls with the multipliers that were kept.
- **Other rules, weights, thresholds or reader:** no verdict on cost (`priced differently`), and the report names what differs. Pass rate and time are compared all the same.
- **No record**, because the result is from before there was one: an attempt whose stored token counts are complete and of one model shows its own multiplier, so it is priced again like the others. Where the tokens do not show it, the figures are given, and **no verdict on cost** (`pricing not recorded`): whether the prices were equal is not known, and an unknown is never counted in favour of a claim. Make the runs again to get one.

`history` stores token counts and prices both periods when it is read, so it needs no record. **Not covered:** a context size in `limits.json` that changed between two results. It moves only the most that a failed call of unknown size is assumed to have used.

## Cost per accepted task

Total use of every joined task, passed or not, divided by the number that passed. With no passed task it is undefined, not 0. If any joined call has unknown usage it is a lower bound, and no interval for the difference between two groups is given.

## Invariants

| Invariant | Enforced by | Checked by | Strength |
|---|---|---|---|
| Unknown is not zero | `measure.bounds`, `measure.usage_known` | every row with counters missing or 0 to 4 (1,296) against brute force | exhaustive within those bounds |
| Hiding a counter never narrows an interval | `measure.bounds` | every mask of every consistent row with counters 0 to 4 | exhaustive within those bounds |
| Change and limit rules agree with every possible value | `measure.change`, `measure.compliance` | all interval pairs from a small set of ends | exhaustive within those bounds |
| Sessions, or projects, plus unattributed calls equal the total | `breakdown.sessions_report`, `attrib.projects_report` | random ledgers with hand-kept truth, through the CLI | tested |
| Ingesting an event again changes nothing | unique `event_id` in the ledger | repeated and reordered ingestion | tested |
| Profiles do not mix | `measure.session_key`, `measure.separate_sessions` | colliding ids, through the CLI | tested |
| Failed attempts reach totals | `sources.load_attempts` | failed hook events, through the CLI | tested |
| A claim holds for every value the missing numbers could have | `claims.worst_case` | 400 random populations against a separate reference, 8 fills each | derived above, tested |
| Widening an interval never creates a claim | `claims.cheaper` | 400 random populations | derived above, tested |
| Losing links, session ids, early calls or usage never creates or turns a claim | `experiment._Side`, `anomalies._quality`, `routing.simulate` | random losses through the ledger and the CLI (`tests/test_evidence_placement.py`) | tested, see limits |
| A known gap in what was recorded never creates a claim, and withholds one it could reverse | `capture.load`, `claims.worst_case` | 40 random populations, and every report that compares, through real ingests (`tests/test_capture.py`) | tested |
| Erasing the session ids of auxiliary calls never creates a claim | `experiment._attach` | every way of sharing out up to 5 calls in 400 small groups, 150 random worlds and 30 random ledgers (`tests/test_evidence_placement.py`) | derived for the variance, tested for the interval |
| No report bypasses this contract unlisted | `diagnose.weighted` refuses unknown rows | an inventory of row-price callers and raw sums, read from the source | tested, within one function |
| Hiding a counter never strengthens a ranking, share, saving, limit or recommendation | the reports | synthetic ledgers with 5 kinds of counter hidden (`tests/test_report_contract.py`) | tested |
| A lapse is reported only when shown; hidden usage withdraws it | `experiment.monitor` | simulated runs through the CLI (`tests/test_findings.py`) | tested, see limits |
| Missing evidence does not create an improvement | `experiment._worst` | seeded comparisons with after-side usage hidden | tested, see limits |

The interval formula follows from linearity, as described above; there is no machine-checked proof.

## Assumptions and limits

- **Size of a failed call.** Claims assume a fixed limit (see Claims). The ledger cannot prove it. Without some limit, one failed call would make every comparison undecidable. Totals and `check` do **not** use it.
- **Bootstrap.** Missing usage does not weaken the interval: the ends are conservative (see Claims). The percentile bootstrap itself is approximate, and with few or very uneven sessions its 90% interval covers less than 90%.
- **Thresholds.** The 10% minimum change, 30,000-token rebuild and 0.5 read share are working conventions, not established constants.
- **Model of a shared id.** If a row has no model, its id is shared and only one profile's `state.db` knows the session, that model is used for both.
- **Rebuilds are inferred.** A large cache write, or a small read after compression, looks like a rebuild. The provider does not confirm it.
- **Sessions of unrecorded start** (SDK, transcripts) that paused for more than an hour across the start of the record are not recognised as partly recorded.
- **A folder `profiles/default`** and the Hermes home are both called `default`, and are read as one profile.
- **Escapes and line breaks.** Printed text cannot send terminal escapes, but a line break in a recorded name is printed as one, so a name can look like a line of the report. `export --format csv` writes names as recorded.
- **Tasks that may not belong** (`claims.worst_case`, `maybe`) are left out where that weakens the claim most in each resample. With very few units a claim can still fail for one particular choice of them: 1 of 315 random small groups did.
- **A profile's first session** starts just before its first ledger row, so it reads as partly recorded. There is no tolerance: one could hide a lost early call. A task on it has no upper end and counts against every model and profile group.
- **A delegated child that lost its `state.db` entry** cannot be told from unrelated use: its calls drop out of the parent's cost, and a claim can then be wrong.
- **Lost session ids are found by time only.** When a session's start is not recorded and it lost the ids of calls more than an hour before the first call that kept one, those calls are not seen as possibly its own.
- **A deleted call of a session without a recorded start** is noted since the release after 0.10.0. Of the calls deleted before that, `outcomes` knows at most when the last was made. A session that was then silent for 30 days or more looks as if it began after them. A task that only the `task_id` of its events names is noted the same way. If calls were bound to a task only after others of it were deleted, those of another session are not known. A ledger notes at most 50,000 sessions and tasks; above that, those whose deleted calls are oldest are treated like calls deleted without a note.
- **Coverage has a start, not gaps.** A profile that stopped recording and one that stopped working look the same; it is named, not decided.
- **`check` on a new ledger** is `unknown` (`insufficient_coverage`) for a week it has only partly recorded, unless recorded use already breaches. A ledger that has deleted calls, all of them older than the week, covers it. A profile's record starts at its first call, so a profile that was simply idle before then reads the same.
- **Calls TokenScope never saw** (a hook that did not run, a ledger that was full, rows past retention) are in no report. Where the source keeps a total of its own, what is missing is [known](#calls-that-were-never-recorded). A report says when its window starts more than a day before the first call that a ledger can still hold. `tokenscope doctor` shows dropped events.
- **Older ledger rows** keep what was recorded at the time. Nothing is rewritten.
- **One request, two sources.** Claude Code transcripts and its OTLP export are matched on the request id. Transcript rows stored before that check existed cannot be matched.
- **Codex files that mix both formats.** A `token_count` line is taken to describe the `token_usage_record` just before it. A build that wrote them in the other order would be counted wrongly. A repeated count between a record and the next one does not release the record, so in a file that mixes both formats a later call could be missed. If a copy of a session that has lost a `token_usage_record` is read before any copy that has it, the call is counted twice.
- **Forked Codex sessions** copy the parent's `token_count` lines. They are recognised only while the parent's file can be read ([codex.md](codex.md#field-mapping)); otherwise they are counted again. Rows stored by an earlier version stay.
- **Codex builds that do not report cache writes** give an interval, not a number.
- **Codex and Claude Code transcripts** record responses, not failed requests, so failures from those sources are not visible.

## Data health

`tokenscope health` (`--json`: [schema](../schemas/health.json); SDK: `tokenscope.sdk.home_health(home)`) shows every ledger of a home. It gives facts and reasons, no score.

| It says | It means | It does not mean |
|---|---|---|
| calls in the last 24h, last recorded call | calls that *started* then are in the ledger | that the agent is running now (`agent_liveness` is always `unknown`) |
| last successful ingestion | when the Hermes observer, an `ingest` run or the SDK last had a write accepted, new or already recorded | that everything was read. A Hermes or SDK run that found nothing to write is not recorded. Unknown for older ledgers and `demo` data |
| last brought up to date (`brought_up_to_date_at`) | when an ingest last read every new file in the agent's folder, or found none. Reports and the dashboard say the same time | that every call was recorded: that is a [question of its own](#calls-that-were-never-recorded). Or that the newest response is in: one that may still be streaming is left for later. A file that could not be read keeps the earlier time |
| missing counters, contradictory cache rows | retained rows | anything about calls that never reached the ledger |
| calls without a usable start time | retained rows whose start time is missing, not a number, negative, out of range or later than now (the clock was wrong when the call was recorded) | that they fall outside your window: they may belong to any period. So `check` says `ok` for a limit on weighted units only if it holds with all of them in the window |
| dropped, duplicates refused, pruned | counts the observer saved; `null` means no count was recorded | zero |
| how long calls are kept, size limit | what a process with your environment applies: its variable, else the value stored in the ledger, else the default | that a process with another value of the variable does the same |
| possible double counting | rows that match at least one other row in the [overlap check](source-overlap.md), each counted once. With one agent selected, only its rows, wherever the other row is | proof either way |
| every call recorded | the [capture state](#calls-that-were-never-recorded) of the ledger, and what is missing | with `not checked`: that calls are missing, or that none are |
| capabilities | what `optimise` can read in the window | what a source can never provide |

**The data line.** Every surface that shows a usage figure or a finding says whether the data behind it can be trusted. All of them ask one function, `health.trust`, and none works it out itself. `data_trust` in JSON holds `state` (`no_known_gaps`, `partial`, `unreadable` or `no_data`) with `reasons`. `capture` gives the [capture state](#calls-that-were-never-recorded) of each ledger. `calls` counts the dated calls of the window. `undated_calls` counts, whatever the window, the calls without a usable start time: they are in no period and no report total, and `unknown_usage_calls` covers them too. Text output adds one `DATA ...` line only when there is a reason: an unreadable or newer ledger, a call without a usable start time, a call with missing or contradictory usage that is undated or in the window, events the observer dropped when the last drop falls in the window or has no recorded time (older ledgers), a known gap in what was recorded, or a window that is longer than what is stored. `not_checked` alone is no reason and leaves the state as it is. For a window that is too long, `stored_from` gives each such ledger and the time from which its calls are stored. That is its first call, or the retention time where older calls were deleted, so a quiet start of the window is not reported there. A ledger that began inside the window reads the same: earlier use is unknown. `anomalies` judges the days it shows, not the baseline before them. `history` keeps days whose rows are gone, so it does not report this. The line does not look for double counting; `health` does. `no_known_gaps` means nothing missing is known, not that nothing is missing.

| Surface | Where the line is |
|---|---|
| `today`, `week`, `models`, `sessions`, `trend`, `projects`, `waste`, `windows`, `tools`, `whatif`, `compress-audit`, `latency`, `anomalies`, `context`, `profile`, `composition`, `optimise` (also `--explain`, `--status`), `check`, `outcomes`, `history`, `budgets suggest`, `counterfactual`, `route simulate`, `route recommend`, `cache-sim`, `cachebust` (the report), `task show`, `experiment report`, `init` | text line and `data_trust` in `--json`. `context` looks at the last 24 hours |
| `stats`, `diagnose` | `data_trust` (JSON only) |
| `export`, `task inspect`, `task export` | the text line on stderr, so the data keeps its format |
| `report` (HTML) | a "Data" section above the figures, always, with the state and reasons |
| `share` | `data_trust` as counts only: no reason text and no ledger names. `capture` counts the ledgers per state |
| Standalone dashboard, Hermes web tab, desktop tab | above the charts (standalone: right under the total) for the selected scope and period, with what to do and everything `health` shows. The Hermes tabs open only the profiles they are authorised for |
| MCP tools | at the start of the text and as `data_trust`; Hermes profile names are sent as `hermes`, in `capture` as well |
| Weekly digest (`scripts/tokenscope_digest.py`) | the text line under the title |
| SDK | `home_health` and `measurement_health` are the data view; the other calls only write |

When the only thing to say is that the window reaches back before the first stored call, as on a new history, the line says so plainly: `Data is stored from ...`, not `DATA PARTIAL`. The state in JSON stays `partial`, and a figure that needs the whole window is still withheld. Calls deleted from inside the window, a full ledger, missing counts, a known gap or an unreadable ledger keep the strong word.

The ledger notes how late the last call it deleted began (`deleted_until` in `ledger_meta`). A release without that note only counts what it deletes. What it took is then judged by the call that expires next. If a second process with a shorter retention deleted calls and every call left has the longer one, nothing in the ledger shows it.

`--db` commands check the one ledger they read. A file that is not at `<dir>/tokenscope/ledger.sqlite3` cannot be checked: `data_trust` is `null` and the line says `DATA UNKNOWN`.

Without the line, and why:

| Surface | Reason |
|---|---|
| `statusline` | one short line; it marks unknown (`24h ? tok`, `+?`) and stale (`~`) itself |
| context alert, `alert`, `handoff` | a short note about one chat, settings, or a file of git facts |
| agent plugin hooks | start an ingest and print nothing |
| `health`, `doctor`, `status`, `pilot-check`, `context inspect` | are themselves checks of the data |
| `eval compare`, `compress-experiment report` | read stored run manifests, which record their own missing evidence for each attempt; today's ledgers are not what was measured |
| `experiment stop` | adds the line only beside a verdict recorded against a finding |
| commands that write or list records (`ingest`, `record`, `outcome`, `task define`, `eval run`, `demo` and the like) | no usage figure of the home |

`tests/test_data_line_inventory.py` lists every command and surface. A new one fails it until it carries the line or states a reason.

**Efficiency conclusion.** `health` never says yes: a claim is decided per comparison ([Claims](#claims)). It says `blocked` and why when a ledger cannot be read, no call is recorded, or the outcome store is damaged; otherwise `not_established`, with the limits that apply. A block for an unreadable ledger is about `outcomes`, `experiment report`, `counterfactual` and `route`, which read every ledger.

`tokenscope --db PATH doctor` gives the same retained-row evidence for one ledger as `measurement_health`, also `tokenscope.sdk.measurement_health(path)`. A missing, unreadable or newer ledger has unknown coverage, not zero rows.
