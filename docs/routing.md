# `tokenscope route simulate`: replay recorded traffic through a routing policy

```
tokenscope route simulate POLICY.json [--days 14] [--multipliers JSON] [--token-ratio LOW,HIGH] [--no-switch-penalty]
                                      [--results FILE ...] [--since DAYS] [--quality-target 0.8] [--json]
                                      [--profile P ...] [--home DIR]
```

An offline simulation. Nothing is routed, no model is called, no setting changes, and the policy file is only read
(1 MiB cap, strict schema). There is no live routing in TokenScope; if one is ever added it will be a separate opt-in component.
Exit 3 on a bad policy (invalid JSON, duplicate keys, `NaN`), a routed model with no multiplier, or unreadable ledger or outcome data.

## Policy

```json
{
  "name": "aux-to-haiku",
  "rules": [
    {"id": "titles", "when": {"kind": "auxiliary", "aux_task": ["title", "compression"]}, "route_to": "haiku"},
    {"id": "short-main", "when": {"kind": "main", "input_tokens_lt": 4000, "call_index_lt": 3}, "route_to": "sonnet"}
  ],
  "default": null
}
```

Rules are tried in order; the first whose `when` matches wins, else `default`, else the call stays as recorded.
`route_to` is a model name; it must have a multiplier (`limits.json` or `--multipliers`), otherwise the simulation refuses
to run rather than price it at 1.0. A `[1m]` suffix (the 1M-context variant) is accepted in `route_to` and `default` and names the
same model: a call already on either name does not move.

