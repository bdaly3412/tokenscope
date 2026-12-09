# TokenScope dashboard tab (v2)

A tab in the Hermes web dashboard (`hermes dashboard`, verified against v0.23.3) that answers two questions in a
10-second read: **what is using my allowance**, and **what should I change**. Plain JS against the host's
`window.__HERMES_PLUGIN_SDK__` (no build step, no bundled React), inheriting the host theme. Data comes from the JSON
routes in [`dashboard-v2-api.md`](dashboard-v2-api.md); all numbers are weighted units (`proxy, not billing`) or
estimates. No dollar amounts, no savings claims.

```
dashboard/
  manifest.json      tab /tokenscope, after Analytics; entry dist/index.js, css dist/style.css, api plugin_api.py
  plugin_api.py      /overview /tools /waste /context /windows /recommendations (+ legacy /summary, no UI)
  dist/index.js      page (SDK.React, SDK.components.Button, SDK.fetchJSON)
  dist/style.css     layout; reads the host's --midground / --background / --color-* / --radius tokens
```

## Page, top to bottom

| Section | Route | Notes |
|---|---|---|
| **What to do first**: recommendation #1 large (title, evidence numbers, action), ranks 2-5 listed below | `recommendations?days=7` | badge **Measured** (filled) or **Estimate** (dashed outline); a `≤` marks an upper bound |
| **Context in your latest chat**: % of the 160K cap, OK / Hand off soon / Hand off now, profile, token counts | `context` | meter has ticks at 75% (120K) and 94% (150K); unknown shows `—`, never 0% |
| **Usage**, Today / This week toggle: calls, weighted units, change vs previous period; by model, profile, project | `overview?days=7` | project shares are computed from weighted units; home-folder sessions read "no project (home folder)"; no earlier period reads "No earlier data to compare" |
| **Tools that get re-read**: top tools and terminal command families by re-read estimate; **CCE calls: N** | `tools?days=7` | re-read = result size × later turns, `≤` when no compression boundary capped it; "How these are estimated" holds the API's own notes |
| **Waste found**: what, tokens (≈), count, worst, fix; `heuristic` tag where the API says so | `waste?days=7` | |
| **Subscription windows** per route (5h, week) | `windows` | `Limit unknown.` plus the highest seen when `limits.json` has no entry; with a limit: used of limit, %, meter, and "25% is reserved for interactive use" |

The v1 token-summary UI (composition bar, per-task table) was folded away: it listed everything and answered neither
question. `GET /summary` and its backend tests remain, unused by the page.

## States

Each section loads, fails and empties independently. Loading: "Loading …". HTTP/network failure: "Could not reach the
dashboard". Payload `status: unavailable` (tokenscope not importable): "not installed where the dashboard runs" (plus one
page-level notice when recommendations and usage both say so). `status: error`: "could not be computed". Empty: a plain sentence
per section. Refresh re-requests everything.

The page asks for `?profile=` (empty) on every call. The host otherwise appends the profile chosen in its switcher, which
would filter the API to that one profile; the tab is about the whole machine.

## Install (user plugin)

1. Make the repo's `dashboard/` folder appear as `<hermes root>/plugins/tokenscope/dashboard/`
   (copy, or junction: `New-Item -ItemType Junction -Path <root>\plugins\tokenscope\dashboard -Target <repo>\dashboard`).
   The host scans `<root>/plugins/*/dashboard/manifest.json`. (`<root>/plugins/tokenscope/` may already hold the
   ledger hook plugin; the `dashboard/` folder sits beside it.)
2. `tokenscope` must be in `plugins.enabled` in `config.yaml`, because the host refuses to import a user plugin's Python until allow-listed.
   The hook plugin of the same name normally put it there already.
3. The **dashboard process must be able to import `tokenscope`**. Hermes runs its own managed Python (3.14 venv
   under `<root>/installs/*/environments/*/venv`), not the system Python where `pip install -e` put the package.
   `plugin_api.py` appends the repo root (`dashboard/..`, resolved through the junction) to `sys.path` when it is
   a source checkout, so nothing needs installing into the host's venv. With a plain *copy* of `dashboard/` that fallback finds nothing: install tokenscope
   into the host's Python, or use a junction.
4. Restart the dashboard. Open it as the profile whose Hermes root holds your profiles (the default profile), or any profile: the API walks `<root>/profiles/*`.

## Tests

```
python -m pytest tests/test_dashboard_backend.py tests/test_dashboard_integration.py tests/test_dashboard_v2.py tests/test_dashboard_render.py
TOKENSCOPE_EVIDENCE=1 python -m pytest tests/test_dashboard_render.py   # keep element screenshots (git-ignored)
```

- `render` (Playwright, real isolated host, `hermes_cli.web_server.app`): v2 routes are intercepted with invented
  payloads in the API-doc shape; asserts content per section, the Today/This week toggle and keyboard reach, ok / empty /
  unavailable / error / unreachable states, limit known vs unknown, context statuses, three host themes, no console errors,
  no sideways scroll at 1440/1024/768/390, and WCAG contrast >= 4.5 on text elements (it caught raw red at 4.26 on the card). One test uses the real, unmocked routes.
- `backend` / `integration` / `v2`: unchanged contracts: `/summary` taxonomy, host auth, no creation on GET, and the six v2 routes.
- Element screenshots of the tab are cut at the viewport by the host's inner scroll container; use a tall viewport for full-page shots.

## Known limits

- Context % reflects the newest main call across all profiles, which may be the session you are in right now.
- Recommendations, tools and waste are fixed at 7 days; only the usage block follows the toggle.
- Evidence labels for unknown keys are humanised from the key name; a new rule in the API shows up as raw numbers until a label is added to `EVID` in `index.js`.
- Not tested: `plugins.isolation: host` mode, a screen reader, axe, and the host's real multi-profile switcher beyond ignoring it.
- Reads leave SQLite `-shm` sidecars next to each ledger (WAL, `mode=ro`); a GET is not strictly side-effect-free on disk.
