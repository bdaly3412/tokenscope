# TokenScope dashboard design

You open this page to learn three things: how much your agents used, what is unusual or costly about it, and what to look at first. The page answers in that order. Every chart answers one question, and its heading says the answer.

This file is the standard for the standalone dashboard (`tokenscope/web/`). Why it looks like this, the directions that were not taken and what is still unchecked are in [docs/dashboard-redesign.md](docs/dashboard-redesign.md).

## Principles

1. **One axis of time leads.** Usage, cache and sessions are drawn over the same days, so one selection reads all of them. Nothing else on the page is as large.
2. **Colour belongs to data.** Text, links, buttons and selection are ink. A hue on this page always means an agent, a rebuild or a warning.
3. **Say the answer, then show it.** A section heading is a sentence made from the numbers under it. When the numbers cannot carry the sentence, the heading names the topic instead.
4. **Show what is not known.** Unknown, not recorded, estimated and not checked each have their own mark and their own words. None of them looks like zero.
5. **One sheet leads each part.** The timeline and the open session sit on a sheet. Everything else sits on the ground and is grouped by space and hairlines, not by boxes.

## Surfaces and ownership

- Standalone owns its tokens in `tokenscope/web/app.css`, its structure in `index.html` and its components in `app.js`. System theme, no build step, no external fonts, scripts or requests. Data reaches the page as text nodes or attributes only.
- The content security policy (`webdash.CSP`) allows no inline script and no inline style. Set a computed size with `element.style` or an SVG attribute from `app.js`, never with a `style=""` attribute in markup. Keep the loopback policy, host guard and per-run token.
- The Hermes tab (`dashboard/dist`) and the desktop module (`desktop/plugin.js`) ship on their own and inherit the host theme: scope their CSS to `.ts-*`, never hard-code the host background, keep their section order and labels aligned with each other. They follow the wording, state and chart rules here, not the tokens or layout.
- Standalone starts with every local ledger. Embedded reports start with the authorised profile and keep the explicit opt-in to a combined scope.

## Colour

The last two columns are the lowest contrast ratio of the token over `--ground`, `--sheet` and `--well`. `python scripts/design_tokens.py --check` recomputes them; a text colour needs 4.5, a mark 3.0. Change a colour here first, then run it.

| Token | Light | Dark | Role | Light ratio | Dark ratio | Use |
|---|---|---|---|---|---|---|
| `--ground` | `#f4f5f7` | `#0e1012` | surface | - | - | page |
| `--sheet` | `#ffffff` | `#17191c` | surface | - | - | timeline, open session, controls, menus |
| `--well` | `#eceef1` | `#212529` | surface | - | - | selected day, hover, tracks, code |
| `--line` | `#dde1e6` | `#2a2f34` | hairline | - | - | row and group separators, gridlines |
| `--line-2` | `#c3c9d0` | `#414850` | hairline | - | - | baselines, selected row outline |
| `--ink` | `#15181c` | `#eceef0` | text | 15.32 | 13.26 | text, links, selection, focus |
| `--ink-2` | `#474f58` | `#b6bdc4` | text | 7.15 | 8.13 | supporting text, new input in a prompt |
| `--ink-3` | `#5d6670` | `#98a1aa` | text | 5.02 | 5.89 | axis labels, column heads, limit lines |
| `--warn` | `#8a5a00` | `#e3b34d` | text | 5.10 | 7.95 | a chat near its limit, with an icon and words |
| `--a1` | `#1f58b6` | `#1f70d0` | mark | 5.77 | 3.15 | first agent |
| `--a2` | `#1a9880` | `#24b698` | mark | 3.09 | 6.04 | second agent |
| `--a3` | `#8a185c` | `#b84886` | mark | 7.64 | 3.17 | third agent |
| `--a4` | `#9d70e5` | `#b68cfb` | mark | 3.07 | 5.97 | fourth agent |
| `--ax` | `#7b858f` | `#7d8791` | mark | 3.23 | 4.22 | all other agents together |
| `--hot` | `#d9531a` | `#f4743b` | mark | 3.47 | 5.44 | cache rebuilt, and the product mark |
| `--reuse` | `#7f8a95` | `#69747f` | mark | 3.03 | 3.24 | read from cache |
| `--edge` | `#7b858f` | `#7d8791` | mark | 3.23 | 4.22 | outline of estimated and unknown marks |

