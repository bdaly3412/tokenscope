# Contributing

Thanks for helping. Issues and pull requests are welcome.

## Ground rules

These keep TokenScope safe to install. Pull requests that break them will be asked to change:

1. **Standard library only** at runtime. Test-only dependencies (`pytest`, `fastapi`, `httpx`) are fine.
2. **Observe only.** Never modify a Hermes request, response, route or config, and make no model or network calls.
3. **Unknown is not zero.** A missing usage field stays `NULL` and is shown as unknown.
4. **No money claims.** Numbers are a proxy, not billing; do not add dollar or savings figures.
5. **Hooks must not block.** Anything on the request path returns immediately; slow work goes to a background thread.
6. User-facing text addresses "you" or "the user", never a specific person.

## Setup

```bash
git clone https://github.com/bdaly3412/tokenscope && cd tokenscope
python -m pip install pytest fastapi httpx
python -m pytest -q
```

To check against a real Hermes install (Hermes v1.0+), set `TOKENSCOPE_HERMES_SOURCE` to the Hermes source folder and `TOKENSCOPE_HERMES_PYTHON` to its Python before running pytest; otherwise those tests skip. Also run:

```bash
hermes plugins validate .
```

## Layout

| Path | What |
| --- | --- |
| `__init__.py`, `plugin.yaml` | Hermes plugin entry: registers hooks, the context alert and `hermes tokenscope` |
| `tokenscope/` | Core ledger, observer, reports and the CLI (`python -m tokenscope`) |
| `dashboard/` | Dashboard tab: `manifest.json`, read-only API `plugin_api.py`, prebuilt `dist/` (no build step) |
| `desktop/plugin.js` | Desktop-app tab (plain ESM, no build step) |
| `tests/` | `test_release_ready.py` guards the install layout |
| `docs/` | Design notes and evidence; see `docs/README.md` |

## Pull requests

Keep them small and focused, add a test for any behaviour change, and add a line to `CHANGELOG.md` under an `Unreleased` heading.
