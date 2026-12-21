# TokenScope profiler review

[Matched screenshots](profiler-evidence/index.html) · [Method and scripts](profiler-evidence/README.md) · [Design system](../DESIGN.md)

## Audit and decision

Starting revision `9745b80` includes trial integrity work beyond main. All three clients shipped as continuous reports. Standalone placed up to three advice columns before consumption. More findings lost their action when collapsed into short summaries. A developer had to expand a table and mentally compare sessions. Both Hermes surfaces placed usage below two recommendation lists. The SDK, React section components, staged queries, scope checks, evidence qualifiers, native disclosures and read-only DOM rendering were worth preserving.

The data path runs from successful SQLite requests through sources, breakdown and dashboard_data. Standalone serves local files and JSON through webdash. Hermes routes enforce host scope independently. Tool results come from a separate scan. The optimisation engine already distinguishes inference, alternative causes, risks and ways to verify a change. It cannot supply a reliable common savings amount. Preserve its evidence, actionability and breadth ordering, show affected scope, and link to related reports without attributing causality to the top session.

### Three directions considered

Heuristic assessment, not user ratings. Higher is better except build effort.

| Direction | Usability | Visual hierarchy | Density | Originality | Depth | Accessibility | Effort | Speed | Upkeep |
|---|---|---|---|---|---|---|---|---|---|
| Recommendation inbox with evidence drawer | Strong for triage | Strong | Medium | Medium | Medium | Focus management | Medium | Fast | Medium |
| Full-window trace viewer with linked panes | Expert oriented | Strong | High | High | High with trace IDs | Hard at zoom | High | More layout work | High effort |
| Continuous report with linked evidence and matched traces | Strong for both | Strong | High | Medium | High within recorded data | Native flow | Medium | Bounded | Low effort |

Selected the continuous report. The inbox buried the scale of the workload. A full trace workspace required relationships that several importers never record. The selected design keeps the diagnosis and its denominator available together, and retains native scroll, search and keyboard controls.

### Reference decisions

Public documentation, indexed screenshot material and source review informed these decisions. No paid libraries or authenticated product sessions were used.

