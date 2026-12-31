# Anomalies

`tokenscope anomalies` lists days and sessions whose usage is **unusual compared with your recent baseline**. It is
offline and read-only, and weighted units are a proxy, not billing. It is descriptive only: a flag says a value is far
from what you usually do, never why, and never that anything was wasted or what it cost.

```text
tokenscope anomalies [--days 28] [--threshold 3.5] [--min-baseline 7] [--recent-days 7] [--local]
                     [--profile P ...] [--home H] [--multipliers JSON] [--json] [--fail-on-anomaly [--strict]]
                     [--seasonal] [--by-project [--include-projects]] [--outcomes FILE ...]
```

## Method

Score = `0.6745 * (x - median) / MAD` (Iglewicz-Hoaglin modified z), where median and MAD (median absolute deviation)
come from the baseline. If MAD is 0 the divisor falls back to `1.2533 * mean absolute deviation` about the median; if
that is 0 as well the baseline is flat and **no score** is given. A value is flagged when `|score| >= --threshold`
(default 3.5); positive is `high`, negative `low`.

- **Days**: for each covered UTC day (`--local`: local day) in the last `--days` (default 28, ending yesterday; today is
  partial and not scored), weighted units, call count and cache-read share are each compared with the previous 28
  calendar days that are recorded (the first, partial day of the record is neither baseline nor scored; JSON `excluded.partial_start_day`). Fewer than `--min-baseline` (default 7) baseline values: `not enough history`, no score.
  A day is compared only with days that every profile active on it was already recorded for: JSON `days[].uncovered_profiles`
  names a profile whose start shortened the baseline, `days[].silent_profiles` one that the baseline has and the day does not.
  At the default retention most of these days come [from the daily history](#days-whose-calls-have-expired).
- **Sessions**: sessions with a call in the last `--recent-days` (default 7) are compared with every session that
  started in the window (8-character ids, as in `sessions`) on weighted units, peak prompt tokens and call count; only
  `high` outliers are listed. Session usage is heavy-tailed (it spans orders of magnitude), so these three are scored
  on a `log1p` scale; values and medians are still shown in raw units. On the raw scale a 3.5 threshold flagged about
  one session in six on a real ledger, nearly all of them merely long.
- **Cache rebuild storms**: a session's rebuild *rate* (cache rebuilds, i.e. cache writes of 30,000+ tokens, per call)
  is compared with the rates of sessions in the window that have at least 10 calls. It is flagged only when it also has
  at least 3 rebuilds. A raw rebuild count mostly tracks session length, so it is not used.

## What was judged and what was not

The report starts with one line for each kind: days, sessions and, with `--by-project`, project days. It says how many were
judged, how many of those are unusual, and how many could not be judged and why. Nothing is said to be usual that was not judged:

```text
days: no day could be judged: 6 not enough history (needs 7 earlier days), 21 not recorded, 1 only partly recorded
sessions: none of the 28 sessions judged is unusual compared with your recent baseline
```

A day, session or project day is judged when at least one of its metrics is. A metric is judged when it has a score. Without a
score it is judged only against a baseline of about zero, where a small value does not matter, or against a flat baseline that it
is equal to. If calls could be judged but weighted units on no day at all, the line says that first, and the number is unknown.

JSON `judged`: `{days, sessions, project_days}`, each `{of, judged, unusual, not_judged: {reason: count}, partly: {metric: how many
of the judged ones lack it}, said}`. `unusual`, `summary.days_flagged` and `summary.sessions_flagged` are `null`, not 0, when
nothing could be judged. `judged.days.last_day_not_judged` says why yesterday was not judged, and is `null` when it was.
`summary.sessions_unscored` counts sessions without a score. It is not the number that could not be judged: sessions that are all
alike equal their flat baseline, so they are judged and none has a score.
The dashboard shows the same lines, and its `assessment` follows `judged`. `optimise` and the MCP server, whose rule R08 looks for unusual use, name what was
not checked (`coverage.not_judged`).

## Days whose calls have expired

Hermes and the SDK keep calls for 7 days. A day needs 7 whole days before it, so the stored calls alone never judge a day. The
[daily history](history.md) keeps the sums of each day for longer. Days whose calls have expired are taken from it: weighted units,
calls and cache-read share of a day come out the same from its sums as from its calls. JSON `window.daily_history` names those days
for each profile. After the first whole week of recording, one more day can be judged each day.

- A day is taken only as a whole and only if it is wholly recorded. Going back in time, the first day that is not ends the record of that
  profile, and no earlier day is used. `window.daily_history_ends` and the text say which day and why.
- **Sessions** are compared with the sessions whose calls are stored. A day's sums hold no largest prompt and no cache rebuild of a
  session, so it cannot be compared on them.
- **Project days** use the stored calls only. The daily history is not used for them yet.
- **`--local`** uses the stored calls. The days of the history are UTC days, and a local day is part of two of them.
- **Outcomes** (`--outcomes`) are placed on a day by their calls, so the pass rate of a flagged day is compared with the days whose
  calls are stored. A task whose early calls were, or may have been, deleted cannot be placed: the verdict reads `record incomplete`
  unless it holds wherever the task began. JSON `outcomes.tasks_with_deleted_calls` counts them.

To have all of this judged on more than a week, keep the calls longer (`TOKENSCOPE_RETENTION_SECONDS`).

## Seasonal baseline (`--seasonal`)

A day's baseline is the **same weekday** over the previous 8 weeks (covered, non-partial days with a known value only),
so a quiet weekend is compared with other weekends. The default minimum is 4 values (`--min-baseline` overrides). JSON
`method` and `window.baseline` (`seasonal` or `rolling`) say which ran; `window.baseline_days` is 56. Sessions are
unchanged. The CLI loads `--days + 58` days of history.

## Per project (`--by-project`)

Daily weighted units per project, each project against its own baseline (rolling or seasonal). A call's project is its
session's project, [found](projects.md) exactly as in `projects`. Calls without a recorded project are
**unmatched**: counted (`unmatched: {rows, sessions}`), never scored. A project's days before its first call are not
covered for it, and its first day is partial and not scored. JSON `projects: [{project, threshold, min_baseline,
active_baseline_days, idle_days, days_scored, unknown_usage_days, days: [flagged days only]}]`. Project names are shown as
the first 8 characters of their identifier unless `--include-projects` (text and JSON alike), or as `project 1`, `project 2` while the home has
no [key](projects.md#the-key). In `anomalies.json`, name a project as `projects` prints it.

Projects are often sparse (used one day in seven), and a baseline full of zeros would flag every active day. So a
project's zero days are **idle**: counted (`idle_days`), not scored, and not part of the baseline. A day is scored only
against the project's *active* (non-zero) baseline days, and only when there are at least `min_baseline` of them
(`active_baseline_days`, as of the last scored day); otherwise it is `not enough active history` and never flagged. A
weekly project therefore needs `--min-baseline` of 4 or less with the 28-day rolling baseline.

**Hashed names are pseudonymous, not anonymous.** The 8 hex characters come from a hash made with this home's
[key](projects.md#the-key) and are the same in every report of that home: two reports can be linked by them, and someone who has
the key can check a guess. Do not publish hashed output where that matters.

Optional read-only `<home>/tokenscope/anomalies.json`:

```json
{"threshold": 3.5, "min_baseline": 7, "projects": {"myrepo": {"threshold": 5.0, "min_baseline": 10}}}
```

Precedence: a project's own entry, then the `--threshold`/`--min-baseline` flags, then the file's top-level values, then
the defaults. Unknown keys, non-numbers, non-finite or negative numbers, `threshold` <= 0 and a non-integer or < 1
`min_baseline` are rejected: exit 3 with the file path and reason on stderr (as for `budgets.json`). A file over 1 MiB or
JSON nested too deeply to parse is also exit 3 (`--outcomes` files likewise), never exit 1.

The dashboard `/anomalies` endpoint does **not** read `anomalies.json` and has none of `--threshold`, `--min-baseline`,
`--seasonal`, `--by-project` or `--outcomes`: it always runs the default rolling baseline, threshold 3.5, whole-ledger
days and sessions only. With a file (or those flags) in use, the dashboard and the CLI can disagree.

## Quality view (`--outcomes FILE`, repeatable)

Result files as for `tokenscope outcomes` (jsonl, junit, promptfoo), joined to ledger calls the same way. Each joined
task belongs to the day of its earliest joined call. Every day flagged **high** gets `quality`:
`{tasks, passed, pass_rate, wilson95, baseline: {same fields, baseline days pooled}, verdict}` and one text line.
Verdict: `no quality data` (0 tasks that day); `too few tasks` (under 5 on either side); otherwise a Newcombe hybrid
score 95% interval for the **difference in pass rates** (day minus baseline) is built from the Wilson interval of each
side: `pass rate lower than baseline` if the whole interval is below 0, `pass rate higher than baseline` if it is above
0, else `no detectable change`. JSON adds `difference` and `difference_ci95: [low, high]`. (Requiring the two Wilson
intervals not to overlap would be a much stricter, roughly 99%, test, so it is not used.) It never says quality held:
`no detectable change` is absence of evidence, with the sample sizes shown. JSON `outcomes`: tasks loaded, joined,
unjoined (unjoined tasks are not counted). Association, not cause.
If a ledger cannot be read, no day, session or project is flagged and `days_flagged` and `sessions_flagged` are `null`: its
calls belong in every baseline. The reason is `a ledger could not be read`. Leave it out with `--profile` to judge the rest alone;
quality verdicts are then still `record incomplete`, because its calls can move a task to another day or remove it.
Lost calls, session ids or links can also move a task. `unplaced_tasks` counts the tasks that may have begun on another
day; a verdict is given only if it holds wherever they belong, without a difference, and is `record incomplete` otherwise.

Sessions work the same way: `calls_without_a_session` counts calls without a session id (auxiliary calls, which routinely
have none, are left out), and a session is flagged only if
it stays unusual wherever they belong. With `--by-project`, calls without a project are set against project-day flags.
The reason is then `too uncertain: calls without a session or project`.

## Alerting

JSON `alerts`: `[{scope: day|session|project, key, metric, value, baseline_median, score}]`, **high** flags only, in
the order days, sessions, projects (project key `<project>@<day>`). `--fail-on-anomaly` exits 1 when any high flag
exists, projects included. TokenScope sends nothing itself. A script for cron:

```sh
#!/bin/sh
# crontab: 0 7 * * * /path/to/this-script
umask 077
export LC_ALL=C  # one sort order for sort and comm
seen=$HOME/.tokenscope-alerts
touch "$seen" || exit 3
out=$(mktemp) || exit 3
trap 'rm -f "$out" "$out.now" "$out.new"' EXIT
tokenscope anomalies --fail-on-anomaly --strict --json > "$out"
code=$?
[ "$code" -eq 1 ] || exit "$code"
jq -c '.alerts[] | {scope, key, metric}' "$out" | sort -u > "$out.now"
comm -13 "$seen" "$out.now" > "$out.new"
if [ -s "$out.new" ]; then
  curl -sf -X POST --data-binary "@$out.new" https://example.invalid/hook || exit 1
fi
cp "$out.now" "$seen"
exit 1
```

A flagged day or session stays in the window for up to 28 days, and the command exits 1 for as long. The script therefore remembers
what it sent and sends only what is new; if sending fails, it tries again the next time.

Without `--fail-on-anomaly` the command always exits 0. The script sends something on exit 1 only: exit 3 is a config error and
exit 4 means that part of the answer is missing. Both say why on stderr, which cron mails.

Exit 0 means that nothing high was found in what could be judged. To be told when that says nothing about yesterday, add `--strict`:
it exits 4, and says why on stderr, when nothing high was found and one of these is true:

- no day could be judged, or the weighted units or calls of yesterday could not;
- there were sessions, or with `--by-project` project days, and none could be judged.

Without `--strict` what could not be judged does not change the exit code.

## Unknown is not zero

- A day or session with any call lacking input or output tokens has no weighted value. It is left out of the weighted
  baseline and listed under `excluded.unknown_usage`; its call count still counts.
- In every mode, days before a project's first call or the start of the record are unknown, not 0, and quality needs tasks: no
  tasks that day is `no quality data`, never a pass rate.
- Days that are neither in the ledger nor in the daily history are not covered: they are not baseline, not candidates, and are listed under
  `excluded.uncovered`.

## Output and exit codes

`--json`: `{label, method, threshold, min_baseline, window, days:[{day, metrics:{name:{value, baseline_median,
baseline_days, score, direction, flagged, reason}}}], sessions:[flagged only], excluded:{uncovered,
unknown_usage:{days, sessions}}, judged, summary, notes}`. Each day also has `judged`. `reason` says why a value has no score.

Exit 0 always for the report. `--fail-on-anomaly` exits 1 when any **high** anomaly is flagged (for cron) and 4 when nothing high was found but a ledger could not be read, or the newest usage of an agent [is missing](commands.md#automatic-update) (`not_up_to_date`; it [waits up to 60 seconds](commands.md#how-long-a-command-waits) for it); low
anomalies never fail it, and values that could not be judged only with `--strict` (exit 4, [above](#alerting)).

Dashboard: read-only `GET /anomalies?days` (see [dashboard-v2-api.md](dashboard-v2-api.md)).

## Limits

- Needs history: in the first week of recording no day can be judged, and a rarely used project gives mostly `not enough active history`.
- A usage change you made on purpose (a bigger project, a new model) is flagged like any other; the score has no notion of cause.
- Cache-read share covers only calls that reported cache fields.
- Seasonal needs about 8 weeks of history; with less, most days say `not enough history`.
- `--by-project` needs a [recorded project](projects.md): calls without one are unmatched and not scored.
- Quality joins use the loaded history window; a session whose calls are all older is unjoined. Tasks join by their
  known-usage calls only.
- Sessions that began before the window are scored on the part inside it.
