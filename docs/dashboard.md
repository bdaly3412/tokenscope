# TokenScope dashboard plugin

A tab in the Hermes web dashboard (`hermes dashboard`, verified against v0.23.3) that shows what
`tokenscope.core.summary(db_path)` reports for the **current profile's** ledger:
`<HERMES_HOME>/tokenscope/ledger.sqlite3`. Plain JS against the host's `window.__HERMES_PLUGIN_SDK__`
(no build step, no bundled React), inheriting the host theme.

```
dashboard/
  manifest.json      tab /tokenscope, after Analytics; entry dist/index.js, css dist/style.css, api plugin_api.py
  plugin_api.py      GET /api/plugins/tokenscope/summary  (the only route)
  dist/index.js      page (SDK.React, SDK.components.Button/Badge, SDK.fetchJSON)
  dist/style.css     layout; reads the host's --midground / --color-* / --radius tokens
```

## Install (user plugin)

1. Make the repo's `dashboard/` folder appear as `<hermes root>/plugins/tokenscope/dashboard/`
   (copy it, or a junction: `mklink /J <root>\plugins\tokenscope\dashboard <repo>\dashboard`).
   The host scans `<root>/plugins/*/dashboard/manifest.json`.
2. Enable it, because the host refuses to import a user plugin's Python until it is allow-listed:
   ```yaml
   # config.yaml
   plugins:
     enabled:
       - tokenscope
   ```
3. Make `tokenscope` importable by the **dashboard process** (e.g. install the package into the Python that runs the
   dashboard, or add the repo to its `PYTHONPATH`). If it is not, the page says so (`unavailable`) instead of failing.
4. Restart the dashboard (a newly enabled plugin is also hot-mounted on first request).

Not verified: steps 1–4 against the real production install. Only a disposable isolated dashboard was used (below).

## What the page shows, and why

Available metrics: `requests`, `input_tokens`, `output_tokens`, `cached_input_tokens`, a `tasks` list, plus (from the real
core) `cache_write_tokens`, `reasoning_tokens` and `coverage`. There is no time series, cost, plan or quota, so there
are no time/cost views, and no tabs: one page, with sections that exist only when their data does.

| Section | Source | Shown when |
|---|---|---|
| Focal figure: input + output tokens, with a 4-way composition bar (uncached input, cache read, cache write, output) and legend with exact counts | `input/output/cached/cache_write` | input and output are valid; the cache split only if cached (+write) ≤ input |
| Fact row: requests, input/output per request, cache-read share, reasoning tokens | derived from the above | each fact only when its inputs are valid; otherwise `—` |
| Coverage note: "Not an account total", requests that reported usage, failed/auxiliary, attribution counts | `coverage` | present in the summary. The core marks its scope as observed Hermes completions only, so the page says so and that plan/quota/cost are not recorded |
| By task: sortable table, per-row meter on the sort column, attribution (explicit/inferred/unallocated) | `tasks` | the list is non-empty. Columns are discovered from the rows (label key `task_id`/`task`/…; up to six numeric columns) |

The bar encodes the four kinds by tone and texture (solid, diagonal hatch, dotted, bright solid), not hue, because
host themes are tints of one colour (Mono is grey); every segment is also labelled with its count and share.

## States (the API's `status`)

| status | meaning | page |
|---|---|---|
| `missing` | no ledger file for this profile | "No ledger yet", expected relative path, **no zeros** |
| `unavailable` | `tokenscope.core` not importable in the dashboard process | explains that |
| `error` | `summary()` raised or returned a non-object | generic message; only the exception *class name* is sent |
| `empty` | ledger exists, zero requests, no tasks | "Ledger is empty" |
| `partial` | a counter or `tasks` is absent/invalid, task rows were skipped/capped, or cached+write > input | banner listing each issue; invalid values become `null` and render `—`; dependent totals are withheld |
| `ok` | everything present and consistent | full page |

## Backend contract and safety

- `GET /api/plugins/tokenscope/summary` takes no parameters. Auth is the host's: every `/api/plugins/*` request needs the
  session token (loopback header or gated cookie); the page uses `SDK.fetchJSON`. POST/PUT/DELETE are not routed.
- The path is `get_hermes_home() / "tokenscope" / "ledger.sqlite3"`, resolved per request (profile-local). No request value
  (id, path, profile, task) reaches the filesystem or SQL. A symlinked ledger is treated as missing.
