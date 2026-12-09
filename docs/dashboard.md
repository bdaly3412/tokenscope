# TokenScope dashboard tab (v2)

A tab in the Hermes web dashboard (`hermes dashboard`, verified against v0.23.3) that answers two questions in a
10-second read: **where is my Hermes usage going** (a proxy, not quota or billing), and **what should I change**. Plain JS against the host's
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
| **Context left in your chats**: the `default` profile's main chat ("your main chat") large, then up to two other profiles' latest chats; % of the cap, OK / Hand off soon / Hand off now, age of the last call. When the main chat is at hand-off it leads the page (above What to do first) with a bold "Do this:" and its duplicate recommendation is dropped | `context` | cap, ticks and the 75% / 94% text come from the payload (`cap`, `handoff_soon`, `handoff_now`); unknown shows `—`, never 0% |
| **What to do first**: ranked by a fixed priority; #1 large, others compact; each has a bold one-line **Do this:** and secondary numbers | `recommendations?days=7` | **✓ Measured** (filled) vs **≈ Estimate** (dashed, italic); an upper bound reads **up to N** with a one-line note that it can exceed total usage |
| **Usage**, Last 24 hours / Last 7 days toggle (default 7 days, to match the sections around it): calls, weighted units, change with both numbers (neutral colour: no threshold is defined); by model, profile, project (all percent) | `overview?days=7` | home-folder sessions read "no project (home folder)"; no earlier period reads "no earlier data to compare" |
| **Tools that get re-read**: top tools and terminal command families by re-read estimate; **CCE (code search) calls: N** | `tools?days=7` | re-read = result size × later turns, *up to* when no compression boundary capped it; "How these are estimated" holds the API's own notes |
| **Other waste found** (kinds already in What to do first are not repeated): what, tokens (≈), count, worst, fix; `heuristic` tag where the API says so | `waste?days=7` | |
| **Subscription windows** per route (5h, week) | `windows` | used and highest seen; one "Limit unknown for N windows" line with the `tokenscope/limits.json` hint instead of one per window; with a limit: used of limit, %, meter, and the reserve (a dash-style "not reported" when the payload has none) |

The v1 token-summary UI (composition bar, per-task table) was folded away: it listed everything and answered neither
question. `GET /summary` and its backend tests remain, unused by the page.

## States

Each section loads, fails and empties independently. Loading: "Loading …". HTTP/network failure: "Could not reach the
dashboard". Payload `status: unavailable` (tokenscope not importable): "could not be loaded where the dashboard runs (<exception class>)" (plus one
page-level notice when recommendations and usage both say so). `status: error`: "could not be computed". Empty: a plain sentence
per section. Refresh re-requests everything.

The page sends `all=1` on every call. The server lets `all` win over any `?profile=` the host appends from its switcher,
and returns the scope it used (`scope`); the header shows that ("All profiles on this machine" / "Profile X only").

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
