# Dashboard redesign: directions, choice and build plan

[Design standard](../DESIGN.md) · [How the page works today](dashboard-standalone.md) · issue #203

Status, 2026-12-31: the direction is chosen and `DESIGN.md` is rewritten for it. **The page itself has not changed yet.** The build order is at the end.

## What was wrong

Seen on the page as shipped, with 14 days of demo data at 1440 and 390px:

- **Nothing leads.** Seven bordered panels of the same weight under six headings of the same size. The largest number has no trend or comparison beside it.
- **One chart carries the page, and it does not answer much.** Daily bars have one colour, so they show how much but not who. Agents are in a separate panel without time, the cache in a third at the bottom, on a 0 to 100% axis where 14 days look like one flat line.
- **Prompt growth is hard to read.** The two session charts show black bars with thin orange tips, unevenly spaced because 47 of 65 calls are drawn. The sample can leave out the calls that matter: session `c74c6601` had three cache rebuilds and none of them was in it.
- **Small monospace text does most of the work**, in notes, labels, legends and values alike.
- **Space is spent on empty panels**, because panels in a row are stretched to equal height. On a wide window the context meter shrinks to nothing next to its own label.

## Four references

These notes come from published product documentation and design articles. No live product screens were opened for them, so nothing here is a claim about exact measurements or colours.