Conditions (all must hold): `kind` (`main`/`auxiliary`), `aux_task`, `profile`, `model` (substring of the recorded model),
`input_tokens_lt` / `input_tokens_gte` (prompt size), `call_index_lt` / `call_index_gte` (main calls only: position in the
recorded session, counted from its first call even when `--days` excludes it). A call without a session id, or one that may
follow such a call or a call the ledger lost, has no certain position. Where that decides its route or its cache, it is counted in
`calls_of_unknown_position`, left out of the prices and set against the saving. `calls_not_in_ledger` counts main calls that
Hermes counted in a session but the ledger lacks; if the policy could move a main call, no saving is established.
`capture_gap_sessions` counts the sessions of the window whose source counted more use than their recorded calls hold
([known gap](measurement.md#calls-that-were-never-recorded)). Which model, position and cache state those calls had is not known. So
where the policy could move one, they are taken as free before and at their most after: nothing read from cache, on the dearest model
the policy names, at the high end of the band. If a missing call could also stay on its model, the switch penalty can reach it there,
so then the dearest configured multiplier counts. `capture_gap_simulated_at_most` is that amount (`null`: not known). The recorded calls of such a session have no certain
position either. `change_pct` is then `null`, `actual_units` is a lower bound, and `saving_established` stays true only if the saving is larger than all of this.
The calls left of a session that lost calls to deletion (they expired or the ledger was full) have no certain position either: the first one left is not
taken for the first of the session.
`profiles_not_recorded` names profiles in which Hermes counted calls and whose ledger has none: the result says nothing about them.

**Hindsight is refused.** A router knows these only before it sends: kind, task, profile, model, prompt size, position.
Output size, duration, errors, finish reason, outcome, cost and the like are known only afterwards, so a policy naming them
is rejected with a message. Otherwise the simulation could look better than any real router could be.

## Cost model

Each moved call is priced at the target's multiplier on its **recorded** tokens, inside the `--token-ratio` band
(default `0.75,1.25`, an assumption). A call on a model the session was not on just before cannot read that model's
prompt cache, so its cache reads are charged as cache writes: the **switch penalty**, on by default. It applies when a call
moves to another model, when a session's first call is moved, when a call that stays on its recorded model follows a moved
call (counted separately as `unmoved_calls_on_a_cold_cache`), and to every moved auxiliary call. It ignores a cache that is
still warm from earlier traffic on the new model (pessimistic). A model change that is already in the recording, with no moved call on either side, is not charged. A prompt size the ledger did not record matches no size rule. `--no-switch-penalty` turns it off. Calls with unknown
usage are left out of the prices and counted, never priced at 0 (failed ones apart, as `failed_calls_left_out`); they are still routed, because whether usage was recorded
is not known before a call. `unknown_moved` says how many of them the policy affects and the most they could cost on the new
model (a failed call: at most a full context and answer, see [measurement.md](measurement.md); an answer: no limit). With any, `change_pct` is `null`, and
`saving_established` is true only if the high end of the band is a saving even then. A recorded model with no multiplier counts 1.0 in the actual cost, as elsewhere in tokenscope;
all such priced calls are `actual_assumed_multiplier_calls`, and the moved ones (where the saving is uncertain) `moved_calls_with_assumed_baseline`, which also prints as a WARNING.

## Quality is not simulated

The report ends with what recorded outcomes say about each routed-to model (tasks it dominated, pass rate with a Wilson 95%
interval). Tasks that reported no usage count too, and tasks whose model is not established widen every interval, those that lost calls to deletion included (`tasks_with_deleted_calls`). Those are **different tasks** from the calls you moved. The `quality gate` line reads `VERIFIED` only when
`--quality-target` is set and every routed-to model's evidence lower bound reaches it; otherwise `NOT VERIFIED` and the
savings are not a result. Cheap-looking numbers with a missing quality measure are the failure this tool is built against.
To test a policy for real, run a paired experiment (`docs/counterfactual-design.md`) or the eval harness (`docs/eval.md`).

`--json`: `schema: tokenscope.route.v1` with totals (`actual_units`, `simulated_units` as low/point/high, `change_pct`),
per-rule moves, routed model counts, `quality` and `switch_penalty_units`.

## route recommend

```
tokenscope route recommend --quality-target P [--to MODEL ...] [--days 14] [--holdout-days N] [--max-candidates 200]
                           [--top 10] [--write FILE] [--force] [--json] [--multipliers JSON] [--token-ratio LOW,HIGH]
                           [--no-switch-penalty] [--results FILE ...] [--since DAYS] [--profile P ...] [--home DIR]
```

Searches for a policy that lowers simulated cost while the recorded quality of every target model clears `--quality-target`
(required: there is no recommendation without a quality bar). It is a search over `route simulate`: every evaluation calls
the simulator, so pricing, the switch penalty and the quality gate are exactly the ones above. Nothing is routed or applied;
the only file written is the one you name with `--write`.

- **Targets**: `--to`, else every model with a configured multiplier lower than the highest recorded-model multiplier in the
  window. Targets are multiplier keys (model substrings), matched against model names exactly as in `simulate`. A target with
  no multiplier is refused, and so is any non-finite or negative merged multiplier (exit 3).
- **Candidates** (pre-call features only, the same `when` keys as `simulate`, never a hindsight key): each auxiliary task, all
  auxiliary calls, main calls with `input_tokens_lt` at the 25th/50th/75th percentile of recorded main prompt sizes, main calls
  with `call_index_lt` 1, 2, 3 or 5, and each profile; each to each target. Deduplicated, deterministic order; the cap (`--max-candidates`, default 200, at most 1000, else exit 3) cuts by feature and interleaves
  the targets, so no target is starved by name order, and a truncation is reported in `reasons`. Only the window's calls plus
  earlier calls of their sessions are simulated (what `call_index` and the switch penalty need).
- **Admissibility**: a target is admissible only if `simulate`'s quality gate would read VERIFIED for it, i.e. its recorded
  outcomes' Wilson lower bound is >= P. Inadmissible targets are listed with their task count and lower bound.
- **Search**: every single-rule policy is simulated; then greedy composition starts from the best rule and repeatedly appends
  the rule (first match wins, so order = order added) that lowers point units most, stopping when nothing gains >= 1% of actual
  units or after 10 rules (each round tries at most the 50 best single rules). Deterministic. With no priced actual units
  there is no candidate.
- **Robustness**: `recommended` only if the HIGH end of the token-ratio band, with the switch penalty on, is below actual
  units, also with the unreported calls the policy moves set against it (`saving_established`). Otherwise the output says `no robust saving` and shows the best candidate as `NOT RECOMMENDED`. With `--holdout-days`
  the holdout figure must also pass this test. `--no-switch-penalty` changes the reported figures and the search, never this
  decision.
- **Holdout**: thresholds are chosen on the same data they are scored on, so without `--holdout-days` the result is labelled
  IN-SAMPLE. With `--holdout-days N` the policy is chosen on the window before the last N days and its simulation on the last N days
  (OUT-OF-SAMPLE) is reported next to the in-sample figure; exit 3 if either side has no calls. N must be smaller than `--days`.
  Outcomes are split by the ledger calls they join to (their session, delegated sessions or time window): admissibility and
  the in-sample gate use only tasks whose calls are ALL before the cut; `out_of_sample.quality` (a separate gate, with
  `required: false`) uses only tasks whose calls are ALL at or after it. A task spanning the cut is in
  neither, so later passing tasks cannot make a target admissible. A task that joins to no call is placed by the time its result was recorded (in both without one); it can only
  widen the intervals. The holdout gate is reported, not required to verify (it
  is usually too thin), but if its Wilson upper bound for a target is below P the result is not recommended, with the reason
  `holdout outcomes contradict the quality target`. It also refuses (`may contradict`) when holdout tasks whose model
  is not established (rejected on the target, or accepted on another model) could put the target's upper bound below it, and from a [damaged outcome store](measurement.md#claims).
- **Calls known to be missing.** The policy is chosen as if nothing were missing, and then judged with the gaps of its window, in the
  training window and in the holdout. A gap that could reverse the saving, or the quality evidence of a target, leaves the best candidate
  `NOT RECOMMENDED`, with the reason, and nothing is written. A task with a gap that could change which model it ran on counts
  against every target. An accepted one whose missing calls may lie on the other side of the cut is no evidence for a model. If only one target fails for this reason, leave it out with `--to` to
  search the others. A larger gap can therefore never turn "not recommended" into "recommended".
- **Deleted calls** are treated the same way: a task that lost some counts against every target, and an accepted one whose deleted calls may lie
  on the other side of the cut is no evidence for a model. A `reasons` line gives their number. To keep calls, begin a
  [study](everyday-use.md#study-mode).
- **No recommendation** (exit 0): no admissible target or no rule that helps; the reasons are printed (for example
  `haiku: 3 recorded tasks, lower bound 0.44 < 0.80`).
- **`--write FILE`** writes the recommended policy only when there is one, as JSON `route simulate` accepts. It refuses an
  existing file (or dangling symlink) unless `--force`. The file is written to a temp file in the same directory, then
  `os.replace`d under `--force`, or exclusively hard-linked into place otherwise, so nothing is ever clobbered without
  `--force`; a failed write leaves no temp file.

`--json`: `schema: tokenscope.route.recommend.v1` with `label`, `sample`, `policy` (exactly the object `route simulate` reads),
`recommended`, `in_sample` / `out_of_sample` (full simulate output), `candidates`, `admissible_targets`,
`inadmissible_targets`, `reasons` and `caveats`.

Caveats: those of `simulate`, plus the in-sample/holdout label. The quality evidence comes from different tasks than the
calls moved. Test the policy with a paired experiment or `tokenscope eval` before relying on it.