- The route checks the file exists **before** calling `summary()`, so a GET never creates the ledger or its directory.
- Payload: only the contract counters, `cache_write_tokens`, `reasoning_tokens`, a whitelisted `coverage`, and tasks
  flattened to scalars (strings cut to 200 chars, nested values/NaN dropped, at most 200 tasks). Never the plan/quota/cost
  placeholders, never absolute paths. Task ids are rendered as React text (escaped); nothing is injected as HTML.
- `input_tokens` is treated as the whole prompt, with cache read/write as parts of it (matches `core._usage`).

## Tests (`tests/test_dashboard_*.py`)

```
python -m pytest tests/test_dashboard_backend.py tests/test_dashboard_integration.py tests/test_dashboard_render.py
TOKENSCOPE_EVIDENCE=1 python -m pytest tests/test_dashboard_render.py   # keep screenshots
```

- `backend`: status taxonomy with the real `tokenscope.core` against a ledger built from invented hook payloads
  (synthetic ids, no prompts/paths); contract violations via injected fakes; no creation on missing; hostile tasks; cap; symlink.
- `integration`: starts the **real host app** (`hermes_cli.web_server.app` under uvicorn, v0.23.3 checkout) as a subprocess
  with a throwaway `HERMES_HOME`, a scrubbed environment (no inherited keys), a fixture session token, a free loopback port,
  and the host's own `HERMES_DISABLE_LAZY_INSTALLS=1`. Checks manifest discovery, asset serving, 401 without/with a wrong
  token, authenticated payload, parameter injection, write methods, missing-ledger-not-created.
- `render`: Playwright in that dashboard at 1440/1024/768/390, the missing/empty/ok states from the real backend and
  partial/unavailable/error via a route intercept fed by the backend's own `normalize()`; the host's Rosé/Mono/Cyberpunk
  themes; asserts no console errors, no sideways page scroll (only the table scrolls, inside its own region), and WCAG
  text contrast ≥ 4.5 on every text node, measured from computed colours.
- Skips cleanly when no Hermes checkout/interpreter is found (`HERMES_AGENT_DIR`, `HERMES_PYTHON`, `HERMES_SITE_PACKAGES`).
- Evidence: `tests/test_dashboard_evidence/*.png` (fixture data only; `-viewport` files include the host chrome).

Last run: 38 tests passing (19 backend, 6 integration, 13 render).

## Design direction (record)

Operate-type page inside a host that already owns type, palette, radius and navigation, so those are inherited, not
restyled. Directions weighed: (a) four KPI cards (rejected: equal weight, no focal point, card-in-card); (b) per-task ranked
bars as the hero (rejected: the dataset is mostly about how input splits across cache, and tasks can be empty);
(c) **chosen**: one dominant number, one composition bar that explains it, quiet facts, then a task table. Direction came from
the host's own pages and data semantics; no external reference products were inspected for this surface.

## Known limits and risks

- **Reads leave SQLite sidecars.** `core.reader` opens the ledger `mode=ro`; on a WAL database SQLite then creates
  `ledger.sqlite3-shm` / `-wal` next to it on the first read (observed). The ledger file itself is unchanged and nothing is
  created when it is absent, but a GET is not strictly side-effect-free on disk. Fixing it belongs in `core.reader`.
- **Unreported shows as 0 in tasks.** The core sums with `coalesce(..., 0)`, so a task whose requests reported no usage shows
  zeros in the table; only the global coverage line ("N of M requests reported usage") reveals it. The page cannot tell them apart.
- **Host CSS.** `--color-foreground`, `--color-background` and `--radius-lg` are not real custom properties in the host
  (empty at runtime); the stylesheet uses `--midground`, `--color-primary/card/border/ring` and `--radius`. A host
  redesign of those tokens would need a CSS update.
- Task columns are discovered from row keys: a new numeric key from the core appears automatically, up to six columns.
- The host shows a telemetry-consent banner that wraps badly at 390px; the render tests dismiss it in the throwaway home. Not ours to fix.
- Not tested: `plugins.isolation: host` mode, secondary profiles via `?profile=`, a ledger with more than 200 tasks in a real browser,
  keyboard walk-through by a human (sort buttons and the scroll region are native/focusable; focus styles are set but only the
  render-level checks above were run), and axe.