| Reference | What it does well | What we take | What we leave |
|---|---|---|---|
| **Vercel**, [Observability overview](https://vercel.com/changelog/overview-page-in-observability) | One page brings the key metrics of several products together, and each metric is the way into its own detail. | Few leading figures, then a path from each to its evidence. A quiet ink-on-white interface where the data has the colour. | A dashboard per product. We have one subject, so detail stays on the page. |
| **Linear**, [Insights](https://linear.app/docs/insights), [dashboards](https://linear.app/now/dashboards-best-practices) and [design refresh](https://linear.app/now/behind-the-latest-design-refresh) | A scatter plot of single issues, where a point leads to the issue and to its row in the table. Navigation was dimmed and borders were reduced so the work area leads. Key numbers are paired with a simple trend. | Sessions as dots that open their detail. Fewer borders, a header that recedes, rows in place of cards. | Configurable measures and slices. |
| **PostHog**, [web analytics](https://posthog.com/docs/web-analytics/dashboard) and [trends](https://posthog.com/docs/product-analytics/trends/charts) | Every headline figure stands beside the previous period. A click on a row filters the whole dashboard. A dotted line marks a period that is still being collected. | Comparison next to the total. The legend is the table of totals and the filter. Today is marked as still running. | A builder for charts. |
| **Grafana**, [time series](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/time-series/) and [dashboard troubleshooting](https://grafana.com/docs/grafana/latest/visualizations/dashboards/troubleshoot-dashboards/) | Panels over one time range can share a crosshair. Joining points across a gap is a deliberate setting, and its documentation says that connected lines can deceive. | One time axis for several measures, one selection through all of them. Gaps stay gaps, limits are drawn as lines. | A wall of panels, and a second y axis. |

## Three directions

All three were built as self-contained pages with the numbers of `tokenscope demo --days 30`, read through the dashboard's own data functions for 14 days, and looked at in light and dark at 1440 and 390px.

![Three mock-ups side by side: a written report, a shared timeline with a day panel, and a list of sessions](img/dashboard-directions.png)

*Left to right: Briefing, Timeline, Sessions. Demo data.*

| | Briefing | **Timeline (chosen)** | Sessions |
|---|---|---|---|
| Idea | A written report. Each section is a sentence and one chart that proves it. | One time axis for usage, cache and sessions, with the chosen day read out beside it. | A dense list of sessions by day, filters on the left, the open session on the right. |
| Answers first | What happened, in words. | When it happened, who did it and what it did to the cache. | Which session it was. |
| Best for | Someone who looks once a week, or shares a summary. | Someone who comes back to see what changed. | Someone who already knows they are looking for one session. |
| Weak at | Exploring: there is nothing to select. The sentences need many rules to stay true when data is missing. | It asks for a little reading at first, and three lanes are tall on a phone. | The overall picture: usage becomes the header of a list. Findings and context end up in a side panel. |
| On a phone | Best of the three. | Good, with the day selector fixed above the lanes. | A long list with the detail far below. |

### Why Timeline

- Most questions the page must answer are about time: usage per day by agent, reuse against rebuilds, which sessions grew, before against after. One axis answers them together. On the demo you can see in one look that 19 December had the most rebuilding although it was not the heaviest day. In separate charts you would have to remember dates.
- It shows gaps honestly at the largest size. A day without a record is an open bracket in all three lanes.
- It fits what is recorded. Every lane is a daily sum or a session start. It does not need relationships between calls that some agents do not record.
- It has one clear lead. The rest of the page can then be quiet.

It borrows from the other two. Headings are sentences made from the data, as in Briefing. The session list with growth curves and an open session is the core of Sessions.

### What the others would have given

- **Briefing** would be the easiest to read and the most distinctive, and the best thing to send to someone else. Choose it if the page is mostly read once a week. The cost is exploration, and about ten sentence templates that each need rules for unknown data.
- **Sessions** would be the fastest tool for finding an expensive session and the closest to Linear. Choose it if most visits start from "what was that session". The cost is that a new user sees a table first, and the API must send every session.

To change the choice, only `DESIGN.md` from "Page order" to "Contracts" and the build plan below change. Colours, type, marks for uncertainty and states hold for all three.

## Build plan

Wait for #194 (findings and tool results for every agent, "not checked") and #199 (context for every agent, age of the reading, self-updating). Both change what the page shows, and this plan uses their payloads as they are.

### Data the API does not send yet

All fields are additive. `trend_report` and `sessions_report` also feed the CLI and the Hermes tab, so each addition is opt-in, as `profile_calls` is today, and other payloads stay as they are.

| Needed for | Missing | Where it comes from |
|---|---|---|
| Usage lane | Per bucket and agent: calls, weighted units, calls with unknown usage, recorded or not | `breakdown.trend_report`: the rows are already grouped by day and carry the profile; start dates are in `covered_from` |
| Cache lane, before and after | Per bucket: tokens read from cache, rebuilds, tokens written by rebuilds, calls that did not report cache fields | the same rows. Use the 30K limit of `sessions_report` so both agree |
| Session lane | For every session in the range: hash, agent, start, largest prompt, rebuilds, weighted units. Now only the top ten are sent | `breakdown.sessions_report`, before it cuts to `top`. Cap the list and send how many were left out |
| Session detail | Rebuild calls that the 48-call sample leaves out | `breakdown._profile_calls`: always keep them, with a cap of their own |
| Context section | What the largest prompt held, and what was sent again. No route has it | new route on `composition.load` and `composition.build`, sending only `components`, `unexplained`, `largest_request` and `support` per source. It reads session files, so it loads after the first paint, only when the section comes into view |
| Findings row | An estimate must not carry the "measured" mark. `dashboard_data.plain` marks every `observed` finding as measured, also where the size is characters / 4 | the qualifier and metric in `impact`; decide it together with #194 |
| Agent names | OpenCode is shown as "Agent · opencode" | `webdash.KNOWN_LABELS` |

`composition` took 90 to 140 ms on the demo home. On real transcripts it is unmeasured, and that must be known before the route is added. It must also use the same transcript rule as `--home` elsewhere: a demo home never reads your own transcripts.

### Sections, in order

| Step | Section | Reads | Notes |
|---|---|---|---|
| 1 | Tokens, type, bar, page frame | - | `app.css` from the table in `DESIGN.md`, with a test that the two agree |
| 2 | Data fields above | - | builders and their tests before any chart |
| 3 | Timeline and day panel | `trend`, `sessions`, `anomalies` | replaces the trend, ranking, cache and unusual-activity panels. Keeps the table of exact values. Agent colours from `sources` |
| 4 | Lead and context now | `models`, `overview`, `trend`, `context` | the comparison is `trend.change_pct` with its existing rules; when it is null, say why |
| 5 | Findings | `optimise`, `recommendations` | rows, coverage by agent from #194 |
| 6 | Sessions | `sessions` | list, open session, comparison of two on one scale |
| 7 | Context | new route | loads on view; per source, because support differs by agent |
| 8 | Before and after | `trend` | computed in the page from the new daily fields; no new route. Withheld when a day is not fully recorded or a call has unknown usage |
| 9 | Tools, models, empty and failed states, onboarding | `tools`, `models` | the model table moves here |
| 10 | Documentation and screenshots | - | `dashboard-standalone.md`, the map card, the dashboard skill, README images |

Steps 1 to 3 already give a better page than today's, so they can ship first if the rest is late.

### How to look at it

```bash
python -m tokenscope demo --out demo --days 30
python scripts/preview_dashboard.py --home demo --days 14 --out page.html
python scripts/design_tokens.py --check
```

`preview_dashboard.py` puts the shipped page and one home's payloads into a single file that opens without a server. `--drop trend` shows a failed section and `--run` runs a line of JavaScript first, for example to open the agent menu. Use the default 5-day demo with `--days 7` to see unrecorded days and calls without usage. It does not test the server, the security policy or real timing: do that in a browser against `tokenscope dashboard`.

### Before it is called done

- Each heading made from data has a test for complete, partly unknown and empty input.
- Screens at 320, 390, 768, 1024 and 1440px, light and dark, forced colours, 200% zoom, keyboard only, and no message in the console under the real security policy.
- `scripts/bench_dashboard.py` and the page timings before and after, against the budgets in `DESIGN.md`.

## Before this redesign

An earlier review chose one continuous report over an inbox of recommendations and a trace viewer, and set the look this one replaces. Its [screenshots](profiler-evidence/index.html), [method and raw timings](profiler-evidence/README.md) are kept. Its medians on one Windows machine are the ones to compare with: at 10,000 calls the page was complete in 606 ms cold and 38 ms warm, at one million in 2,170 ms and 38 ms, with a server peak of 138 MB. The full text is in the Git history of this file.
