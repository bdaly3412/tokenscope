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
| Not covered | before the ledger's first row | `null`, not 0. A period that starts earlier is partly recorded: no change figure, `covered: false`, and `check` says how many hours it measured |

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

## Identity

A session is `(profile, session id)`. Ids are not assumed unique across profiles. Delegation and task outcomes are recorded with the bare id, so when several profiles share one, TokenScope does not guess: those sessions stay out of delegation trees and those tasks are unjoined. Project and model come from the session's own `state.db` when an id is shared.

A ledger that exists but cannot be read is named in `unreadable_ledgers`. Totals are then lower bounds, `check` cannot answer `ok`, and `outcomes`, `experiment report`, `counterfactual` and `route` refuse to conclude.

## Experiments

`improved` needs all of these:

1. A drop of at least 10% per main call, with a 90% bootstrap interval that excludes 0.
2. The same drop in **everything consumed per answered main call** (failed and auxiliary calls included), with every missing number set against the claim: the least possible before the change, the most possible after it.
3. Pass rate held, and less spent **per accepted task**, unsuccessful tasks included. Without task outcomes the result reads `improved per call (quality not checked)`: cheaper calls are not a cheaper task, because the change may need more of them.
4. The rebuild and control checks described in [experiments.md](experiments.md).

`worse` must pass the same worst-case test the other way round. If a claim holds only when missing numbers are ignored, the result is `inconclusive`, and `break_even_per_failed_call` says how much each failed call would have to have used to cancel the saving.

An experiment compares two periods. It describes a difference; without a control it does not show the cause.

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
| Missing evidence does not create an improvement | `experiment._worst` | seeded comparisons with after-side usage hidden | tested, see limits |

The interval formula follows from linearity, as described above; there is no machine-checked proof.

## Assumptions and limits

- **Size of a failed call.** An experiment assumes that a failed call of unknown size used no more than the largest call seen in either period. This cannot be proven from the ledger. Without some ceiling, one failed call would make every comparison undecidable. Totals and `check` do **not** use this assumption.
- **Bootstrap.** The worst case is taken at the ends of the intervals. Values in between give a smaller average difference but could give a wider bootstrap interval, so the 90% level is approximate when usage is missing.
- **Thresholds.** The 10% minimum change, 30,000-token rebuild and 0.5 read share are working conventions, not established constants.
- **Model of a shared id.** If a row has no model, its id is shared and only one profile's `state.db` knows the session, that model is used for both.
- **Rebuilds are inferred.** A large cache write, or a small read after compression, looks like a rebuild. The provider does not confirm it.
- **Coverage is ledger-wide.** It starts at the first row of any selected profile, so a profile added later looks like growth.
- **`check` on a new ledger** can be `ok` for a week it has only partly recorded. The reason text says so; the status does not change.
- **Calls TokenScope never saw** (a hook that did not run, a ledger that was full, rows past retention) are in no report. `tokenscope doctor` shows dropped events.
- **Older ledger rows** keep what was recorded at the time. Nothing is rewritten.
- **One request, two sources.** Claude Code transcripts and its OTLP export are matched on the request id. Transcript rows stored before that check existed cannot be matched.
- **Codex files that mix both formats.** A `token_count` line is taken to describe the `token_usage_record` just before it. A build that wrote them in the other order would be counted wrongly. A repeated count between a record and the next one does not release the record, so in a file that mixes both formats a later call could be missed. If one copy of a session has lost a `token_usage_record` that another copy still has, its `token_count` gets a different id and the call is counted twice.
- **Forked Codex sessions from old builds** may replay the parent's `token_count` lines, which would count them again. Builds that write `token_usage_record` are not affected.
- **Codex builds that do not report cache writes** give an interval, not a number.
- **Codex and Claude Code transcripts** record responses, not failed requests, so failures from those sources are not visible.