| Reference | Decision for TokenScope |
|---|---|
| [Linear filters](https://linear.app/docs/filters) and [Dub analytics](https://dub.co/help/article/filter-analytics-by-tags) | Keep one visible scope. Choosing a ranked agent updates all dependent reports. |
| [Vercel Observability](https://vercel.com/docs/observability) and [Stripe search](https://docs.stripe.com/dashboard/search) | Put totals ahead of diagnostics. Support finding a named agent and opening the relevant report without re-entering scope. |
| [Raycast actions](https://manual.raycast.com/action-panel) | Put actions alongside the finding. Use native controls to avoid collisions with host shortcuts. |
| [Datadog trace view](https://docs.datadoghq.com/tracing/trace_explorer/trace_view/) and [Langfuse timeline](https://langfuse.com/changelog/2026-11-20-redesigned-trace-view) | Keep call detail next to the overall shape. Separate ordinal spacing from time. |
| [Grafana time selection](https://grafana.com/whats-new/2026-01-15-time-range-pan-and-zoom/) | Label the local inspection window and preserve the global date selection. |
| [Sentry priority](https://docs.sentry.io/product/issues/issue-priority/) | Lead with one reason to investigate, then let the reader inspect evidence and alternatives. |
| [Speedscope source](https://raw.githubusercontent.com/jlfwong/speedscope/main/src/views/flamechart-view.tsx) | Coordinate chart selection with exact detail. Reject flame widths without reliable parentage and exclusive weights. |
| [Helicone](https://docs.helicone.ai/getting-started/quick-start) | Separate model and token accounting. Omit price without trustworthy rate coverage. |
| [Midday source](https://raw.githubusercontent.com/midday-ai/midday/main/apps/dashboard/src/components/sidebar.tsx) | Keep navigation available as report regions settle. Use a compact rail within the existing host. |
| [Fey](https://fey.com/updates/watchlist) | Watchlist page now announces acquisition. No current interface verified. Use aligned numeric comparisons as a design judgment. |

[Mobbin](https://mobbin.com/explore/screens/1598facf-55ad-4ba2-9991-305fad5cdeb9), [Screenrove](https://screenrove.com/dashboards/make-product-dashboard), [Refero](https://refero.design/), [SaaSFrame](https://www.saasframe.io/) and [SaaSUI](https://www.saasui.design/analytics-dashboard-design-examples) supplied discovery and layout references only. Public previews varied. Chose a short header and one leading action over promotional banners and repeated cards.

### Engineering choices

No new app dependencies. Native SVG, select, details and table cover both pointer and keyboard exploration. React-specific Radix, shadcn, Visx and Tremor would require a standalone build or separate implementations. TanStack Table and Virtual add state and focus handling for only ten top sessions. ECharts and uPlot add bundle and adapter costs while the graphs fit 90 buckets or 48 calls. Speedscope and Pyroscope assume stack-like data. No third-party code vendored. No package size measurements or licence clearance for future adoption.

Declined a Sankey because project, model and tool totals are parallel or overlapping. Re-read exposure is an estimate and cannot be conserved through a flow. Daily bars plus the baseline assessment retain exact values where a heatmap would need an arbitrary colour scale. The call chart shows measured prompt growth. Identical text, newly introduced context, cache savings, latency and task success cannot be inferred. No session comparison is an experiment verdict.

## Validation

Final local run of `python -m pytest -q` completed with 1,888 passed and 31 skipped in 224.12s. Ruff checks passed on changed Python files. Node syntax checks and Git whitespace checks passed. The matched gallery decoded all 12 captures at 1440px wide.

Design review found competing headings and a hidden first action. Reduced the headline hierarchy and kept the leading suggestion visible. Systems review found scope changes could retain stale content, incomplete reports could suggest false precision, and identical session IDs could merge across profiles. Clear prior content, withhold incomplete totals and group standalone session rows by profile plus ID. Performance review found duplicate 24-hour builds and an overflowing tools report. Reuse the same summary and isolate scrolling. These are three review perspectives from one implementer.

Automated Chromium checks exercised UTC day selection and bar clicks, keyboard evidence expansion, session selection and call inspection, on-demand tool loading, 24-hour filtering, ranked agent selection and Escape. No document overflow at 320, 390, 768 or 1024px in that workflow. Host Tools navigation focused the heading in both themes at desktop size. Host document width stayed at 390px during a narrow check. Axe 4.14.1 returned zero violations on the populated standalone page and scoped host plugin regions in each theme. This does not establish full accessibility, screen-reader usability, native host integration or physical device performance.

Heuristic task paths at 1440px show consumption, leading source and first suggested investigation without navigation. One jump reaches findings, a disclosure reveals reasons, and one jump reaches a preselected comparison. Each session can be changed independently. This meets the two-interaction navigation design goal for visible rail links. The 5/10/10/30/30/60-second comprehension targets remain untested with people.

## Performance

Windows, Chromium, 7-day scope. Medians before → after, milliseconds except where marked. Exact ledger counts across synthetic profiles. Three fresh processes per side, three warm reloads per process. Seven pairs at 10k to examine variance. Process-cold includes browser navigation from an already listening server, without flushing filesystem caches. Head and chart indicate first populated DOM, complete indicates all initial sections settled. Neither is a formal time-to-interactive metric.

| Calls | Head | Daily chart | Complete | Warm | Filter 7d → 24h |
|---|---|---|---|---|---|
| 1k | 212 → 227 | 187 → 204 | 310 → 326 | 33 → 37 | 65 → 77 |
| 10k | 333 → 335 | 226 → 225 | 552 → 606 | 33 → 38 | 131 → 132 |
| 100k | 604 → 616 | 409 → 423 | 821 → 807 | 33 → 37 | 246 → 195 |
| 1M | 2294 → 2114 | 1737 → 1612 | 2344 → 2170 | 32 → 38 | 1198 → 1110 |

| Calls | Server peak MB | Post-load MB | CPU seconds | Session jump + two frames | Largest scrolling gap |
|---|---|---|---|---|---|
| 1k | 58 → 58 | 55 → 55 | 0.66 → 0.70 | 29 → 26 | 17.5 → 18 |
| 10k | 85 → 85 | 75 → 75 | 1.16 → 1.22 | 31 → 31 | 17.5 → 18 |
| 100k | 88 → 87 | 77 → 76 | 1.89 → 1.77 | 32 → 32 | 17.8 → 17.6 |
| 1M | 142 → 138 | 110 → 121 | 6.70 → 6.17 | 31 → 31 | 17.5 → 17.6 |

Warm time increased 4–6ms. The 10k complete median increased 54ms, about 10%. Investigate secondary report scheduling if that persists. At 1M post-load memory rose 11 MB despite a lower peak. CPU is cumulative server time including startup. Post-load is sampled after scrolling, before cache expiry. Browser RSS, long-idle memory, system CPU utilisation, isolated chart paint and table-only scrolling were not measured. Small samples and background load prevent attributing speed gains to the redesign.

Desktop harness with real router and stub SDK, default profile only, three cold runs and six reopens. At 10k cold was 124 → 131ms, warm 17 → 18ms. At 1M cold was 205 → 195ms, warm 18 → 17ms. The selected profile covers a subset of each home. These numbers do not reproduce the [historical v0.9 benchmark](performance-report-v0.9.0.md) with 997,252 rows, indexed messages, 257ms backend, 1.1–1.3s desktop and 134 MB server peak. The [pilot](pilot-report.md) reconciled 2,214 successful main calls from eligible closed sessions against Hermes accounting. Neither historical result is a current acceptance test.

## Change map

- `tokenscope/web/` contains the standalone information architecture, visual tokens, charts, comparisons, links and lazy tools.
- `tokenscope/{breakdown,dashboard_data,webdash}.py` provide bounded call samples and session totals for standalone plus the 24-hour summary reuse.
- `dashboard/dist/` and `desktop/plugin.js` contain the embedded layouts and jump controls.
- Tests cover heading and section order, session identity, sample limits and missing values. Documentation covers both dashboard entry points, standards, captures and reproduction.

Rollback base is `9745b80`. Changes remain local and uncommitted. Switching branches alone can carry uncommitted edits along.