- **Agents.** The four agents with the most recorded calls take `--a1` to `--a4` in that order, from `/api/sources`, which does not depend on the date range. So a filter or a shorter range never repaints an agent. The fifth and later ones share `--ax` and are named in the legend and the tables.
- The four agent colours and `--hot` were checked in every pairing, not only neighbours, because the session lane puts any two side by side. The lowest distance (OKLab times 100) is 12.6 in light and 12.0 in dark for red-green colour blindness, 19.8 and 20.0 for full colour vision. The accepted minimums are 8 and 15. A new hue must clear them against all five.
- **Orange means one thing:** tokens written to the cache again. Do not use it for links, buttons, warnings or an agent.
- Tools, models and components of a prompt are not agents. Draw them in one neutral colour and let length and labels separate them.
- Text is never in a data colour. A coloured dot or square beside the text carries identity.
- Dark is its own set, not an inversion: the sheet is lighter than the ground, there is no shadow, and the marks were stepped for the dark sheet.

## Type

System sans for everything, including numbers. System monospace only for session ids, commands and code.

| Use | Size / line | Weight | Letter spacing |
|---|---|---|---|
| Lead figure, one per page | 60 / 60, 46 on phones | 650 | -0.045em |
| Lead in words, when there is no figure | 34 / 39, 30 on phones | 650 | -0.03em |
| Day figure | 30 / 35 | 650 | -0.035em |
| Section heading | 22 / 28 | 650 | -0.022em |
| Supporting figure | 20 / 27 | 600 | -0.02em |
| Row heading | 15.5 / 23 | 600 | -0.01em |
| Text | 14 / 21 | 400 | 0 |
| Tables, controls, legends | 13 / 20 | 400 to 600 | 0 |
| Notes, column heads | 12.5 / 18 | 400 | 0 |
| Axis labels | 11.5 | 400 | 0 |

Nothing is smaller than 11.5px. Sentence case everywhere, no uppercase labels. `tabular-nums` in columns, axes and changing values; large single figures keep proportional digits. Prose stays under 78 characters a line, headings use `text-wrap: balance`.

## Space, shape and depth

- Spacing steps: 4, 8, 12, 16, 20, 24, 28, 40, 64px. 64px between sections, 20px from a section heading to its content, 8 to 12px inside a group.
- Page width 1280px with 32px gutters, 16px on phones.
- Radius follows size: 3px swatches, 4 to 5px the data end of a bar, 7 to 9px rows, buttons and fields, 10px the prompt bar, 16px a sheet, 12px a menu. A nested corner is the outer radius less the inset. Bars are square on the baseline.
- Hairlines are 1px. A sheet has a hairline and, in light only, the shadow `0 1px 2px rgb(20 28 38 / .05), 0 8px 24px -16px rgb(20 28 38 / .18)`. Menus are the only surfaces that float.
- No box inside a box. The day panel is part of the timeline sheet, separated by a hairline and the ground colour.

## Page order

1. **Bar.** Mark, section links, agent menu, date range, time of the last update with, on request, when each agent was last brought up to date. Sticky on wide screens.
2. **Lead.** Total tokens as the one large figure, four supporting figures, and context now: one row per agent with its size, limit marks and the age of the reading. A chat near its limit replaces the heading of that group and moves it to the front. Under them stand one line on whether the data can be trusted, with its reasons behind it, and beside it the first finding by name with a link to it, because the findings themselves start below the first screen. A finding that says itself that the evidence is missing is not pointed to.
3. **Timeline.** Three lanes on one axis, and the day panel. The line under the heading says what a weighted unit is, where it is first used. Exact values, unusual activity and what a weighted unit is open below the lanes.
4. **What to look at first.** Findings as rows, then which agents were checked and which were not.
5. **Context.** The largest prompt opened, then what was sent again.
6. **Sessions.** The ten heaviest, each with its agent and project in words and its growth curve, and the open one in detail. Comparing two sessions happens here.
7. **Before and after.** The days around a date you choose.
8. **Tools and models.** Usage by model, then the tool table and round trips, loaded when opened.

