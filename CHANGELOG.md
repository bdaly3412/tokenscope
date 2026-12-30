# Changelog

All notable changes to TokenScope. Dates are UTC. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- `check --strict` no longer passes without enough history or without a way to measure (#129). Expect exit 4 where it was 0:
  - a rule whose window is only partly recorded is `unknown`, not `ok`: ten minutes of history passed a weekly budget. A breach on recorded use still stands;
  - `max_waste_tokens_per_day` is `unknown` when a profile with calls that day has no readable `state.db`: it answered 0 and passed;
  - each rule in `--json` has a `state`: `compliant`, `breach`, `insufficient_coverage` or `measurement_unavailable`. Without `--strict`, unknown still exits 0.
- `optimise` showed 0% of input as cache reads for calls that reported cache reads but no cache writes (Codex). The share now covers consistent calls that reported the read count, and `cache_read_reported_input_tokens` gives its denominator. Contributed by KingDing (#124).
- Claims withstand more missing or damaged evidence (#122); [docs/measurement.md](docs/measurement.md#claims) has the rules. Expect fewer verdicts:
  - a torn line or a result without `recorded_at` in the outcome store withholds every claim read from it, with the reason (`damaged` in `outcomes`, `counterfactual` and `route simulate` JSON); `outcome record --replace` no longer drops torn lines;
  - a call without a session id (auxiliary aside) made at any time after the compared tasks began, not only within an hour of them, leaves their costs without an upper end, so one SDK call without a session id can withhold R10, R16, the counterfactual and an `outcomes --baseline` direction;
  - `route recommend` no longer recommends when holdout tasks that may contradict the target lose their calls' session ids, or when tasks that ran past the holdout cut lose their late ones;
  - calls tied to a task by time only no longer raise any `at least` figure (`lower_bound` is false for a figure that holds them).
- `anomalies --outcomes` gives `record incomplete` instead of a quality verdict when a ledger cannot be read.
- Losing early calls, session ids or a task's link no longer moves a task, call or session to another side, day or group and so creates or reverses a claim (#122); [the rule](docs/measurement.md#claims). Expect fewer verdicts:
  - `experiment report` could turn `rejected (quality regressed)` into `improved`, or the reverse, when tasks that ran across the change lost their early calls; they are now counted in `quality.unplaced`;
  - `route recommend` could recommend a model when its rejected tasks lost their link and were recorded after the holdout cut;
  - `anomalies --outcomes` could report a lower pass rate when accepted tasks lost their link; session and project-day flags could appear when other calls lost their session id (`unplaced_tasks`, `calls_without_a_session`);
  - `route simulate` took a call without a session id for the first of its session, which could establish a saving (`calls_of_unknown_position`);
  - `optimise` compared tasks although a ledger could not be read, if `--profile` left that ledger out.
- Second audit of the same rule (#122):
  - a session with fewer calls in the ledger than Hermes counted in `state.db` is treated as incomplete, so deleting its first call can no longer place a task, or establish a saving in `route simulate`;
  - `experiment report` and `anomalies --outcomes --profile` no longer ignore a task whose own calls are gone and whose child ran in another profile;
  - `anomalies` and `profile` flag nothing when a ledger cannot be read (`days_flagged` and `sessions_flagged` are `null`): flags appeared because its calls were missing from the baseline;
  - `route simulate` and `route recommend` establish no saving while main calls that Hermes counted are missing from the ledger and the policy could have moved them (`calls_not_in_ledger`);
  - `route simulate` counts positions per profile, so two profiles that share a session id no longer share a position.
- Third audit of the same rule (#122):
  - `experiment report` sets calls that Hermes counted and the ledger lacks against a verdict (`calls_not_in_ledger`): deleting the dear calls after a change could turn `worse` into `improved per call`;
  - a child session listed only by its parent's profile may have run in any profile, so losing its calls no longer hides a rejected task, unless another profile used the same id;
  - outcomes that share a session no longer withhold the whole quality guard: its answer must hold with and without them. Losing the link of one could create a verdict;
  - deleting calls read from transcripts no longer gives a fall in cost per accepted task, so no plain `improved` (the per-call verdict can still change);
  - `route simulate` also sees lost calls of a session without a recorded start, and of one whose id another profile uses;
  - `experiment report` and the digest read the whole ledger, and the digest counts failed calls as the command does.
- Fourth audit of the same rule (#122): when and where a missing call may have run is read from `state.db` only, by one rule that the comparison, the choice of control and the routing reports share:
  - `experiment report` could turn `worse` into `improved per call` when the lost calls were a session's only recent ones, when another profile had used the same session ids, or when an affected profile lost every row;
  - it could also choose another control, and report `improved`, when the usual one lost calls;
  - calls missing from the ledger give `inconclusive (some usage unknown)`, no longer `no detectable change`, and the next step names the profile;
  - one outcome that lost its link no longer hides that a whole delegation tree shares its calls, and deleting transcript calls together with those links gives no fall in cost per accepted task;
  - `route simulate` and `route recommend` no longer take another profile's calls under the same id for lost ones;
  - a child session that was opened and never used no longer withholds `improved`;
  - the digest gives no experiment verdict when a ledger cannot be read, as the command already did.
- Fifth round of the same rule (#122):
  - `experiment report` gives no `improved` while calls that Hermes counted are missing on either side of the change, and `worse` only if it holds wherever they belong: losing calls from before the change could hide a model shift, a rise in rebuilds or a difference in recording;
  - an outcome that lost its session id but kept its times, or whose delegation tree uses ids that another profile lists too, no longer gives `rejected (quality regressed)` or `held`;
  - lost calls of delegated children count also when the profile that lists them has no ledger, in `experiment report`, `route simulate` and `route recommend`;
  - each comparison is held against its own worst control, so the 14-day line no longer reads `improved` because the control lost calls;
  - `route simulate` and `route recommend` name the profiles they say nothing about, because Hermes counted calls there and the ledger has none (`profiles_not_recorded`);
  - a `last_activity_at` of 0 or before the session's start counts as not recorded.
- Sixth round of the same rule (#122): evidence that names no owner withholds the claims it could touch; where it belongs is no longer modelled. In `experiment report`:
  - an outcome without a session id, tested since the before window began, gives no verdict on cost per accepted task, however many other outcomes there are: losing one id could create `improved` or `rejected (cost per accepted task rose)`;
  - outcomes tied by time inside one session, or under a session whose own calls are gone, are no longer taken as independent, which could create `held` or `rejected (quality regressed)`;
  - no `worse` while a call of a delegated child is missing that an affected profile without calls before the change may have logged;
  - no `improved`, `worse` or `no detectable change` while a main call has no session id: a large session that lost its id made a difference look surer than it was. The new verdict `inconclusive (session ids missing)` says to record the session id. A control with such a call cannot be cleared;
  - `no detectable change` becomes `inconclusive (some usage unknown)` when unreported usage could hide a change;
  - outcomes tied by time to main calls without a session id, or made while a session ran that is missing calls (no row, or active more than an hour after its last one, and no count), are not taken as independent;
  - a call without a session id that may have followed a compression leaves its rebuild unknown, also in `compress-audit`, so lost ids no longer hide a rise in rebuilds;
  - a delegated child without calls in any ledger is counted as missing whatever other rows its parent's profile has, also in `route simulate` and `route recommend`. A child of a profile that never had TokenScope therefore withholds a saving.
- No text that a command prints can send terminal escapes: control characters in recorded names (tasks, models, providers, profiles) are written as `\\uXXXX`.
- `profile` costs a task by all its calls, not only those inside the window, gives no cost per task with a damaged store or an unreadable ledger, and no longer counts a call that did not report its cache read as a rebuild (`rebuild_unknown_calls`).
- Profile names with control characters or a backslash are escaped in reports, so a directory name cannot send terminal escapes and two directories never share a name.
- `optimise` R10/R16 and `experiment report` no longer go silent on complete data when a profile's earlier rows are older than the days they load: with recorded outcomes they read the whole ledger.
- `compress-audit` reads each session's attempts once, so report time no longer grows with compressions times calls; output is unchanged.
- `anomalies` scores sessions that share a baseline once (12,000 sessions: minutes to under a second), and `profile` no longer drops sessions with unknown usage from the baseline it compares against.
- `anomalies` could flag a session or day because usage was missing from its baseline (#122): rebuild rates counted unreported cache writes as none, and baseline sessions and days with an unreported call were dropped, which lowered the median. Both now stay in the baseline as ranges, and a flag must hold for every value in them. Output on complete usage is unchanged; with unknown usage, `baseline_days` counts those members and a value can read `too uncertain: unknown usage` ([rule](docs/measurement.md#claims)).

### Added
- [Pre-release checks](CONTRIBUTING.md#check-json-reports-before-tagging) for `profile --json` and `share` on synthetic data and empty histories.
- [docs/measurement.md](docs/measurement.md): what a missing number means, which calls each report counts, and what a comparison may conclude. `tokenscope/measure.py` implements it, checked against brute force.
- `weighted_bounds` (`[low, high]`, `high` is `null` when there is no upper end) and `failed_calls` in usage reports; `total` and `unattributed` in `projects`, `unattributed` in `sessions`; `observed_max` and `headroom_per_unknown_call` in `check`; `break_even_per_failed_call` in `experiment report`; `lower_bound` in outcome reports.
- Code map in `docs/map/`: which files own each part of TokenScope, what else a change hits, and the main flows. `tests/test_code_map.py` fails when a link or cited symbol stops existing, or a module has no card.
- Publish [the JSON Schema](schemas/share.json) for `tokenscope share`, covering successful and failed analysis.
- Price sheet: Claude Sonnet 5.6 and Opus 5.6 (read 2026-12-22).
- `tokenscope tools --round-trips` (and the standalone dashboard's Tool exposure section): the model calls that ran after tool results (observed), cumulative context exposure capped at each call's reported input (estimated), and batching candidates with a ceiling on re-sent prompt (inferred, not a saving), per tool and per profile. See [docs/round-trips.md](docs/round-trips.md).
- `optimise` R15 proposes a batching experiment when runs of small single results are at least 1% of weighted units, and drops to an observation when your own completed batching experiment did not support it.
- `compress-experiment`: arm kind `batch`, and per-attempt calls, failed calls, fresh input, cache reads and writes, output and wall time in the report (`per_attempt`), failed attempts included.
- `benchmarks/batching.py`: the batching experiment end to end with a scripted agent, warm and cold cache, 0 model calls.
- `schemas/waste.json`: a JSON Schema for `tokenscope waste --json`, checked against empty and demo output by `tests/test_json_schemas.py` (#92).
- Publish `schemas/week.json` for `tokenscope week --json`, including calendar weeks and unknown usage.
- `tokenscope init` now finds and ingests OpenCode (`--opencode-dir`), and ends with the finding `tokenscope optimise` ranks first (top `investigate` / `experiment` / `verified` finding, same wording and evidence level), so a first run ends on something to act on. `--json` gains `first_finding` (`null` on a dry run). A failure in that step is reported by class name and never fails `init`. See [docs/quickstart.md](docs/quickstart.md).
- `tokenscope share`: a sanitised, allowlisted summary (`tokenscope.share.v1`) for issues and independent testing: versions, OS family, per-agent row counts, coverage, capability levels and per-finding rule/status/evidence/share. No paths, identifiers, model, tool or file names, or free text. See [docs/validate.md](docs/validate.md).
- `scripts/bench_firstrun.py`: a deterministic first-run benchmark on a synthetic home (Claude Code with planted waste, Codex, OpenCode) and the known-answer procedure in [docs/validate.md](docs/validate.md).
- `optimise --json` `coverage.tool_result_input_tokens`: the denominator of the R01, R02 and R15 shares.
- [JSON Schema for `tokenscope profile --json`](schemas/profile.json) covering the aggregate report, including empty windows and unknown usage.
- `tokenscope experiment report` has a quality guard. It joins recorded outcomes (the outcome store, or `--results`) over the same before/after windows and reports pass rate and weighted units per verified success on each side. The top-level verdict stays `improved` only when the pass rate held (>=10 outcomes each side, 90% Newcombe interval rules out a drop over 10 points). Otherwise it reads `improved (quality unclear|not checked)`; a proven drop gives `rejected (quality regressed)`. The report ends with `NEXT:` steps. `--json` gains `quality` and `next`; `vs_same_length` keeps the cost-only verdict. See [docs/experiments.md](docs/experiments.md).

- `tokenscope compress-experiment`: per-arm `exposure` (tool names / terminal command families expected `present` or `absent` among the tool calls in each attempt's window, scoped like cost). The report counts them per arm, and a comparison whose arm or baseline fails the check is never recommended. `--json` gains `exposure` and per-comparison `exposure_failed`. See [docs/compress-experiment.md](docs/compress-experiment.md).
- `compress-experiment report` per-comparison `cost_ratio`: per-task paired log ratio, geometric-mean ratio with a Student-t 95% interval (verdict `no variation` when every task has the same ratio), exact sign-flip p, observed σ, smallest detectable saving, tasks needed for `target_saving`, and the verdict at 12 price corners (`price_corners.robust`). New stdlib module `tokenscope/paired.py`.
- `compress-experiment plan` prints cost power from `sigma_prior` (default 0.32, from the 2026-12 CCE pilot) and `target_saving` (default 0.2), and warns when the suite is underpowered or no arm declares `exposure`.
- `eval` suite `config.profiles` and `compress-experiment` arm `profiles`: count only those profiles' ledgers towards an attempt's cost; recorded in the manifest. A suite's `config.profiles` is recorded in the experiment manifest, so editing it between runs invalidates the pairing for arms that inherit it.
- `benchmarks/paired_intervals.py`, `benchmarks/attribution_check.py`, `benchmarks/cce_pilot_reanalysis.py` with reports, and [docs/experiment-design.md](docs/experiment-design.md).
- Dashboard profiler: section navigation, a session explorer that compares two sessions call by call, and on-demand tool exposure in the standalone dashboard; matching section navigation in the Hermes tab and desktop page. See [docs/dashboard-redesign.md](docs/dashboard-redesign.md).

### Changed
- **Missing usage can no longer create a claim** (#122). Every "improved", "worse", "regression", "cheaper" and R10/R16 direction now goes through one test (`tokenscope/claims.py`) that sets each missing number against the claim, and tasks or attempts of unknown cost stay in the comparison. Expect fewer verdicts: one task without calls, or whose calls reported nothing, is enough to withhold one, and the reason is given. See [docs/measurement.md](docs/measurement.md#claims).
- Totals are `null` in JSON and "unknown" in text when there were calls and none reported usage. They read 0.
- `outcomes` keeps every task in the cost per accepted task, and says how each is tied to its calls (`links`), which are only partly recorded (`partly_recorded_tasks`, `start_not_recorded_tasks`, `maybe_started_before_record_tasks`) and how much use belongs to no task (`use`). `--baseline` gives a `direction` only when it holds whatever the missing numbers were; `difference` is `null` when a side is not fully known.
- `eval` compares the cost per accepted attempt as well as per attempt, and gives no verdict when an attempt of unknown cost could reverse it.
- `trend`, `today`, `week`, `anomalies` and `optimise` give no change figure when a profile was first recorded inside the compared period (`uncovered_profiles`), and name profiles that stopped (`silent_profiles`).
- `experiment report` adds `rebuild not assessed` when no call after a compression shows whether the cache survived.
- Usage totals, budgets, outcome costs and experiments count **every attempt**. They left failed calls out. Failed calls usually report no usage, so a period with one now has a lower bound instead of an exact total, and `check` answers `unknown` (exit 4 with `--strict`) where it said `ok`. Call counts rise by the number of failed calls.
- `experiment report` says `improved` only if everything consumed per answered call also fell, with every missing number set against the claim. A run with 1,000 failed calls of unknown size no longer reads as a 90% saving.
- `experiment report` says plain `improved` only when less was also spent per accepted task. Without that evidence it says `improved per call (...)`; if it rose, `rejected (cost per accepted task rose)`. Scripts that match the old text need updating.
- `weighted` is `null` for a call whose cache counters were not reported. It was priced as if nothing had been cached. In `export` this affects sources that do not report cache writes.
- `pytest -n auto` runs the tests in parallel locally, using the hash-pinned `pytest-xdist` test dependency. CI and plain `pytest` stay serial.
- Eval manifests record `"attribution": "scoped-v1"`. `compress-experiment report` treats runs priced by another method, or over a different profile set, as invalid rather than pairing them, and `run` will not resume over them.
- Eval and compress-experiment cost attribution excludes ledger rows of sessions that started before the attempt, or were delegated from one (`excluded_calls`, `unscoped_calls` in the cost block). On the 2026-12 CCE pilot, time-window attribution matched per-session ground truth in 5 of 12 attempts and reported the off → on cost ratio as 1.35 instead of 0.95. Scoping alone gives 9/12; with `profiles`, 12/12.
- `compress-experiment` recommends an arm only when the paired cost ratio also says `saves` (and, when the token split is known, `saves` at every price corner), not only the additive cost change. The additive bootstrap's 95% interval covered 79-80% at 4 tasks and 89-90% at 12 in simulation. Under lopsided noise (an arm that sometimes runs long) neither interval reliably sees a higher total: see [docs/experiment-design.md](docs/experiment-design.md).
- `sources.load_sessions` entries gain `started` (epoch seconds or `None`; older state.db without the column still loads).
- README opens with the one-line pitch, a no-install try (`uvx --from tokenscope-ai tokenscope init`), one finding screenshot and three bullets; the rest moves below unchanged. `CONTRIBUTING.md` gains a five-step first-PR path, and `docs/img/social-preview.png` is the 1280x640 repository social image.
- `tokenscope experiment report`'s top-level `verdict` (and the digest's) is now quality-gated: without recorded outcomes a cost improvement reads `improved (quality not checked)` instead of `improved`.
- `tokenscope optimise` reads tool results from every source by default (`--source all`; was `hermes`). Before, a user without Hermes got no tool-output findings from their Claude Code transcripts unless they knew the flag. `--source hermes` restores the old behaviour.
- `optimise` capabilities name `codex` and `opencode` separately instead of folding them into `sdk`.

### Fixed
- **Claims between task sets when records are missing** (#122). A partly recorded task no longer places a model or profile group by the calls that survive (it could create R10, R16 and "cheaper" claims). A delegated child whose id another profile's `state.db` also lists stays with its parent. Calls without a session id (auxiliary calls aside) leave the tasks that ran beside them without an upper end. An id listed by two `state.db` files stays shared, and another profile's start time is never used. No direction is given when a task is in one result set only, or with fewer than two independent units on a side (experiments and `eval` too). `lower_bound` is true whenever an upper bound is `null`, also in `--group-by` text. R16 says when unplaced tasks, not too few outcomes, block it. `route recommend` no longer takes its holdout cut for the start of the record. Outcome reports gain `tasks_beside_sessionless_calls`.
- `anomalies` left tasks whose calls all failed out of a day's pass rate, which made that day look better.
- `experiment report` could say the cost per accepted task fell when the later tasks were read from transcripts, which never show a failed call.
- Sessions of two profiles that share an id are no longer mixed in compression events, rebuilds, delegation trees, round trips, cache simulation, `optimise`, `profile` and outcome costs.
- Percentage changes in `today`, `week`, `trend` and digests are not given when either period has unknown usage; `today`, `week` and `trend` give the possible range (`change_pct_bounds`).
- The `sessions` schema allows a null `cache_rebuilds`, which the report already returned when no call reported cache writes.
- `today` and `week` give no change figure when the ledger does not cover the whole earlier period. Steady use on a 10-day-old ledger read as +133%. `check` says when a window is only partly covered (`covered_hours`).
- `projects` says how many projects it left out of the list (`total_projects`).
- An unreported cache write is no longer read as "no rebuild" by budgets, `profile`, `experiment` and compression reports.
- A ledger that cannot be read no longer disappears silently: totals become lower bounds, `check` answers `unknown`, and comparisons refuse to run.
- `optimise` gives no change against your baseline when either period has unknown usage; model shares say when they are shares of known usage (`share_basis`).
- A Claude Code request recorded by both transcript ingestion and OTLP is counted once.
- Codex ingestion keeps a call whose newer usage record is empty when the older record has its usage.
- The dashboard, MCP and text reports say `at least` for partial totals, and which figures are shares of known usage.
- `anomalies --fail-on-anomaly` exits 4 when a ledger could not be read and nothing high was found in the rest.
- Unreported usage is no longer read as 0 in five more places. The context meter and hand-off status are unknown when the latest main call reported no prompt size (before, it showed `0%` and `ok`), and no older reading stands in for it; `check` says that is why. `today`/`week --json` `top_context` is `null` when no main call reported usage (schemas updated). `compress-audit` leaves before, after, cache write and rebuild unknown, and no longer counts an unreported cache read as a rebuild. `diagnose` leaves unreported calls out of its totals and sizes and counts them in `unknown_usage_calls`. `experiment report` leaves them out of its averages and active days and shows how many; a result that would be `improved` is `inconclusive (some usage unknown)` when either side has such a call, or a call after a compression with no usage, so missing data can no longer look like a saving. Failed calls are noted, not blocking, and `compress-audit` looks past them for the call after a compression.
- Hermes observer: when closing took a while because many rows were still queued, the health counters (`dropped`, `duplicates` and others) could be lost although time was left. The final save now gets its 2 seconds from the end of the queue, still inside the `close()` timeout.
- `tokenscope ingest claude-code`: completing a stored response could leave a cache-write split that no longer added up to its write total, or erase stored input counts, when a later copy of the transcript had other or fewer counts than the first. The input group is now filled only by an event with a complete total, and a split that does not add up becomes unknown. A row damaged earlier is corrected only if a later copy also has a larger output count.
- `tokenscope ingest claude-code`: when two copies of one response read in the same run disagreed, their input counts were combined one by one into a total neither copy had. One copy's counts are now kept whole, a complete one if there is one. An unknown output count followed by a known 0 is now stored as 0. A mixed total stored by an earlier version is not corrected.
- `tokenscope ingest opencode` now adds reasoning to `output_tokens` (OpenCode stores it separately). Before, output was under-counted and calls with more reasoning than visible output were rejected. Rows already in the ledger are not rewritten.
- Calls on a 1M-context model variant (`claude-opus-5-6[1m]`) were stored with no model, because the `[1m]` suffix failed the identifier check. The suffix is now kept, for model fields only, and the price sheet ignores it when matching. SDK events naming such a model were rejected whole and are now accepted. Rows already stored without a model are not changed, so per-model figures that do not fall back to `state.db` step up from this version. A call whose response named the model without the suffix is now stored under the requested, suffixed name. In a session that spans the upgrade, the change from no name to a name can be reported as a model switch.
- `route simulate` and `counterfactual` did not always treat the `[1m]` variant as the same model. A routing policy refused it in `route_to` and `default`, and `counterfactual` refused it in `--to` and `--from`. `counterfactual` also simulated moving `claude-opus-5-5` tasks to `claude-opus-5-5[1m]`, and both counted a task that used the two names as mixed. These now work. A policy's `when.model` condition still does not accept the suffix. Without `--to`, `counterfactual` now lists such a model once.
- R01, R02 and R15 divided tool-result tokens by the input of every agent, including agents whose tool results are never read (Codex, OpenCode, SDK). A large Codex window could push a real Claude Code or Hermes tool-output problem below the 10% threshold, or shrink its reported share. They now divide by the input of the sources whose tool results were read. R04 and R14 (usage-only) are unchanged.
- `tokenscope ingest opencode`: read-only ingestion of OpenCode v2's local SQLite session database (`opencode.db` and channel databases under its XDG data directory) as agent `opencode`; one row per assistant message, deduplicated on re-runs. See [docs/opencode.md](docs/opencode.md).
- When saving only the health counters fails for a reason other than a busy ledger, the counted `write_errors` now records its error text, so `status` and `doctor` show why. An exhausted disk budget is still not a write error.

## [0.10.0] - 2026-12-19

### Added
- `schemas/today.json`: a JSON Schema for `tokenscope today --json`, checked against empty and demo output by `tests/test_json_schemas.py`.
- Claude Code and Codex plugins (`plugins/claude-code`, `plugins/codex`) with self-hosted marketplaces (`.claude-plugin/marketplace.json`, `.agents/plugins/marketplace.json`): lifecycle hooks that refresh the ledger in the background, and `usage`, `context-waste`, `optimise` and `dashboard` skills. Not submitted to any directory; the Codex plugin has hooks and so is not eligible for OpenAI's public directory. See [docs/plugins.md](docs/plugins.md).
- `tokenscope hook <claude-code|codex>`: the hooks' entry point. Starts one detached, single-flight, 60 s-debounced `ingest`, always exits 0, never blocks.
- `tokenscope mcp`: a read-only, stdlib-only MCP server over stdio (spec 2025-06-18) exposing `usage_summary`, `expensive_sessions`, `context_waste`, `recommendations`, `cache_efficiency` and `compare_agents` over every ledger. Aggregates and identifiers only; no prompts, paths or money. See [docs/mcp.md](docs/mcp.md).
- `tokenscope statusline`: a one-line Claude Code status line (context %, cache hit ratio, model, tokens in the last 24 h) with a 60 s cached ledger signal; `--print-config` prints the settings snippet and edits nothing. See [docs/statusline.md](docs/statusline.md).
- `tokenscope init`: first-run onboarding. Finds Hermes ledgers, Claude Code transcripts and Codex sessions on this machine, ingests the last two with the same code as `ingest claude-code` / `ingest codex` (safe to repeat), and lists the next commands to run. `--dry-run` writes nothing, `--json` prints `tokenscope.init.v1`; a failure in one agent is reported on its own line. See [docs/quickstart.md](docs/quickstart.md).
- `tokenscope ingest codex`: read-only, incremental ingestion of OpenAI Codex session files (`~/.codex`) as agent `codex`, with Codex-reported 5h/weekly plan windows shown by `tokenscope ingest codex`. See [docs/codex.md](docs/codex.md).
- `tokenscope dashboard`: a standalone local web dashboard that does not need Hermes. Loopback-only, read-only, per-run URL token plus Host/Origin checks, strict CSP, no external requests; one page over all ledgers (Hermes profiles, Claude Code, Codex, SDK agents) laid out most urgent first: a compact searchable agent picker (active agents first, the rest behind "Show all") next to the date range; an attention row with a context status (hand-off warning only for a live chat, always with when it was measured) and the top three findings as plain-English cards with the evidence, trade-offs and limits behind "Why am I seeing this?"; measured-vs-estimate headline numbers with weighted units labelled as relative usage, not a bill; a daily trend that draws uncovered days as gaps, with exact values in a table; the leading agents, models and sessions with every column behind "View all models" and "View session details"; and unusual activity that says "not enough history" instead of zero until something could be scored. Static files ship as package data. See [docs/dashboard-standalone.md](docs/dashboard-standalone.md).

- Ledger schema 4 (instrument integrity): `requests.cache_write_5m_tokens` and `cache_write_1h_tokens`, the cache-write TTL split (NULL = unknown, never 0; `cache_write_tokens` stays the total and the parts add up to it), and a `ledger_meta` table. A 0.9 ledger upgrades in place on the next write; an older tokenscope refuses a v4 ledger. Filled by `ingest claude-code` (also completes already-stored rows on a re-run), `tokenscope record` / the SDK (`cache_write_5m_tokens`, `cache_write_1h_tokens`) and OTLP spans carrying `tokenscope.cache_write_5m_tokens` / `_1h_tokens`; carried by `export` (csv, jsonl, OTLP) as new trailing columns.
- `tokenscope.prices`: an opt-in dated per-model price sheet with `price()` / `reprice_row()` in USD. Unverified entries or missing counters give None, never 0. No report uses it. See [docs/prices.md](docs/prices.md).
- `tokenscope diagnose --ttl-split`: weigh 1h cache writes at 2.0 where the split is known. Default weights are unchanged (flat 1.25).
- `TOKENSCOPE_STUDY=1`: opt-in study mode with no time-based pruning; the `TOKENSCOPE_MAX_BYTES` ceiling still applies and `doctor` warns. Default retention is unchanged. See [docs/everyday-use.md](docs/everyday-use.md).
- `status` and `doctor` show `last_errors` (error class and up to 200 characters, paths replaced) behind the `write_errors` and `maintenance_errors` counters. `doctor` also reports `study_mode` and `warnings`, including a `tokenscope` launcher on PATH that no longer starts (with the fix command; nothing is changed automatically).

### Changed
- **Rollout:** the first open by the new CLI or plugin upgrades a shared ledger to schema 4; older observers then refuse it (`LedgerTooNew`) and stop recording. Upgrade the plugin and the CLI together; there is no downgrade.
- The Hermes observer records `response_model` as the model when the hook payload has no `model`, so the model no longer depends on a later join with `state.db`; `model` may now come from `response_model`.
- `tokenscope.prices`: a Mythos 5.2 / Fable 5.2 row (the API id strings are unverified), a Haiku 5.5 output price and its above-100,000-token prompt tier, and `quote()` / `quote_row()` returning `(usd, as_of)`.
- `diagnose --ttl-split` accepts `--weights '{"cache_write_1h": N}'` and reports how many rows used a known split and how many stayed flat.
- `doctor` shows study mode from the environment of the shell that runs it (not the writer's). Turning study mode off resumes pruning: receipts past their retention are removed within a few housekeeping passes.

### Fixed
- A cache-write TTL split is stored whole or not at all: the SDK rejects a half split or one without `cache_write_tokens`, `ingest claude-code` stores NULL for them, and a re-ingest completes a stored row's split only when both columns are NULL.
- Error text in `status` / `doctor` also hides UNC paths, `~/` paths, quoted paths with spaces and relative paths with separators. The `tokenscope` launcher check no longer runs a launcher found in the current directory and kills a hung launcher's whole process tree. `--db` is resolved before it is matched (case-insensitively) and is refused together with an explicit `--home` / `--profile`.
- `--db` was ignored by every report that reads a Hermes home (for example `models --db FILE` aggregated the whole home while `stats --db FILE` was scoped). Those reports now read only `<dir>/tokenscope/ledger.sqlite3` when given that path (and say so on stderr), and exit 2 with an explanation for any other `--db` value. `budgets` (whose `suggest --write` writes under the home) and other commands outside that read-only set refuse `--db` instead of writing beside that ledger. On a timeout the launcher check runs `taskkill` from System32 by full path, and a PATH entry it cannot read is skipped instead of crashing `doctor`.
- `hermes plugins install bdaly3412/tokenscope` no longer stops at a security-scan "caution" prompt. The only HIGH finding was the dev-only `scripts/bench_dashboard.py` listing its open handles through the proc filesystem; it now reads `/dev/fd`, the same table. `hermes plugins validate .` reports `security scan — safe`, and a test keeps it that way.
- Two writers opening a brand-new ledger at the same moment (for example two first-ever `tokenscope ingest` runs) could fail one of them at once with "could not write ledger: OperationalError". SQLite does not wait on a busy ledger when switching it to WAL mode; TokenScope now waits there for the same time as for any busy write.

## [0.9.0] - 2026-12-17

### Added
- `tokenscope optimise` (alias `optimize`; Hermes: `hermes tokenscope optimise`). One read-only command that answers three questions: what to change in your agent setup, why, and how to verify it. A single bounded snapshot feeds twelve rules (R01–R12) that reuse the existing analyses: tool attribution, repeated reads, profile context and rebuild detection, anomalies, outcomes, counterfactual, budgets and compression experiments.
  - Each finding carries an evidence level (`observed`, `inferred`, `simulated`, `experimentally_verified` or `insufficient_evidence`), a non-additive impact, overlapping findings, risks, a verification plan and its limitations.
  - Findings are ranked by status tier, then evidence level, then share of the window. The engine abstains when nothing passes a gate.
  - Coverage reports retention limits, unknown usage and observation gaps. Per-source capabilities are computed from the data.
  - JSON follows the new published schema `schemas/recommendations.json` (`tokenscope.recommendations.v1`).
  - Also shown as a section of the HTML report and the dashboard/desktop tab (new route `GET /optimise`; `/recommendations` is unchanged). Semantic-cache simulation (R11) stays out of the fast report.
  - Tool exposure is labelled upper-bound context exposure and split into cache-read / cache-write / uncached / unattributed tokens from recorded per-call cache fields. R02 separates identical-size re-reads from different-size reads, reads after a write/edit tool and reads after a command. New R13 (latency, with a per-source availability matrix; no timing is ever fabricated), R15 (tool/MCP candidates) and `--project NAME` (R14; explicit / inferred / unavailable attribution, unallocated work never assigned). Additive within the v1 schema.
  - R16 workload-normalised efficiency (category `workload`): weighted units per verified success (plus cache-write per outcome, tool calls and wall time per success, descriptive) compared only inside one stratum of project x profile x model x outcome kind x explicit labels, earlier half against later half, with bootstrap intervals and >= 30 joined outcomes per half. Below that it emits an `evidence_collection` finding stating how many of 30 outcomes exist. Unknown usage, mixed profile/model and unattributed tasks are excluded and counted; prompts are never read.
  - Verification plans: every finding's `verification` now carries `baseline`, `suggested_change`, `comparable_workload`, `outcome_measurement`, `resource_metrics`, `minimum_observation`, `confounders`, `acceptance_criteria`, `revert_if` and a `command_plan`; commands that run a suite or command or change a setting are `requires_owner_approval: true`. Suggested commands are tested against the CLI parser; `tokenscope outcomes --by profile` (not a flag) became `--group-by profile`. `cli.build_parser()` is now separate from `main()`.
  - See [docs/recommendations.md](docs/recommendations.md).
  - Subscription wording: `usage_context` (weighted units per active day against your own earlier active days, session/project concentration, weighted units per verified success) and `impact.pressure` (cache-write, uncached-input, output and top-session shares of a finding's own sessions; unknown fields stay `null`). Text and JSON state that plan, quota and remaining capacity are not observable; no money, quota-percentage or rate-limit claim is made, and a test scans all emitted wording for banned claims. Additive within v1.
  - Configuration-aware advice for Hermes: new `tokenscope/hermesconfig.py` reads an allowlist of six keys (`compression.threshold`, `compression.threshold_tokens`, `compression.proactive_prune_tokens`, `compression.micro_compact`, `delegation.max_spawn_depth`, `model.default`), verified against Hermes 1.0.4, per profile, and nothing else (no `.env`, credentials, endpoints or other sections). R03, R04 `context_rewrite`, R05 (experiment tier) and R06 add a `configuration` block with the observed value, proposed trial, consequences, verification and rollback; an unknown Hermes version or an unreadable value gives a conditional "check whether your version exposes X" instead. Never applied automatically. Additive within v1.
- Ledger schema versioning: the ledger now carries `PRAGMA user_version` (`core.LEDGER_SCHEMA_VERSION`, currently 3), and the old additive checks are numbered upgrade steps applied with the stamp in one write transaction. Existing ledgers are recognised by their tables, upgraded only where missing, and stamped. A ledger written by a newer tokenscope is never written: recording is skipped with one warning per process, reports still read it, and `doctor` now shows `schema_version` / `schema_supported` and exits nonzero for it. The versioning policy (ledger version and `tokenscope.X.vN` output tags) is in [docs/core.md](docs/core.md#versioning-policy).

### Changed
- **Dashboard and desktop tab are scoped to the active profile (privacy).** Both pages sent `all=1`, and the server let it override the host's profile and walk up to the shared Hermes root, so a tab described as "this profile's" could show another profile's models, projects and sessions. Every v2 route (`/overview`, `/tools`, `/waste`, `/models`, `/sessions`, `/trend`, `/anomalies`, `/context`, `/windows`, `/optimise`, `/recommendations`) now reads only the active profile's ledger **and its `state.db` session metadata** (`sources.load_sessions(home, only)`; `scope_sessions` in `summary.build` and `optimise.build`). `?all=1` is accepted and ignored. `?profile=` works only for the active profile; any other name, listed by the host or not, gets the same `unknown profile` answer. A combined report is a separate, explicit `?scope=combined` that works only for profiles the host lists in `TOKENSCOPE_COMBINED_PROFILES` (unset means none); the pages show a **This profile / Combined** toggle only when the server reports `combined_available`. The payload `scope` is now `{mode: "profile"|"combined", profile, profiles?, combined_available}` (`mode: "all"` is gone). Cached reports are keyed by profile set, so switching profiles never returns the previous profile's report. CLI commands are unchanged (all profiles unless `--profile`). Tests: `tests/test_dashboard_profile_scope.py`.
- Performance (v0.8.2 hardening, [docs/performance-report-v0.8.2.md](docs/performance-report-v0.8.2.md)): the tool-result scan behind `/tools`, `/waste`, `/optimise`, `/recommendations` and the matching CLI reports now reads only sessions with a result in the window (rows identical to v0.8.1, proven by a differential test). 365-day demo: dashboard cold page 1.61 s -> 1.07 s (median of 14), SQL statements per page 56,182 -> 1,210, 7-day CLI reports about 31% faster. Real home, 1-day window: 2.7 s -> 0.7 s. At 100k calls cold page is 7.75 s -> 2.36 s, but at 1M calls only 224 s -> 199 s (the tool-result routes scale superlinearly and are not yet profiled).
- **Performance (v0.9 scaling, [docs/performance-report-v0.9.0.md](docs/performance-report-v0.9.0.md)).**
  - The tool-result scan is scoped to the window through Hermes's existing session index. The index is detected read-only and never created; without it the old full scan runs.
  - A lazy exact command lexer replaces eager `shlex`.
  - `exposure_split` slices only the later calls it needs.
  - The ledger gains a `requests(started_at)` index. It is built on the writer thread only when the disk budget admits it, and it does not change the schema version, so 0.8.x still opens a 0.9 ledger.
  - The dashboard routes serve stale-while-revalidate: fresh for 30 s, then the last payload (with `data_age_s`) for up to 15 min while one background refresh runs. `?refresh=1` always recomputes.
  - Both pages keep the last payloads in memory only. They paint them on reopen once `/context` confirms the same profile, and request the ledger-only sections before the analytics.
  - Results: at 1M demo calls the backend cold page went from 50.6 s to 0.26 s (peak RSS 221 -> 134 MB), and the desktop tab from 49.7 s to 1.1-1.3 s to complete. On a real home with a warm OS cache, the desktop cold open went from 2.3-9.6 s to 1.2-1.7 s, and a reopen past the TTL from 2.1-2.5 s to 48-60 ms.
  - Known limit: with a cold OS file cache, the analytics remain I/O-bound (4-5 s for a 7-day window on an 830 MB `state.db`).
- `GET /diagnostics` (dashboard): cache counters only (entries, hits, misses, coalesced, evictions, in flight). No keys, names, paths or payloads.
- `tokenscope ingest claude-code` JSON output gains `upgraded`.
- `today`/`week`: when no waste finding exists and one model is 50% or more of weighted use, the suggested action no longer says "route routine work to a cheaper model". Usage share is no evidence for a model change. The line now points to recording outcomes and `tokenscope optimise`.

### Fixed
- README demo animation: the `░▒▓` bar characters came out as tall, speckled light boxes that overlapped the line above on several platforms. `scripts/render_terminal_svg.py` now draws them as rectangles on the character grid, with each text run positioned on its own, and `docs/img/demo.svg` is re-rendered (same text).
- Dashboard and Desktop optimisation reports omit shared outcomes and compression experiments because their stores lack profile ownership. Local CLI optimisation inspects at most 25 recent experiment manifests, including incomplete entries, and reports up to five completed experiments. In those reports the capability line says outcomes are not shown (no profile owner) rather than not recorded, and `optimise.build` refuses a snapshot that already read shared evidence when asked to omit it.
- Documented that the default context alert also applies to gateway chats and can ask the model to write `LATEST.md` there (README, `docs/context-alert.md`, SECURITY.md). Behaviour is unchanged.
- Dashboard memory grew without bound: route payloads and single-flight locks were never pruned, and scan locks leaked when a scan was evicted mid-flight (948 + 132 locks after 400 refresh cycles, still growing). One bounded cache (`tokenscope/ttlcache.py`) now holds at most 256 route payloads and 8 scans (2M-cell budget). Flight records exist only while computing, failures are shared with waiters and never cached, and scans are released 5 s after the last route finishes.
- Claude Code: a response stored while still streaming (one content block over 120 s) kept its partial `output_tokens`. A later ingest now completes the row in place, never lowers a value and never adds a row.
- Context alert: two chats finishing a call at the same moment could overwrite each other's `alert-state.json` entry, causing a repeated or missed warning. The state update is now serialised by a lock file (`alert-state.json.lock`) with a 0.25 s bounded wait; on timeout or a lock error it falls back to the previous best-effort write, so the hook never blocks or raises. See `docs/context-alert.md`.
- A time before 1970 or after year 9999 in an outcome (`started_at`, `recorded_at`, `outcome record --start/--end`) raised `OSError` on Windows and crashed `outcomes`, or hid every outcome from `optimise`. It is now the ordinary "bad time" input error naming the line.
- `tokenscope optimise` R09 (budgets) measured its 7-day window over only the last `--days` days, understating use for `--days` 1 to 6. It now always reads the last 7 days and reports `window_days` 7.
- `--days inf`, `1e999` or `nan` on any command that takes a number of days (and the other options that share its check, such as `--since`, `--threshold` and `--ttl`) is now rejected with the usual usage error instead of a traceback.
- `tokenscope optimise` filtered the outcome store by the wall clock rather than the snapshot's clock, so with an explicit `now` outcomes and ledger rows could cover different windows. Both now use the snapshot clock.
- `tokenscope optimise` R12: five newer in-progress compression experiments no longer hide an older verified one, and an experiment manifest deleted during the run is skipped.
- `tokenscope optimise` R04 no longer counts a rebuild after a zero-input call as a large append.

## [0.8.1] - 2026-12-14

Packaging and distribution release. No change to recording, reports, schemas or storage.

### Changed
- The Python distribution is now named `tokenscope-ai`, because `tokenscope` on PyPI is an unrelated project. The `tokenscope` command, `import tokenscope`, the Hermes plugin name and every storage path are unchanged. A pipx or uv tool install made before 0.8.1 is registered as `tokenscope`: uninstall it under that name before installing 0.8.1.
- `tokenscope --version` and the `export` header read the version only from a distribution whose files contain this exact package, so an unrelated `tokenscope` distribution in the same environment can never be reported as TokenScope's version.
- Package metadata: SPDX `license = "Apache-2.0"` with `license-files`, a description that covers the standalone CLI, and project URLs.
- README and `docs/install.md`: one install table for Hermes, the standalone CLI and contributors, a one-minute demo, and which features need Hermes.

### Added
- Release workflow: a `pypi` job uploads the release's own attested wheel and sdist (checked against `SHA256SUMS`) with PyPI Trusted Publishing (OIDC, no stored token) from the `pypi` environment. It runs only after the GitHub release is published, only when the version is not yet on the index, and only for tags that build `tokenscope-ai`. `workflow_dispatch` with `index: testpypi` uploads a rebuild to TestPyPI through the `testpypi` environment and leaves the GitHub release untouched.
- CI `package` job on Linux, macOS and Windows (Python 3.11 and 3.14): builds the sdist and wheel with the release toolchain and installs each into a fresh virtual environment with `scripts/check_dist.py` (metadata, no runtime dependencies, `tokenscope --version`, demo, reports, `doctor`, clean uninstall), plus a `pipx` install of the wheel.

### Fixed
- `tokenscope demo` now writes the `ledger_retention` row, as the observer does. Without it, Hermes' writer housekeeping raised `TypeError` on a demo ledger, which stopped recording if a demo home was used as a live Hermes home. Ledgers written by earlier demos are also read safely.

## [0.8.0] - 2026-12-14

### Added
- `tokenscope cache-sim [--days 30] [--thresholds 1.0,0.9,0.8,0.7] [--ttl-hours 168] [--include-followups] [--include-tool-turns] [--answer-agree 0.5] [--json]`: offline measurement of how much recorded traffic is redundant and what a semantic cache would have saved, net of an estimated cost for wrong hits (answer-divergence proxy). Follow-ups, tool-dependent and mutable turns are excluded by default and counted by reason; unknown usage is counted, never priced 0; output holds no message text, hashes or session ids. Builds no cache; `schema: tokenscope.cachesim.v1`. See `docs/cache-sim.md`.
- `tokenscope compress-experiment plan|run|report|list`: paired, order-balanced quality experiment for context compression (pruning, summarising, compressing) over the eval harness. Each arm is applied by your own task command via `TOKENSCOPE_ARM` and the arm's `env`; the report gives per task type pass rate (Wilson), cost per attempt and per verified success, a paired bootstrap quality difference and cost change against the baseline arm, and recommends an arm only for a task type where it is non-inferior and cheaper. `run` needs `--confirm-spend` when any task calls a model. `evalharness.run_suite` gains an `extra_env` argument. `schema: tokenscope.compress.v1`. See `docs/compress-experiment.md`.
- `tokenscope route recommend --quality-target P [--to MODEL ...] [--holdout-days N] [--write FILE] [--json]`: offline search for a routing policy built on `route simulate` (every evaluation is the simulator). Candidate rules use pre-call features only; a target is admissible only when its recorded outcomes' Wilson lower bound reaches P; greedy composition; recommended only when the high end of the token-ratio band, with the switch penalty on, is still below actual units. In-sample unless `--holdout-days` is given. `--write` saves a policy `route simulate` accepts. Nothing is routed; `schema: tokenscope.route.recommend.v1`. See `docs/routing.md`.

### Changed
- Security: commands TokenScope runs for you (`outcome run`, `eval run`, `compress-experiment run`) no longer inherit `HERMES_YOLO_MODE`, and a suite or arm that sets it is refused, so a Hermes they start still asks for approval (plugin catalog rule 12).
- `plugin.yaml` declares `requires_hermes: ">=1.0.0"` (the README's documented floor), so Hermes refuses an install it cannot run, as the plugin catalog requires.
- README and SECURITY.md now list every behaviour a user should know before installing: the opt-in loopback OTLP receiver, read-only reads of Hermes `state.db` and (on request) Claude Code transcripts, and the commands `outcome run`, `eval run` and `compress-experiment run` execute for you.

## [0.7.0] - 2026-12-13

Phase 2 of [ROADMAP.md](ROADMAP.md): standard plumbing, and the first two Phase 3 items (offline only).

### Added
- `tokenscope counterfactual [--to MODEL ...] [--from MODEL] [--strata KEY] [--quality-target P] [--token-ratio LOW,HIGH] [--json]`: offline estimate of what recorded, outcome-tagged tasks would have cost on another model. Re-prices each task's recorded tokens at the target's multiplier inside a token-volume sensitivity band; the target's quality is only its observed pass rate on its own tasks (Wilson and Newcombe intervals, never assumed); prints cost per verified success as a range, the break-even pass rate, the listed confounds, and optional direct standardisation over an outcome label. A target with no multiplier is unknown, never 1.0; a target with no recorded tasks gives cost only. Read-only; `schema: tokenscope.counterfactual.v1`. See `docs/counterfactual.md`.
- `tokenscope route simulate POLICY.json [--days 14] [--quality-target P] [--no-switch-penalty] [--json]`: offline replay of recorded calls through a JSON routing policy (rules on kind, aux task, profile, model, prompt size, session position; first match wins). Policies naming information only known after the call (output, latency, errors, outcome) are refused. Moved calls are priced at the target's multiplier in a band, with a cache switch penalty on mid-session model changes; unknown usage is left out and counted; quality is not simulated and a `quality gate` reads VERIFIED only against recorded outcomes on each routed-to model. Never routes anything; `schema: tokenscope.route.v1`. See `docs/routing.md`.
- `tokenscope --version` prints `tokenscope X.Y.Z` (installed metadata, falling back to `plugin.yaml` in a Hermes plugin folder) and exits 0 (#46).
- Claude Code source: `tokenscope ingest claude-code [--claude-dir] [--since DAYS] [--dry-run] [--json] [--home]` reads Claude Code transcripts (read-only; one usage row per API response, deduped on `message.id` + `requestId`, `input_tokens` = input + cache read + cache write, NULL when a part is missing) into the `claude-code` agent ledger, idempotent; `tools` and `waste` gain `--source hermes|claude-code|all` and `--claude-dir` and now treat `Read` as a file read and `Bash`/`PowerShell` as terminal command families. Transcripts have no request timing, so latency is unavailable. No prompt, path or command is stored. See `docs/claude-code.md`.
- `tokenscope profile [--days 7] [--session ID] [--profile P] [--top 5] [--json] [--results FILE]`: a profiler-style, read-only report of where an agent's context went: input split into cache reads / cache writes / uncached plus output (calls with unknown usage counted, never summed), top tool/MCP context consumers (estimated re-read tokens), repeated file reads, expensive tool outputs, idle cache rebuilds, inefficient sessions (context > 120K, idle rebuilds, anomalous vs other sessions), weighted units per verified success from the outcome store, and one first fix. `--session` prints a per-call timeline (prompt growth, cache read/write, flagged rebuilds, tool results between calls). `--json` has `schema: tokenscope.profile.v1`; `profile.build()` is pure and takes tool results as a list so further sources can be added. `--source hermes|claude-code|all` and `--claude-dir` add Claude Code transcript tool results (as in `tools`/`waste`); `claude-code` also limits usage to `agent:claude-code`. Exit 3 without a ledger, 2 for an unknown session. See `docs/profile.md`.
- `tokenscope demo --out DIR [--seed 7] [--days 5] [--anchor now|fixed] [--force]`: writes a deterministic, clearly synthetic Hermes home (default + `coder` + `reviewer` ledgers, state.db, outcomes, README) for screenshots, docs and tests. Refuses a non-empty directory; `--force` only replaces a previous demo. See `docs/demo.md`.
- Provider-independent recording: `tokenscope.sdk` (`validate`, `record`, `record_many`, `track`) and `tokenscope record [FILE|-] [--dry-run] [--home]` write `tokenscope.usage.v1` events (one JSON object per LLM call; `input_tokens` is the total prompt including cache reads and writes; unknown keys, free text and inconsistent values rejected; missing = NULL) into `<home>/tokenscope/agents/<agent>/tokenscope/ledger.sqlite3`, idempotent on `event_id`, through the unchanged `requests` table. Usage reports show agents as `agent:<name>`; Hermes-specific views (context, handoff, cachebust, experiments) leave them out; `sources.profile_dirs` gains `agents=`. Exit 0 ok, 1 some rejected, 2 not writable, 3 unreadable. See `docs/sdk.md`.
- `tokenscope eval run SUITE | compare BASE HEAD | list`: regression eval harness. `run` executes a strictly validated JSON task suite (argv commands, optional `check`, timeouts, repeats; no shell, child output discarded), records each attempt in the outcome store (kind `eval`, labels suite/run/task/attempt/config) and writes a manifest under `<home>/tokenscope/eval/` (suite sha256, env keys with value hashes only, exit codes, times). Cost per attempt is the ledger rows inside its time window: an empty window or a row without usage is unknown, never 0 (unless the task declares `"llm": false`). `compare` refuses suites with different hashes (exit 3, `--allow-suite-change`) and reports pass rate (Newcombe 95%), cost per attempt, wall time and TTFC (bootstrap 90%) as regression / improvement / no detectable change / inconclusive; exit 1 on regression, 4 on inconclusive with `--strict`. A measured difference on this machine, not proof of causation. See `docs/eval.md`.
- OpenTelemetry ingest: `tokenscope ingest otlp [FILE|-] [--agent] [--dry-run] [--json]` reads OTLP/JSON traces (GenAI spans as `export` writes them, so export then ingest round-trips) and logs (Claude Code `api_request` / `api_error` events; its uncached `input_tokens` + cache reads + cache writes become the total prompt) from one document or NDJSON through the SDK, from a strict attribute allowlist (no prompt/response text, account or email ids, error messages or cost), idempotent on a hash event id. `tokenscope otlp-receiver` is an opt-in, foreground, loopback-only, JSON-only, POST-only receiver (`/v1/traces`, `/v1/logs`; protobuf and gzip 415, non-loopback Host 403, body cap 413). Protobuf OTLP is not supported. See `docs/otel.md`.

### Fixed
- Performance: `tools`, `waste` and `profile` loaded tool results with a query per session over a table that has no `session_id` index and a slice-and-scan per result (quadratic). They now read assistant rows once, session by session, and walk each session once, so peak memory holds one session instead of all and the identifier scan runs only for results inside the window. On a synthetic 1-year home (56,000 calls, 542 MB `state.db`) `tools` went from 45 s to 7.8 s and from 126 MB to 103 MB peak; results match the old loader on randomised databases (new differential test), except that when two sessions reuse the same tool-call id, a result now resolves to the call in its own session first. `scripts/bench_cli.py` measures wall time and peak memory for any command; figures in `docs/performance.md`.
- Describe `stats`, `status`, `doctor`, `task` and `pilot-check` in `tokenscope --help`.
- Performance: the family of a shell command (`command_family`) is cached per distinct text, and `profile` loads only the ledger columns it reads. On one real 30-day home (median of three warm runs) `waste` went from 3.7 s to 2.7 s, `tools` from 3.6 s to 2.7 s, `profile` from 3.9 s to 2.9 s and 89 MB to 80 MB; peak memory of `waste` and `tools` rose by about 2 MB (the cache). Outputs are identical (differential tests). `docs/performance.md` now lists real-home figures beside the synthetic ones.
- README shows a real `tokenscope profile` run on the synthetic demo home (truncated to fit; `docs/img/demo.svg`, rendered by `scripts/render_terminal_svg.py`).

## [0.6.0] - 2026-12-13

Phase 1 of [ROADMAP.md](ROADMAP.md): measure quality alongside cost.

### Added
- Outcome store: `tokenscope outcome record --id ID --passed|--failed [--score 0..1] [--kind test|exit|review|user|eval] [--label K=V] [--session SID | --start T --end T] [--replace]` appends one validated line to `<home>/tokenscope/outcomes.jsonl` (created private; ids and labels are identifiers, no free text; a duplicate id exits 2 without `--replace`). `tokenscope outcome run [...] -- CMD` runs a command (no shell), records whether it exited 0 over its time window and returns the command's own exit code (127 when not found).
- `tokenscope outcomes` reads the store when no `--results` is given (`--since DAYS` filters it), and reports `weighted_per_quality_point` (weighted units over joined tasks with a score / sum of their scores, with a bootstrap interval), `scored_tasks`, and `small_sample` below 30 joined tasks. JSONL results accept `score`/`kind`/`labels`; promptfoo `score` is read when within [0, 1] (out-of-range scores are counted, not clamped). `--group-by model|profile|kind|label:KEY` gives the same block per group; a task goes to `mixed` when no model/profile carries 80% of its known weighted units, and to `unjoined` (no cost) when it does not join. Cost per accepted change = `--group-by kind`, group `review`. See `docs/outcomes.md`.
- `tokenscope anomalies --seasonal` scores each day against the same weekday over the previous 8 weeks (min 4 values); `--by-project` scores daily weighted units per project against its own baseline (names hashed unless `--include-projects`; calls with no resolvable project counted as unmatched, never scored), with per-project `threshold`/`min_baseline` from an optional, strictly validated `<home>/tokenscope/anomalies.json` (exit 3 when invalid); `--outcomes FILE` adds, per high-flagged day, its pass rate against the baseline days with Wilson intervals and a verdict (`no quality data`, `too few tasks`, `pass rate lower/higher than baseline`, `no detectable change`). The JSON gains an `alerts` list of high flags for cron consumers; `--fail-on-anomaly` also covers project flags. See `docs/anomalies.md`.
- `tokenscope latency [--by model|provider|profile] [--days 7]`: time to first chunk (p50 with a distribution-free 95% interval, p90, p95), output tokens/s, total duration, failed attempts (429/5xx) and weighted units per call, plus TTFC by prompt size and cache state. Calls with a failed attempt under the same request id are reported apart (Hermes stamps `started_at` before its retry loop); calls without timing are counted by reason, never 0. TTFC is network + queueing + prefill on the client, not separable here. See `docs/latency.md`.
- The observer records Hermes' `first_chunk_at` and `finish_reason` from `post_api_request` in a new side table `request_timing`; the `requests` table is unchanged, so a downgrade keeps writing, and the observer sweeps (once per connection) timing rows an older release's pruning left behind.

### Fixed
- `whatif` no longer sums unknown usage as zero. Calls without reported usage are left out of the baseline and counted
  (`left_out`), a main session with any such call is left out of the replay whole (an unknown call made the session's
  base prompt 0), and a profile with no call left shows `unknown` (`null`) instead of `0` / `+0.0%`.
- The pinned digest metrics (`scripts/tokenscope_digest.py`) count a day with no calls as 0 only when the ledger covers
  it; days before the ledger's first row are unknown (`null`, counted in `uncovered_days`) and left out of
  `daily_min`/`daily_max`. With no ledger, `weighted` is `null`, not 0. The baseline diff averages over covered days
  only and gives no `change_pct` when either side has uncovered days.

## [0.5.0] - 2026-12-12

### Added
- `tokenscope budgets suggest` proposes a `budgets.json` for `tokenscope check` from your own history: per rule, the `--percentile` (default 95) of the observed rolling periods over `--days` (default 28) times `--headroom` (default 1.2), rounded up to 2 significant figures, computed with the same helpers `check` uses. Periods before the ledger's first row are excluded, periods with unknown usage are excluded and counted, a rule with fewer than 7 covered periods (2 weeks for the weekly rule) or an observed value of 0 gets no suggestion, and `max_context_pct` is never suggested. It only prints unless `--write`, which creates `<home>/tokenscope/budgets.json` and refuses to overwrite without `--force` (exit 2). `tokenscope budgets show` prints the effective file and its validation result (exit 3 when missing or invalid).
- `tokenscope anomalies` (`--days`, `--threshold`, `--min-baseline`, `--recent-days`, `--local`, `--json`, `--profile`, `--home`, `--multipliers`; read-only): flags days (weighted units, calls, cache-read share) and recent sessions (weighted units, peak prompt and calls on a log scale; cache-rebuild rate per call) that are unusual compared with your recent baseline, by a robust modified z-score (median/MAD, mean-deviation fallback; no score for a flat baseline or fewer than `--min-baseline` values). Days with unknown-usage calls are left out of weighted scores and listed; days before the ledger's first row are ignored. `--fail-on-anomaly` exits 1 on any high anomaly (for cron). Descriptive only, not causal. Dashboard API: `/anomalies`. See `docs/anomalies.md`.
- `tokenscope report --out FILE` (or `--stdout`): one self-contained HTML report of the ledger with a daily SVG chart, models, top sessions and a projects summary (`--days`, `--profile`, `--home`, `--multipliers`, `--force`). No JavaScript, no external requests, strict CSP, every name escaped. Days before the ledger starts are drawn hatched as unknown, never as zero; unknown usage is shown as `unknown` with the rows left out counted. Session ids are 8-character hashes unless `--include-session-ids`; project names are hidden unless `--include-projects`. Exit 3 when there is no ledger. See `docs/report.md`.

### Fixed
- Unknown usage is no longer summed as zero in `projects` (per project and delegation tree), `windows` (5h and
  weekly totals), the `today`/`week` digest (model, profile and project shares) and the pinned digest metrics. Calls
  whose usage is unknown are left out and counted (`unknown_usage_rows` / `unknown_usage_calls`); a project or tree
  with no known call shows `weighted: null`, and the digest gives no change figure when either period has such calls.
- `windows` (and the `today`/`week` digest and dashboard window cards) show a window whose calls all have unknown usage
  as `unknown` (`used: null`, percentages `"unknown"`) instead of 0; a mixed window keeps its known total, flagged
  `lower_bound: true` and printed as `at least N` (its percentages as `at least N%`); `peak_in_data` is `null` when the
  loaded data has no known call. The digest's `weighted`, a day's value, a profile's value and
  `prev_weighted` are `null` when every call in them has unknown usage, and such days are left out of `daily_min`/`daily_max`.
- `budgets suggest`: a period containing any unknown-usage row is excluded and counted (no partial sums), an empty covered
  period counts as 0 instead of unknown, and the percentile rank is computed exactly (float rounding could pick the next rank).
  `budgets show` reports `valid: null` for a missing file and invalid for one that configures no rule, as `check` does.
- `report`: the KPIs, models and sessions cover the same UTC calendar days as the chart and table (not a rolling
  `days * 24h`); the CSP also sets `base-uri 'none'` and `form-action 'none'`. `anomalies`: the ledger's first (partial)
  day is neither part of any baseline nor scored (`excluded.partial_start_day`), and the header says `no covered days` when there are none. The dashboard
  recommendations' `home_folder` share uses known-usage sessions only.

## [0.4.0] - 2026-12-12

### Added
- `tokenscope models`, `sessions` and `trend` (`--days N`, `--json`, `--profile`, `--home`, `--multipliers`; read-only): per-model calls, tokens, cache-read share, weighted share and p50/p95 latency; top sessions by weighted units (`--top`, `--tree` groups delegated children; 8-char session ids only); daily buckets with a sparkline and last-7-days vs previous-7 change (days before the ledger's first row are unknown, not zero, and block the change figure; at most 366 days) (`--local` for local-time days; the sparkline falls back to ASCII when stdout cannot encode it). A row's weighted units are known only when its input and output tokens are; other rows are left out and counted, never added as zero. Dashboard API: `/models`, `/sessions`, `/trend`.
- `tokenscope export --format csv|jsonl|otlp-json`: offline export of ledger rows, with ids hashed unless `--include-session-ids`. CSV cells starting with `= + - @` or a tab/CR get a leading `'` (spreadsheet formulas); `--out` is written through a private temp file and never overwrites without `--force`; stdout is always UTF-8. The OTLP/JSON output is one GenAI span per call using `gen_ai.usage.*` (including cache read and write), pinned to semantic-conventions-genai v0.1.0 (Development status). See `docs/export.md`.
- `tokenscope check`: budget gate for CI and cron. Limits on weighted units per 5 h / day / week (optionally per route), context percent, cache rebuilds per day and waste tokens per day, from flags and/or a read-only `budgets.json`. Each rule is ok, breach or unknown; exit 0 ok, 1 breach, 3 config error (including an empty route or no rule to evaluate), 4 unknown with `--strict` (2 stays the argument-parser usage error). Calls with unknown usage are never counted as 0 (all unknown = rule unknown; mixed = evaluated on the known calls and said so), the context rule is unknown when the latest main call is older than `--context-max-age-hours` (default 24), and a day with any call lacking `cache_write_tokens` is unknown for the rebuild rule unless the known calls already breach.
- `tokenscope outcomes`: ingest pass/fail from JSONL, JUnit XML or promptfoo JSON and join it to the ledger by session (including delegated children) or time window. Reports weighted cost per verified success (undefined with zero joined successes) with a bootstrap interval, a Wilson interval for the pass rate, unjoined tasks, and an optional paired `--baseline` comparison. A task whose calls all lack usage is unjoined (`usage not reported`), tasks with some unknown calls are counted (`partially_unknown`), and tasks sharing calls are counted (`overlapping_tasks`) while each call counts once in the total. JUnit ids are `classname.name`. See `docs/outcomes.md`.

## [0.3.0] - 2026-12-12

### Added
- Cache-bust diagnosis, opt-in and off by default: run `hermes tokenscope cachebust on`, restart Hermes, and `hermes tokenscope cachebust [--json]` (or `/api/plugins/tokenscope/cachebust`) names what made each prompt-cache rebuild: `system_prompt`, `tool_set`, `history_rewrite`, `idle_ttl` or `unknown`, with the added and removed tool names. Only keyed hashes are stored, never text. `cachebust status` shows whether the hook is running; `cachebust off` deletes the key and every stored hash, and a running Hermes stops within 5 s. The hook adds about 3-12 ms per model call, which is why it is off by default; `docs/cache-bust.md` has the measurements and the full contract.
- Release automation: pushing a `vX.Y.Z` tag checks that the tag, versions and changelog agree, runs the tests, builds, attests and publishes the GitHub release. See CONTRIBUTING.md, "Releasing".

### Changed
- The ledger gains a `cache_fingerprints` table, added in place on first start, even when the ledger is at its disk budget. Downgrading to 0.2.1 is safe: it reads and writes the upgraded ledger, but it does not expire stored hashes, so run `hermes tokenscope cachebust off` before downgrading if you turned diagnosis on.

### Security
- Releases carry the signed build provenance as `tokenscope-<version>.sigstore.json` next to `SHA256SUMS`; SECURITY.md, "Verifying a release", shows how to check a download.
- Every CI and release install is hash-locked, every GitHub Action is pinned to a commit, and OpenSSF Scorecard runs weekly (score badge in the README).

### Fixed
- CI: a storage test that failed on slow macOS runners, and lint findings.

## [0.2.1] - 2026-12-11

### Fixed
- Writer contention is no longer reported as an error when nothing was lost. When another process held a profile ledger's write lock (a gateway beside a CLI, or the previous plugin instance during a reload), the observer counted `write_errors` and `maintenance_errors` and logged "ledger busy; metadata may be lost", although every row was still saved. On the author's machine that came to 64 `write_errors` and 288 `maintenance_errors` across 25 profile ledgers, with 0 rows dropped. Now a busy counters-only flush is retried later, a busy housekeeping pass is counted as `maintenance_deferred`, and `write_errors` is counted for a busy ledger only when a row is actually dropped. This closes pilot incident 1, the hot-reload race: reloads already close the old observer through `on_unload`, and the shared ledger deduplicates by event ID.
- An idle observer now runs housekeeping once a minute instead of every second, so it no longer takes the shared write lock every second. Housekeeping still runs every second while rows are arriving, expired rows remain, or a reader keeps a large WAL (over an eighth of the disk budget) from being truncated; a small WAL pinned by an open dashboard no longer keeps the fast cadence. While idle, an expired row can be pruned up to a minute late.
- At shutdown, the observer now waits up to 2 seconds (always within the `close()` timeout) for another writer to release the lock, so its health counters, including `dropped`, are saved. Without this, a hot-reload overlap could discard them silently. If the lock is still held, it logs "health counters not saved". Shutdown never starts a write that its slowest recent busy write says would end past the deadline, and runs housekeeping only with time to spare, so `close()` stays within its timeout on a slow host. A GitHub macOS runner had exceeded it.

### Added
- Upgrade tests (`tests/test_upgrade.py`) freeze every ledger schema that has shipped (the 2026-12-01 baseline and the retention schema used through 0.2.0). They check that the current observer and readers keep every row, health counter and task binding, and that baseline rows get one full retention window from the upgrade.
- README: what `hermes plugins update` keeps, and how to move a copied or pinned install onto a tracked one.

## [0.2.0] - 2026-12-11

First public, self-installable release.

### Added
- One-command install: the repository root is now the Hermes plugin, so `hermes plugins install bdaly3412/tokenscope --enable` works directly.
- `hermes tokenscope <command>`: the reporting CLI is registered with Hermes, so no separate Python install is needed.
- `tokenscope alert on|off|status`, with `--auto-file on|off` and `--cap/--soon/--now` to fit your model's context window. It writes only `alert-settings.json`.
- The dashboard, desktop tab and `context` command read the same configurable meter cap.
- Opt-out marker: an empty `profiles/<name>/tokenscope/exclude` file leaves that profile out of every report.
- A clear message when no ledger exists yet, instead of empty reports.
- CI on Linux, macOS and Windows; `SECURITY.md`, `CONTRIBUTING.md` and `docs/evidence.md`.

### Changed
- Hermes home discovery is cross-platform: `TOKENSCOPE_HOME`, then `HERMES_HOME` (a profile home maps back to the root), then `%LOCALAPPDATA%/hermes`, then `~/.hermes`.
- The alert's safety-net auto file is **off by default**, so nothing is written into your repositories unless you opt in.
- The offline experiment library moved from `lab/` to `tokenscope/lab/`.
- `plugin.yaml` declares only the hooks the plugin registers.
- Minimum Python is now 3.11, matching Hermes v1.0 (3.10 lacked the SQLite error codes the busy-retry uses).
- README rewritten: a diagram, quick start, and setup for Hermes, Claude Code, Codex and other agents.

### Removed
- The hard-coded exclusion of one developer's pilot profile (replaced by the opt-out marker).

## [0.1.0] - 2026-12-04

- Observe-only ledger, reporting CLI, dashboard tab, desktop tab and context alert, validated in a three-day live pilot (2,214 of 2,214 calls captured). Manual-copy install only.

[Unreleased]: https://github.com/bdaly3412/tokenscope/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.10.0
[0.9.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.9.0
[0.8.1]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.8.1
[0.8.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.8.0
[0.7.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.7.0
[0.6.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.6.0
[0.5.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.5.0
[0.4.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.4.0
[0.3.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.3.0
[0.2.1]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.2.1
[0.2.0]: https://github.com/bdaly3412/tokenscope/releases/tag/v0.2.0
[0.1.0]: https://github.com/bdaly3412/tokenscope/commits/main
