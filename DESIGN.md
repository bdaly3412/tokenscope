# TokenScope profiler

Developers need to decide what to inspect, what to change and what would count as evidence. Keep that sequence visible. Show measurements before interpretation. Treat a smaller workload as a hypothesis until task outcomes are checked.

## Surfaces and ownership

- Standalone owns tokens in `tokenscope/web/app.css`, semantic structure in `index.html` and DOM components in `app.js`. System theme, no external fonts, scripts or assets. All data goes through text nodes or attributes. Keep the loopback policy, host guard and ephemeral token intact.
- The Hermes tab in `dashboard/dist` and desktop module in `desktop/plugin.js` ship independently. Keep their React section primitives, order and navigator labels aligned. Scope CSS to `.ts-*` and inherit host theme values. Avoid changing host history or registering global hotkeys. Desktop SDK supplies React and Button.
- Standalone starts with all local ledgers. Embedded reports start with the authorised profile. Preserve explicit opt-in to combined scope and verified cache identity. Exclude shared experiment evidence from profile findings.

## Visual grammar

Use the three-offset-tick mark, a thin selection rule, tabular figures and aligned chart baselines. Reserve emphasis for the current reading. One large number per region. Use sentence case, label units in place and keep explanatory prose near 72 characters per line.

| Role | Light | Dark | Usage |
|---|---|---|---|
| --surface | #ffffff | #15191e | report, controls |
| --bg | #f3f4f6 | #0d0f12 | trace bed, primary reading |
| --raised | #eceef1 | #1d2329 | hover and code |
| --ink | #12161b | #e8ebee | text, read portion |
| --ink-2 / --ink-3 | #444c55 / #59626c | #b0b8c0 / #939da8 | notes and axes |
| --line / --line-soft | #d3d8de / #e4e7eb | #2b333b / #222930 | groups and rows |
| --accent / --accent-fill | #b83c08 / #d9531a | #ff9156 / #f26b1f | links and plotted data |
| --accent-wash | #fbece4 | #2a1c14 | recommended action |
| --warn | #8a5a00 | #e0b04a | labelled attention states |

Embedded equivalents use --ts-fg, --ts-muted, --ts-bg, --ts-raise, --ts-hair, --ts-fill and --ts-warn. Never hardcode the host background. Use outline versus fill and numeric labels even in monochrome. Pair any critical icon with visible text. Use native disclosure indicators and a single directional arrow for in-page links.

System sans 14/21 for prose, 15–17px semibold headings. System monospace 12–13px for IDs, axes and labels, 25px supporting values, 34px total. Tabular numerals for comparisons. Use the 4, 8, 12, 16, 24, 32px spacing scale. Standalone max width 1240px, gutters 24px or 12px on small windows. Trend and attribution use 7/5 columns. Two aligned traces flex at 300px each. Below 1100px simplify multi-column groups, below 720px prioritise legibility, below 480px stack statistics. Let wide tables scroll locally. Use 3–4px radii, 1px hairlines, no elevation except transient overlays.

## Components and interaction

- Use the native sticky link rail and actual section IDs. Use local buttons and focusable headings inside Hermes. Keep the skip link, focus indicator, Escape dismissal and scroll margin. Day and agent filters apply globally in standalone. Label minimum history, live readings and embedded section-only toggles explicitly.
- Use `section`, `settle`, `problem`, `stateBox` for loading, success, retry and unavailable cases. On scope changes abort older requests and clear stale controls, conclusions and comparisons. Reuse the same promise per route and range. Provide labels for empty, unassessed, missing and zero states individually.
- Use `el`, `num`, `exact`, `row`, `disclose`, `bars`, `promptTrace`. Keep command hints as inert code. Put evidence, trade-offs and verification under native disclosures. Never compare or sum overlapping opportunities.
- Minimum 4.5:1 normal text, 3:1 large text and meaningful graphics. Include a text equivalent for chart selections and a keyboard path to every plotted value. Check both themes, forced colours, 200% zoom and reduced motion. Limit optional opacity transitions to 160ms. Avoid animated counters, hover-only values and automatic scrolling on data arrival.

```js
const calls = row('Successful calls', num(report.calls, { full: true }));
const coverage = disclose('Reporting coverage', el('dl', 'why', calls));
settle(SECTIONS.usage, coverage);
```

## Chart contracts

| Question | Computation and interaction | Limits |
|---|---|---|
| Which day drove relative usage? | Sum known weighted calls by UTC date. Start at highest covered bucket. Click bar or use menu to read calls, in/out and reuse. Open exact table. | ≤90 days. Gaps before ledger start, distinct unknown and zero marks. Today may be incomplete. |
| Which source dominates? | Separate horizontal rankings for model and agent shares of weighted units. Agent selection scopes the report. Expand model table. | Never add parallel breakdowns. Show remainder or missing usage. |
| Where did prompts grow? | Compare two sessions on a shared zero-to-peak input axis. Ordinal along x. Nest reads inside input. Select call for exact counts, model and UTC. | Top 10 by proxy, ≤48 observations each. Label sampling. Unknown input gets ?. Never estimate unseen turns or equate uncached with novel text. |
| Is cache use changing? | Daily reads divided by input on paired reports. Use trend table for exact share. Report writes separately. | Break lines at missing days. Reads, writes and repeated text differ. No automatic waste or monetary inference. |
| Which tools should I inspect? | On-demand table of size and estimated downstream exposure. Compare with outcomes on matched tasks. | Top 15. Indicate upper bounds. No stacking with measured tokens. |

## Performance and review

Keep offline runtime dependencies at zero for standalone. Target warm report below 60ms, scroll gaps below 34ms and synthetic 1M server peak below 160 MB on the review machine. Investigate repeated cold or filter deltas above 10% and 50ms together. These are local review budgets. Repeat interleaved runs before inferring regressions. Preserve staged Hermes requests and bounded caches. Never send raw histories, session IDs, arguments or prompt bodies to chart code.

Reject fabricated scores, unexplained savings, decorative charts, pill walls, duplicated hero statistics and per-row cards. Review [the audit and benchmark](docs/dashboard-redesign.md) before adding a new visualisation.
