---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: hermes-tabs
description: Hermes web tab and desktop tab, their read-only API, and the shared payload builders.
files: [tokenscope/dashboard_data.py, tokenscope/ttlcache.py, dashboard, desktop/plugin.js]
tests: [tests/test_dashboard_backend.py, tests/test_dashboard_cache.py, tests/test_dashboard_profile_scope.py, tests/test_dashboard_v2.py, tests/test_dashboard_integration.py, tests/test_dashboard_render.py, tests/test_desktop_plugin.py, tests/test_use_api_behaviour.py, tests/test_hermes_tabs.py, tests/test_optimise.py, tests/test_ttlcache.py, tests/desktop/runtime-registration.test.tsx]
---

# hermes-tabs

Two front ends Hermes loads (web "tab" in `dashboard/`, desktop page in `desktop/plugin.js`) over one FastAPI router.

## Why this shape

The hosts ship the two halves separately and there is no build step, so the page code exists twice. The router takes no path from a request and reports only the active profile unless the host authorises more.

## Shape

- Manifest: `dashboard/manifest.json:plugin_api.py`; Hermes mounts `dashboard/plugin_api.py:router` at `/api/plugins/tokenscope/`.
- `dashboard/plugin_api.py:_load_sibling_package` imports this checkout's `tokenscope`, replacing any other copy, without touching `sys.path`.
- Scope: `dashboard/plugin_api.py:_resolve_scope`; combined needs `dashboard/plugin_api.py:COMBINED_ENV`.
- Caching and errors: `dashboard/plugin_api.py:_v2`; `context` is never cached.
- Builders: `tokenscope/dashboard_data.py:overview`, `tokenscope/dashboard_data.py:optimise` and neighbours; the cache is `tokenscope/ttlcache.py:TTLCache`.
- Both pages define `dashboard/dist/index.js:TokenScopePage` / `desktop/plugin.js:TokenScopePage`, with the same section order and nav labels. Styles are separate: `dashboard/dist/style.css` and `desktop/plugin.js:CSS`.

## Connected to

- **owns:** the router, both pages, the payload builders.
- **owned-by:** Hermes (mounts and loads them).
- **joins:** [standalone-dashboard](standalone-dashboard.md), [mcp](mcp.md), [context-alert](context-alert.md) thresholds.
- **looks-like-but-is-not:** `tokenscope/web` is the standalone page.

## If you change this

- **Hits:** page logic, order or labels: edit both pages (`tests/test_hermes_tabs.py` fails when they say different things; `tests/test_desktop_plugin.py` and `tests/test_use_api_behaviour.py` also check both). A builder's payload may reach both pages, standalone and MCP. `TTLCache`: this router, the standalone server and the shared scans in `tokenscope/sources.py`. The installed desktop `plugin.js` may be a copy to re-sync (`docs/dashboard.md:desktop-plugins`). `dashboard/manifest.json` carries a release version.
- **Does not hit:** `tokenscope/web/app.js:SECTIONS` for a change to the Hermes pages. A route added here does not appear in `tokenscope/webdash.py:ROUTES`, or the reverse.

## Surfaces

| Surface | Role |
|---|---|
| Hermes web dashboard, desktop app | read |
| Profile ledgers | read only |
