# Anomalies

`tokenscope anomalies` lists days and sessions whose usage is **unusual compared with your recent baseline**. It is
offline and read-only, and weighted units are a proxy, not billing. It is descriptive only: a flag says a value is far
from what you usually do, never why, and never that anything was wasted or what it cost.

```text
tokenscope anomalies [--days 28] [--threshold 3.5] [--min-baseline 7] [--recent-days 7] [--local]
                     [--profile P ...] [--home H] [--multipliers JSON] [--json] [--fail-on-anomaly]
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

## Unknown is not zero

- A day or session with any call lacking input or output tokens has no weighted value. It is left out of the weighted
  baseline and listed under `excluded.unknown_usage`; its call count still counts.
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
- Sessions that began before the window are scored on the part inside it.
