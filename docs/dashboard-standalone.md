# Standalone dashboard (`tokenscope dashboard`)

A local web page over every ledger TokenScope can read: Hermes profiles and `agent:<name>` ledgers (Claude Code, Codex, any SDK/OTLP agent). It does not need Hermes. The Hermes dashboard tab has its own navigation. Both use shared builders (`tokenscope/dashboard_data.py`) and the same payload shapes ([dashboard-v2-api.md](dashboard-v2-api.md)).

```
tokenscope dashboard [--home HOME] [--port N] [--no-open] [--days N]
```

It prints a URL such as `http://127.0.0.1:53124/?token=...` and opens it in your browser (`--no-open` to only print). `--port 0` (default) picks a free port. `--days` is the range the page opens with (1-90, anything else is rejected; the page also clamps `?days=` to 1-90). Ctrl-C stops it. Import data first if the page is empty: `tokenscope init`. After that the dashboard [brings those agents up to date](commands.md#automatic-update) when it starts, when the page opens and when you press Refresh; the page says when each was last brought up to date. `--no-ingest` switches this off.

## Security model

The server is meant for one person on one machine. It never changes an agent's files. Its one request that writes brings TokenScope's own ledgers up to date.

| Control | What it does |
|---|---|
| Loopback only | Binds `127.0.0.1`; there is no option to bind anything else. |
| Per-run token | `secrets.token_urlsafe(32)`, new on every start. The page needs `?token=` in its URL; every `/api/*` request needs it as the `X-TokenScope-Token` header (the page's script reads it from its own URL). Wrong or missing: HTTP 403. Compared in constant time. Static `app.js` and `app.css` hold no data and need no token. |
| Host check | `Host` must be `127.0.0.1:<port>` or `localhost:<port>`, so a DNS-rebinding page cannot read it. A present `Origin` must be the same origin. |
| Methods | GET and HEAD, which never write, and `POST /api/update`; everything else is 405. No CORS headers are ever sent, so other sites cannot read responses. |
| The write | `POST /api/update` needs the token header, an `Origin` header that is the dashboard's own (a missing one is refused, since browsers always send it with a POST), and no body. A `Sec-Fetch-Site` header must say `same-origin`. Another site does not know the token, and to send the header at all its browser must first ask with `OPTIONS`, which is refused. The request takes no path or agent name: the server reads only folders the home has already ingested. |
| Browser policy | `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; ...; frame-ancestors 'none'` (no inline script or style, no external fonts, CDNs or requests), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on the API. |
| Nothing from a request becomes a path | Static files are looked up by name in a table of the three shipped files (`/static/../x` is 404). `source=` is compared with the list of known ledgers and never used as a path; an unknown value is `400 {"status":"error","issues":["unknown source"]}`. |
| Logging | The request line is never logged (the page URL carries the token). Only the start-up banner is printed. |
| Errors | Always a JSON body with `status` and the exception class name only (`"models raised RuntimeError"`), never a traceback or HTTP 500 from a builder. |

The browser is opened on a private redirect file (a `0600` file in a `0700` temp directory, deleted when the server stops), so the token is never on a browser's command line (visible to other local users in `ps`/`/proc`). The page reads the token from its URL once, keeps it in the tab's `sessionStorage` (a reload in the same tab still works) and removes it from the address bar with `history.replaceState`, so it is not written to browser history by the page itself. The full URL is still printed to your terminal, and the first navigation (the redirect) may be recorded by the browser; the token is worthless after the server stops. Snap and Flatpak browsers (for example Ubuntu's default Firefox) cannot read files in `/tmp` and show "file not found": open the printed URL instead, or start with `--no-open`. A request line must be read within 5 s of connecting or the connection is closed (slow-client protection). Anyone who can run code as you on this machine can read your ledgers directly anyway; the token and Host check exist to stop *web pages* and other local *users* from reading the API, not to defend against your own account.

## Scope

Standalone mode defaults to **all sources** (the same as the CLI with no `--profile`): the local user owns all local data. The **Agents** picker in the header (one choice; the API takes one `source`) lists only ledgers that exist: `All agents` first, then agents with a call inside the selected date range, most recent first. Agents with no call in the range sit behind **Show all**; typing in the search box searches every ledger. Escape closes the picker; Down moves from the search box to the list. The active scope is repeated under the header ("Showing all agents · last 7 days"). `?source=` on any API route narrows to one id from `/api/sources` (`default`, a Hermes profile name, or `agent:<name>`).

## Layout

See [design standards](../DESIGN.md) and [validation](dashboard-redesign.md).

- **Consumption** shows reported input plus output when both are complete. Reads are part of input. Select an agent in the source ranking to narrow the whole report. Use the day selector or a bar for exact UTC bucket values. The daily chart always includes at least seven calendar days. The overview uses rolling windows.
- **Diagnosis** keeps urgent live hand-offs visible above consumption. Findings follow engine order by evidence, actionability and breadth. Expand **Why am I seeing this?** for alternatives, scope, trade-offs and verification. Related links open the corresponding report in the current scope. They do not identify individual causal calls.
- **Session explorer** compares any two of the ten highest weighted sessions. The charts share a token scale. Select a bar or use the call menu. Each chart runs from its own first to last observed call. Elapsed time, task quality and price cannot be inferred from width.
- **Tool exposure** loads on expansion. **Anomalies and reuse** shows baseline coverage (at least 14 days requested) and daily cache-read share. No assessment means insufficient evidence.

Every disclosure is a native `<details>` element, so it opens with Enter or Space and is announced as expanded or collapsed.

Above all figures, **Can you trust these figures?** says the data state for the chosen agent and period, with its reasons, what to do, and everything `tokenscope health` shows ([rules](measurement.md#data-health)).

## API

Standalone `sessions` groups by profile and session ID. Summaries add `tokens` (null per incomplete field), `cache_share` (paired reporting rows), and up to 48 `points` with ordinal, start UTC, model, input, output, cache read and write. Longer sessions retain 47 evenly spaced call indices plus the largest reported prompt, deduplicated. Other clients keep the original response.

`POST /api/update` brings the ledgers up to date, waits 2 seconds at most and returns `{status, updates}`; `?force=1` (the Refresh button) also when that was done less than 60 seconds ago. All other routes are `GET /api/<route>?days=&source=` with the token header. Payloads are the ones in [dashboard-v2-api.md](dashboard-v2-api.md) (`trust health overview models sessions trend anomalies tools waste optimise recommendations context windows`), plus `status` and `scope: {source, label}`. `models` additionally carries `totals` (the headline sums) and `weights` (the default weighting, for the formula). Additive fields for the page: `anomalies.assessment` (`days` and `sessions`: `assessed`, `insufficient_history` or `nothing_to_assess`), `context.attention` (the chat a hand-off warning is about, or null) and `context.chats[].measured_at` (UTC), and per finding in `optimise` a `plain` card (`headline`, `observation`, `evidence`, `measured`) plus `reason`, `tradeoffs`, `cause` and `alternatives`; `optimise.order` says how cards are ordered. `refresh=1` bypasses the cache.

`/api/sources` returns `{status, sources: [{id, kind: "hermes-profile"|"agent", label, calls, first_call, last_call}], updates}`: counts, UTC times and the state of [each update](dashboard-v2-api.md#updates-standalone-only).

`status`: `ok`; `missing` (no ledger for the scope: shown as how-to-get-data, never as zeros); `error` (+ `issues`). `unavailable`, `partial` and `empty` from the Hermes tab are not used here: the builders run in-process, and a window with no calls is an `ok` payload with `calls: 0` that the page words as "no calls in this window".

Payloads are cached 30 s per route, source and range (bounded, single-flight, `tokenscope/ttlcache.py`); an older payload is served for up to 5 more minutes while one background refresh recomputes it, and the page then shows "cached Ns ago". The page's Refresh button brings the ledgers up to date, then asks for fresh data. Ledger scans are shared by the routes of one page load and dropped 5 s after the last one.

## What is measured and what is estimated

- **Measured**: calls, input / output / cache-read / cache-write tokens, cache rebuilds (calls that wrote >= 30K cache tokens), context size: counts as the provider reported them to the ledger. A call that did not report a field is *unknown* and shown as `-` with "n calls did not report this", never as 0. Days before the ledger started are drawn as gaps in the trend, not as empty days.
- **Estimate**: weighted units (a proxy that weights token classes; **not billing**), tool-result tokens (characters / 4), re-read exposure (an upper bound when no compression boundary is detected), and any finding whose evidence level is not `observed`/`measured`.
- No dollar amounts and no savings claims anywhere. No prompts, replies, tool arguments, file paths or raw session ids: sessions are 8-character hashes.

## Limits

The context status shows each agent's latest main chat as of the last update ([rules](context-alert.md#context-status)); an open, visible page asks for it again every 10 seconds. A ledger keeps 7 days by default (`TOKENSCOPE_RETENTION_SECONDS`), or 90 for calls ingested from agent files. When a range is longer than what is stored, the line under the totals says from which day on calls are stored. The page needs a current evergreen browser (ES modules, `fetch`, CSS grid).
