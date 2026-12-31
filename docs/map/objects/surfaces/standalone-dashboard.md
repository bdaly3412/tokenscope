---
type: object
universe: live
status: verified
verified: 2026-12-26 514bcda
title: standalone-dashboard
description: Loopback-only local web page over every ledger (tokenscope dashboard).
files: [tokenscope/webdash.py, tokenscope/web]
tests: [tests/test_webdash.py, tests/test_dashboard_page.py, tests/test_dashboard_simple.py, tests/test_roundtrip.py, tests/test_dashboard_load.py]
---

# standalone-dashboard

`tokenscope dashboard` in the CLI, `webdash` in code: an HTTP server plus static files, with no Hermes dependency.

## Why this shape

It serves private usage data on a local port, so hardening is in the server, not the page. Payloads come from the same builders as the Hermes tabs.

## Shape

- Routes, default days and cacheability: `tokenscope/webdash.py:ROUTES`, plus `sources` in `tokenscope/webdash.py:Service.handle`.
- Binds 127.0.0.1 (`tokenscope/webdash.py:Server`); Host, Origin, token and method checks are in `tokenscope/webdash.py:_Handler`. The API header is `tokenscope/webdash.py:TOKEN_HEADER`; the CSP is `tokenscope/webdash.py:CSP`.
- The one write is `POST /api/update`: token, own `Origin`, no body, no path or agent (`tokenscope/webdash.py:Service.update`). It runs `tokenscope/refresh.py:update`. GET never writes. The bar shows how it went (`tokenscope/web/app.js:drawAge`).
- Static files are read once at start into a name table: `tokenscope/webdash.py:Server.__init__`.
- Caching is stale-while-revalidate (`tokenscope/webdash.py:CACHE_TTL`, `tokenscope/webdash.py:CACHE_STALE`); `context` is never cached.
- One answer at a time, routes without tool output first (`tokenscope/dashboard_data.py:HEAVY`, `tokenscope/fanout.py:Turns`); the Hermes tab does the same. A caller that closed its connection is not computed for (`tokenscope/webdash.py:_Handler`). Transcripts are kept per file while scans are shared (`tokenscope/sources.py:file_cache`).
- `source=` must match a known ledger name; default is all of them.
- The page: `tokenscope/web/index.html:sec-ctx` holds structure, `tokenscope/web/app.js:SECTIONS` the DOM wiring, `tokenscope/web/app.css` the tokens. Data is inserted as text, not markup. A chart is drawn by `tokenscope/web/app.js:drawNew` when its section is put on the page, and by the observer only when its width changes. The days are one state (`tokenscope/web/app.js:tl`), read by three lanes and the day panel.
- `composition`, `tools` and `health` are slow, so the page asks for them only when their part is in view or opened (`tokenscope/web/app.js:prepareContext`, `prepareTools`, `renderData`).
- Fields only this page gets are opt-in: `tokenscope/breakdown.py:trend_report` (`detail`) and `sessions_report` (`profile_calls`).
- Its section order and nav labels are its own (`tokenscope/web/index.html:sec-trend`); only the two Hermes pages mirror each other. [DESIGN.md](../../../../DESIGN.md) agrees.

## Connected to

- **owns:** `tokenscope/web` files and the HTTP layer.
- **owned-by:** [cli](cli.md).
- **joins:** [hermes-tabs](hermes-tabs.md) through `dashboard_data` and `TTLCache`.
- **looks-like-but-is-not:** `dashboard/` is the Hermes tab, not this page.

## If you change this

- **Hits:** wheel packaging (`pyproject.toml:web/*`; a new file type also needs `tokenscope/webdash.py:TYPES`, a subfolder is not loaded); the `dashboard` [shared skill](agent-plugins.md), which describes the page.
- **Does not hit:** `dashboard/dist/index.js:TokenScopePage` and `desktop/plugin.js:TokenScopePage`; `dashboard/plugin_api.py:router`, a separate HTTP layer with its own cache.
- **Look at it:** `scripts/preview_dashboard.py:bundle` puts the page and one home's payloads in a single file. It replaces the script and style tags of `index.html` and the `location.search` lookup in `app.js` by exact text. `scripts/design_tokens.py:problems` checks the colours in [DESIGN.md](../../../../DESIGN.md), and `tests/test_dashboard_page.py` that `app.css` has the same ones. That test runs the whole script under Node with `tests/dashboard_dom.js` as the browser: a DOM method or selector new to the page may have to be added there.

## Surfaces

| Surface | Role |
|---|---|
| Browser | reads |
| Ledgers | read; written by the [automatic update](../ingest/hooks-and-init.md) |
| Temp dir | writes a one-run launcher page holding the URL |
