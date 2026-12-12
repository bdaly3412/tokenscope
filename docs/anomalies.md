# Anomalies

`tokenscope anomalies` lists days and sessions whose usage is **unusual compared with your recent baseline**. It is
offline and read-only, and weighted units are a proxy, not billing. It is descriptive only: a flag says a value is far
from what you usually do, never why, and never that anything was wasted or what it cost.

```text
tokenscope anomalies [--days 28] [--threshold 3.5] [--min-baseline 7] [--recent-days 7] [--local]
                     [--profile P ...] [--home H] [--multipliers JSON] [--json] [--fail-on-anomaly]
                     [--seasonal] [--by-project [--include-projects]] [--outcomes FILE ...]
```

## Method

Score = `0.6745 * (x - median) / MAD` (Iglewicz-Hoaglin modified z), where median and MAD (median absolute deviation)
come from the baseline. If MAD is 0 the divisor falls back to `1.2533 * mean absolute deviation` about the median; if
that is 0 as well the baseline is flat and **no score** is given. A value is flagged when `|score| >= --threshold`
(default 3.5); positive is `high`, negative `low`.

- **Days**: for each covered UTC day (`--local`: local day) in the last `--days` (default 28, ending yesterday; today is
  partial and not scored), weighted units, call count and cache-read share are each compared with the previous 28
  calendar days that the ledger covers (the ledger's first, partial day is neither baseline nor scored; JSON `excluded.partial_start_day`). Fewer than `--min-baseline` (default 7) baseline values: `not enough history`, no score.
- **Sessions**: sessions with a call in the last `--recent-days` (default 7) are compared with every session that
  started in the window (8-character ids, as in `sessions`) on weighted units, peak prompt tokens and call count; only
  `high` outliers are listed. Session usage is heavy-tailed (it spans orders of magnitude), so these three are scored
  on a `log1p` scale; values and medians are still shown in raw units. On the raw scale a 3.5 threshold flagged about
  one session in six on a real ledger, nearly all of them merely long.
- **Cache rebuild storms**: a session's rebuild *rate* (cache rebuilds, i.e. cache writes of 30,000+ tokens, per call)
  is compared with the rates of sessions in the window that have at least 10 calls. It is flagged only when it also has
  at least 3 rebuilds. A raw rebuild count mostly tracks session length, so it is not used.

## Seasonal baseline (`--seasonal`)

A day's baseline is the **same weekday** over the previous 8 weeks (covered, non-partial days with a known value only),
so a quiet weekend is compared with other weekends. The default minimum is 4 values (`--min-baseline` overrides). JSON
`method` and `window.baseline` (`seasonal` or `rolling`) say which ran; `window.baseline_days` is 56. Sessions are
unchanged. The CLI loads `--days + 58` days of history.

## Per project (`--by-project`)

Daily weighted units per project, each project against its own baseline (rolling or seasonal). A call's project is its
session's project, resolved from `state.db` exactly as in `projects`. Calls whose session is not in any `state.db` are
**unmatched**: counted (`unmatched: {rows, sessions}`), never scored. A project's days before its first call are not
covered for it, and its first day is partial and not scored. JSON `projects: [{project, threshold, min_baseline,
days_scored, unknown_usage_days, days: [flagged days only]}]`. Project names are shown as 8-character hashes unless
`--include-projects` (text and JSON alike).

Optional read-only `<home>/tokenscope/anomalies.json`:

```json
{"threshold": 3.5, "min_baseline": 7, "projects": {"myrepo": {"threshold": 5.0, "min_baseline": 10}}}
```

Precedence: a project's own entry, then the `--threshold`/`--min-baseline` flags, then the file's top-level values, then
the defaults. Unknown keys, non-numbers, non-finite or negative numbers, `threshold` <= 0 and a non-integer or < 1
`min_baseline` are rejected: exit 3 with the reason on stderr (as for `budgets.json`).

## Quality view (`--outcomes FILE`, repeatable)

Result files as for `tokenscope outcomes` (jsonl, junit, promptfoo), joined to ledger calls the same way. Each joined
task belongs to the day of its earliest joined call. Every day flagged **high** gets `quality`:
`{tasks, passed, pass_rate, wilson95, baseline: {same fields, baseline days pooled}, verdict}` and one text line.
Verdict: `no quality data` (0 tasks that day); `too few tasks` (under 5 on either side); `pass rate lower than baseline`
/ `pass rate higher than baseline` (Wilson 95% intervals do not overlap); `no detectable change` (they overlap). It
never says quality held: an overlap is absence of evidence, with the sample sizes shown. JSON `outcomes`: tasks loaded,
joined, unjoined (unjoined tasks are not counted). Association, not cause.

## Alerting

JSON `alerts`: `[{scope: day|session|project, key, metric, value, baseline_median, score}]`, **high** flags only, in
the order days, sessions, projects (project key `<project>@<day>`). `--fail-on-anomaly` exits 1 when any high flag
exists, projects included. TokenScope sends nothing; a cron recipe:

```sh
# crontab: every morning, mail/POST only when something is flagged
0 7 * * * tokenscope anomalies --seasonal --by-project --json > /tmp/ts.json || \
  jq -c '.alerts[]' /tmp/ts.json | curl -s -X POST --data-binary @- https://example.invalid/hook
```

(`||` fires on exit 1; a config error exits 3, so check `$?` if you need to tell them apart.)

## Unknown is not zero

- A day or session with any call lacking input or output tokens has no weighted value. It is left out of the weighted
  baseline and listed under `excluded.unknown_usage`; its call count still counts.
- In every mode, days before a project's or the ledger's first row are unknown, not 0, and quality needs tasks: no
  tasks that day is `no quality data`, never a pass rate.
- Days before the ledger's first row are not covered: they are not baseline, not candidates, and are listed under
  `excluded.uncovered`.

## Output and exit codes

`--json`: `{label, method, threshold, min_baseline, window, days:[{day, metrics:{name:{value, baseline_median,
baseline_days, score, direction, flagged, reason}}}], sessions:[flagged only], excluded:{uncovered,
unknown_usage:{days, sessions}}, summary, notes}`. `reason` says why a value has no score.

Exit 0 always for the report. `--fail-on-anomaly` exits 1 when any **high** anomaly is flagged (for cron); low
anomalies and unscored values never fail it.

Dashboard: read-only `GET /anomalies?days` (see [dashboard-v2-api.md](dashboard-v2-api.md)).

## Limits

- Needs history: a new ledger or a rarely used profile gives mostly `not enough history`.
- A usage change you made on purpose (a bigger project, a new model) is flagged like any other; the score has no notion of cause.
- Cache-read share covers only calls that reported cache fields.
- Seasonal needs about 8 weeks of history; with less, most days say `not enough history`.
- Project resolution needs `state.db`; without it every call is unmatched and `--by-project` scores nothing.
- Quality joins use the loaded history window; a session whose calls are all older is unjoined. Tasks join by their
  known-usage calls only.
- Sessions that began before the window are scored on the part inside it.