## Chart rules

- **Title.** Each chart answers one question. If you cannot write the question in the table below, leave the chart out.
- **One scale.** Never two y axes. Marks that are compared share a scale: both sides of the cache lane, all ten session curves, both sessions in a comparison.
- **Bars** are at most 28px wide, with a 2px gap in the sheet colour between stacked parts. Lines are 1.5 to 2px. Dots are 11px with a 2px ring in the sheet colour, and 8 or 6px where many sessions share the width.
- **Gridlines** are solid hairlines, at most three with the baseline. Axis labels sit in a 44px gutter on the left, never over the marks. Round to clean values: 2.5M, not 2.38M.
- **Reference lines** (the hand-off mark) are 1.5px, dashed 6 on 4 off, in `--ink-3`, and named in the lane text or the legend.
- **Labels.** A legend names every series and carries its total, so it is also the table of totals. A label goes inside a mark only when it fits; otherwise the name and value go in a list beside it.
- **Today** is labelled "today" and the day panel says it is still running.
- **Names.** A chart is one picture with one name for a screen reader (`chart(cls, paint, name)`), and the name says where the values are. Its shapes are hidden from it.
- **Every value is reachable without a pointer and without colour:** through the day panel, the session list, or the table of exact values under the timeline.

### How certain a mark is

| Meaning | Mark | Words |
|---|---|---|
| Measured by the provider | solid fill | the number |
| Estimated by TokenScope | hatched fill with a solid `--edge` outline | "estimated", or "up to" for an upper bound |
| Some usage not reported | solid part, then an open dashed cap above it | "at least" before the number |
| No usage reported at all | dashed outline without fill | "not reported" |
| Not recorded yet | open bracket on the baseline | "not recorded", never 0 |
| Recorded, nothing happened | nothing on the baseline | "no calls" |
| Old reading | dashed outline of its length | the age of the reading |
| Not checked | no mark | "not checked", with the reason |

Weighted units are called that wherever they appear. They are a way to compare, not an amount of tokens and not a price. Never add an estimate to a measured number.

### Contracts

| Question | Data and computation | Limits |
|---|---|---|
| Which agent used how much, on which day? | `trend` buckets by agent, stacked, weighted units per UTC day. The legend carries total and share, and choosing an agent filters the page. | 90 days at most. Agents with unknown usage on a day give that day an open cap. |
| What did the cache reuse, and what was written again? | Weighted units from cache reads above the baseline, from rebuilds below it, on one scale. A rebuild is a call that wrote 30K tokens or more to the cache. | Calls that did not report cache fields are left out and counted in the day panel. The first call of a session also writes the cache: do not call the rebuilds waste. |
| Which sessions grew large? | One dot per session at its start, height is its largest prompt, on a scale from 0 to the limit. | Sessions without a reported prompt size are counted in words. Limits differ by agent: draw a line only for the limit in scope. |
| What fills the largest prompt? | One bar as long as the limit. Parts are estimated from text length, the end of the bar is measured, the rest is "not named". | When the estimate is larger than the measured prompt, list the parts without the bar. |
| What is sent again and again? | Estimated size of each part times the later calls that carried it, ranked. | An estimate, and an upper bound where no compaction is recorded. Never stacked on measured tokens. |
| Where did a session grow? | One bar per call: read from cache, new, rebuilt. Ordered by call, not by time. | At most 48 calls drawn plus every rebuild. Say how many are shown. |
| Did something change after a date? | Until a day is chosen the middle of the range stands in, and the page says so. Equal numbers of days before and after, as relative change on one axis centred on "no change", with both values beside it. | Withheld when a day on either side is not fully recorded. It shows a difference, not a cause, and the page says so. |
| Is a day unusual? | `anomalies` for the selected day, in words in the day panel. | "Not enough history to say" is an answer. |

Headings made from numbers follow the same limits. "67% of the usage" becomes "of the known usage" when some usage is unknown. The first of a list leads only when nobody else is within a tenth of it: otherwise the heading names those that lead together, or says that the usage is split about evenly. No heading claims a cause, a saving or an amount of work.

