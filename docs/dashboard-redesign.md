# Dashboard redesign: directions, choice and build plan

[Design standard](../DESIGN.md) · [How the page works today](dashboard-standalone.md) · issue #203

Status, 2026-12-31: built. The page follows `DESIGN.md`, every step below is done, and what nobody has checked yet is [at the end](#checked-and-not-checked).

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

To change the choice, only `DESIGN.md` from "Page order" to "Contracts" and the page change. Colours, type, marks for uncertainty and states hold for all three.

## How it was built

### Data the API did not send

All fields are additive and sent only to the standalone page, so the CLI and the Hermes tab keep their payloads.

| Needed for | Added |
|---|---|
| Usage lane | per day and agent: calls, weighted units, calls with unknown usage (`trend`) |
| Cache lane, before and after | per day: units read from cache, rebuilds, what they wrote, calls that did not report it (`trend`), with the 30K limit of `sessions` |
| Session lane | the largest prompt and start of every session, up to 1,000, and how many were left out (`sessions.sizes`) |
| Session detail | every rebuild call beside the evenly spaced sample |
| Context section | a route of its own, `composition` |
| Findings | an observed finding whose size is characters / 4 no longer carries the "measured" mark |

**The cost of `composition`** was measured before it was added, on synthetic homes and one Linux machine: 0.14 s on the demo at 14 days, 0.5 s on 10,000 sessions without transcripts, 0.9 s on the demo at 90 days, and 2.6 s on 59,600 calls with 184 MB of transcripts. So it is asked for only when the section comes into view, and is cached like the rest. The new daily fields add at most 20 ms to `trend`.

### Different from the plan

- The comparison in the lead uses the period before the chosen range when it is recorded, and otherwise the last 7 days against the 7 before. The plan had only the second.
- Findings of one rule with the same advice are one row, so two tools with large results are not two findings. The headline names them, and each has its own size and its own evidence mark.
- Unusual activity is not a section. The day panel says it for the chosen day, and the list opens below the lanes.
- The data check of #143 is the line under the lead. Its slow part is read when somebody opens it.

### How to look at it

```bash
python -m tokenscope demo --out demo --days 30
python scripts/preview_dashboard.py --home demo --days 14 --out page.html
python scripts/design_tokens.py --check
```

`preview_dashboard.py` puts the shipped page and one home's payloads into a single file that opens without a server. `--drop trend` shows a failed section and `--run` runs a line of JavaScript first, for example to open the agent menu. Use the default 5-day demo with `--days 7` to see unrecorded days and calls without usage. It does not test the server, the security policy or real timing: do that in a browser against `tokenscope dashboard`.

### Checked and not checked

Looked at as pictures, light and dark, at 320, 390, 768, 1024 and 1440px (not every pair): demo data for 5 and 30 days, 8 agents with 40-character names, one SDK agent, only OpenCode, 10,000 sessions over 90 days, usage that nobody reported, a day of zero usage, one ledger and every ledger unreadable, an empty home, failed sections, a chat near its limit, open details and two sessions compared.

`tests/test_dashboard_page.py` runs the whole script under Node on what the server really answers for most of those homes. It opens every disclosure, uses every menu and presses the buttons in the timeline, the sessions and the context tabs.

**Nobody has checked** the page in a real browser under the real security policy: keyboard only, a screen reader, forced colours, 200% zoom, touch, printing, scrolling with the sticky bar, and the timings against the budgets in `DESIGN.md`. The pictures come from a previewer that has no server.

### The Hermes tab and the desktop tab

They keep their layout and the look of their host. One thing carried over: a finding that was observed but whose size is estimated no longer has the "Measured" mark there. Not carried over: usage by agent and day, the cache and session lanes, and one row for findings with the same advice. Those need the new daily fields in the Hermes payload and a design inside the host theme, which is a change of its own.

## Before this redesign

An earlier review chose one continuous report over an inbox of recommendations and a trace viewer, and set the look this one replaces. Its [screenshots](profiler-evidence/index.html), [method and raw timings](profiler-evidence/README.md) are kept. Its medians on one Windows machine are the ones to compare with: at 10,000 calls the page was complete in 606 ms cold and 38 ms warm, at one million in 2,170 ms and 38 ms, with a server peak of 138 MB. The full text is in the Git history of this file.