## Components and interaction

- **Selecting a day.** Click any lane, or use the previous and next buttons of the day panel. The band, the bold date and the panel change together. The heaviest recorded day is selected at first.
- **Links** are ink with an underline. The one filled control is the chosen date range. Icons are drawn, 1.5px strokes, only on controls that need them.
- **Keyboard.** A control never takes the focus away with it: a button that has nothing left to do gets `aria-disabled`, not `disabled`, and when a control is replaced by its answer the focus goes to the section (`settle`).
- **Findings** are rows: what was seen and how sure it is, what to do (labelled so), where to look. Reasons, other explanations and how to verify open below the row.
- Use native `button`, `select`, `details` and `table`. The skip link, visible focus (2px ink, 2px offset), Escape to close a menu, and headings in order all stay.
- Touch targets are at least 40px on phones, 28px with a pointer. A link inside a sentence is the exception.
- Reuse the helpers in `app.js` (`el`, `svg`, `section`, `settle`, `problem`, `stateBox`, `disclose`) before writing a new one.

## States

- **Loading.** First load: still blocks in the shape of the section, no shimmer. The room for them is kept by the styles before the script runs (`:empty` in `app.css`), and the blocks of the lead are as tall as what replaces them. Later loads keep the old content at 55% until the new one is ready, so nothing jumps. A slow part (tool results, prompt contents) says what it is reading.
- **Empty.** Say what is missing and the one command that fills it. No calls in the range is not the same as no ledger.
- **Failed.** Only that section says so, with Retry. The rest of the page stays.
- **Partial.** Totals say "at least". The data line under the lead takes its words from the server (`/api/trust`). It is plain when there are no known gaps, has the warning icon and colour when the data is partial, and stands open in a frame when a ledger could not be read. When nothing at all can be read, that line is the page.
- **Not checked.** Listed by agent beside the findings with the reason. Never folded into "nothing found".
- **Self-updating.** The bar shows the age of the data and opens a list with one row per agent. It is quiet when that went well. An agent that could not be brought up to date is named in the bar instead of the age, with the warning icon and the reason in the list. Refresh reads new agent files first and says so. An update never moves the page, the selection or focus, and only changed values change.

## Small screens and settings

- **Below 1180px:** the day panel moves under the lanes and the day selector sticks to the top of the sheet, so a tap has an answer where you look. The session list and the open session stack.
- **Below 760px:** lanes take the full width with their text above them, supporting figures form two columns, findings and comparisons become one column. Prompt parts are listed under the bar. The bar at the top stops being sticky.
- Nothing scrolls sideways except the section links and wide tables, inside their own frame. No text is cut to make it fit.
- Check 320, 390, 768, 1024 and 1440px, 200% zoom, both themes, forced colours (hatching and outlines must survive) and keyboard only.

## Forced colours and paper

- **Forced colours:** data marks keep their own colours. Text, lines and outlines take the reader's. What a shadow or a background shows elsewhere (the chosen day, range, session and tab) gets an outline in `Highlight`.
- **Paper** is always light. Controls are left out and the bar says which agent, range and minute were printed. Marks keep their fill although browsers drop backgrounds by default. Closed parts stay closed, and a context section that was not read yet says so. On paper, sections are blocks and not grids: Chromium prints one grid row over another when a row moves to the next page.

## Motion

Motion shows what changed, nothing more. Background and colour of a control 120ms ease-out; content replaced after a load fades 160ms. Charts do not animate in, numbers do not count up, nothing moves when data arrives. With reduced motion everything is immediate.

## Speed

Warm report below 60ms, no scroll gap above 34ms, server peak below 160 MB on the synthetic home with a million calls. Look into any repeated cold or filter change that is both 10% and 50ms slower. These are budgets for one review machine: repeat interleaved runs before calling something a regression. A chart is drawn in the same step that puts it on the page, not when an observer reports its size: that moved the page while it loaded. Draw charts as plain SVG with one element per mark, and never send prompt text, arguments or raw session ids to them.

## Do not

Scores we made up, savings or money, charts without a question, a grid of equal cards, pills for plain text, the same number twice in one view, gradients, glow, emoji, a colour that only decorates.
