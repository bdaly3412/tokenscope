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

Standalone mode defaults to **all sources** (the same as the CLI with no `--profile`): the local user owns all local data. The **Agents** picker in the header (one choice; the API takes one `source`) lists only ledgers that exist: `All agents` first, then agents with a call inside the selected date range, most recent first. Agents with no call in the range sit behind **Show all**; typing in the search box searches every ledger. Escape closes the picker; Down moves from the search box to the list. A click on an agent in the timeline's legend chooses it too. Screen readers are told the active scope. `?source=` on any API route narrows to one id from `/api/sources` (`default`, a Hermes profile name, or `agent:<name>`).

## Layout

[Design standard](../DESIGN.md) · [why it looks like this](dashboard-redesign.md)

| Part | What it answers |
|---|---|
| **Bar** | How old the figures are. Open it to see when each agent was last [brought up to date](commands.md#automatic-update). When that did not work for an agent, the bar names it and the list says why and what to run |
| **Lead** | Tokens in the range (reported input plus output; cache reads are part of input), the change against the period before or why there is none, and how full each agent's current chat is. When usage is missing it says "at least". When the range is longer than what is stored, a line says from which day on calls are stored |
| **Look at first** | The first finding by name, with a link to it. Empty when nothing was found or the evidence is missing |
| **Data line** | Whether these figures can be trusted for the chosen agent and range, with the reasons, what to do and, on request, everything `tokenscope health` shows ([rules](measurement.md#data-health)). It is open from the start when a ledger could not be read |
| **Timeline** | Usage by agent, cache use and sessions over the same UTC days, at least seven. Click a day, or use the day menu, to read it in the panel beside the lanes: agents, cache, sessions started and how it compares with your own baseline. The table of exact values and the unusual days (at least 14 days are compared) open below |
| **What to look at first** | The problems of `tokenscope optimise`, as the command line groups and orders them: evidence, then how directly you can act, then how many sessions. The first finding is on top with what to do; the related ones stand under it with their relation, and their sizes are not added. Each names the tool, model or agents it is about, as `tokenscope optimise` does; findings of one rule with the same advice share a row. **Why it is listed** has the rule, other explanations, trade-offs, how to check and the `--explain` command. Below them stands which agents' tool output was not checked |
| **Context** | The largest prompt taken apart, and which parts were sent again most. Part sizes are estimates. It reads session files, so it loads when you scroll to it |
| **Sessions** | The ten heaviest, with how each prompt grew. Open one to see every call that was kept, or compare two on one scale. Bars are in call order, not in time |
| **Before and after** | Choose the day you changed something. Equal numbers of full days on both sides are compared. A measure is left out when a call on either side did not report it. A difference is not a cause, and there is no verdict: [`experiment`](experiments.md#the-decision-date) gives one |
| **Tools and models** | Usage by model. The tool table and round trips are read when you open them |

A solid mark was measured by the provider and a hatched one was estimated. A dashed cap means "at least", a dashed outline "not reported", and an open bracket "not recorded". An orange mark is a cache rebuild and nothing else. The four agents with the most recorded calls have a colour of their own, and the rest share one.

The rolling ranges of the lead (the last 24 hours, 7 days and so on) and the UTC days of the timeline do not start at the same moment, so their sums can differ slightly.

Everything a mouse can do on a chart is also in a menu, a button or a table. Every disclosure is a native `<details>` element, so it opens with Enter or Space.

The page can be printed. It prints in light colours without its controls and says which agent and range it shows. Open what you want on paper first, and scroll to **Context** once, because it is read only when you get there.

## API

Standalone `sessions` groups by profile and session ID. Summaries add `tokens` (null per incomplete field), `cache_share` (paired reporting rows), and up to 48 `points` with ordinal, start UTC, model, input, output, cache read and write (`write` is null for a provider that never reports one). Longer sessions keep evenly spaced calls and the largest reported prompt, and also every cache rebuild, up to the 48 largest. `sizes` holds the largest prompt of every session for the timeline: `{sessions: [{session, profile, first_call, peak_prompt_tokens}], left_out, size_unknown}`, the 1,000 largest at most. Each covered day of `trend` adds `cache`: `read_units`, `rebuilds`, `rebuilt_tokens` and `rebuilt_units` (null when no call that day reported a cache write), `unknown_calls` (no known usage) and `rebuild_unknown_calls` (no known write, so each could be one more rebuild). The page then says "not reported" and draws a dashed outline below the cache line. Other clients keep the original response.

`POST /api/update` brings the ledgers up to date, waits 2 seconds at most and returns `{status, updates}`; `?force=1` (the Refresh button) also when that was done less than 60 seconds ago. All other routes are `GET /api/<route>?days=&source=` with the token header. Payloads are the ones in [dashboard-v2-api.md](dashboard-v2-api.md) (`trust health overview models sessions trend anomalies tools waste optimise recommendations context windows composition`), plus `status` and `scope: {source, label}`. `models` additionally carries `totals` (the headline sums) and `weights` (the default weighting, for the formula). Additive fields for the page: `anomalies.assessment` (`days` and `sessions`: `assessed`, `insufficient_history` or `nothing_to_assess`), `context.attention` (the chat a hand-off warning is about, or null) and `context.chats[].measured_at` (UTC), and per finding in `optimise` a `plain` card (`headline`, `observation`, `evidence`, `measured`; `about`: the tool, model, project or ledger ids it is about; `pattern`: the headline with `{name}` in place of the name, or null; `size`: its tokens or units, null when it counts something else) plus `reason`, `tradeoffs`, `cause` and `alternatives`; `optimise.order` says how cards are ordered. Each day of `trend` adds `agents` (`{id: {calls, weighted, weighted_unknown_rows}}`) and `cache` (`{read_units, rebuilds, rebuilt_tokens, rebuilt_units, unknown_calls}`). `composition` is for this page only: `{days, sources: [{source, profiles, sessions, components, unexplained, largest_request, support}]}`, the parts of [composition](composition.md) that the Context section draws. `refresh=1` bypasses the cache.
`/api/sources` returns `{status, sources: [{id, kind: "hermes-profile"|"agent", label, calls, first_call, last_call}], updates}`: counts, UTC times and the state of [each update](dashboard-v2-api.md#updates-standalone-only).

`status`: `ok`; `missing` (no ledger for the scope: shown as how-to-get-data, never as zeros); `error` (+ `issues`). `unavailable`, `partial` and `empty` from the Hermes tab are not used here: the builders run in-process, and a window with no calls is an `ok` payload with `calls: 0` that the page words as "no calls in this window".

Payloads are cached 30 s per route, source and range (bounded, single-flight, `tokenscope/ttlcache.py`); an older payload is served for up to 5 more minutes while one background refresh recomputes it, and the bar says how old the figures are. The Refresh button brings the ledgers up to date, then asks for fresh data. Ledger scans are shared by the routes of one page load, and so is what each transcript file said, until the file changes; both are dropped 5 s after the last route. One answer is computed at a time, those that read no tool output first. An answer the page no longer waits for (a new range, a reload) is not started.
## What is measured and what is estimated

- **Measured**: calls, input / output / cache-read / cache-write tokens, cache rebuilds (calls that wrote >= 30K cache tokens), context size: counts as the provider reported them to the ledger. A call that did not report a field is *unknown* and shown as a dash or in words, never as 0. For cache rebuilds that includes calls of a provider that only ever sends 0 cache writes, as Codex does. Days before the ledger started are drawn as open brackets, not as empty days.
- **Estimate**: weighted units (a proxy that weights token classes; **not billing**), tool-result tokens (characters / 4), re-read exposure (an upper bound when no compression boundary is detected), and any finding whose evidence level is not `observed`/`measured`.
- No dollar amounts and no savings claims anywhere. No prompts, replies, tool arguments, file paths or raw session ids: sessions are 8-character hashes.

## Limits

The context status shows each agent's latest main chat as of the last update ([rules](context-alert.md#context-status)); an open, visible page asks for it again every 10 seconds. A ledger keeps 7 days by default (`TOKENSCOPE_RETENTION_SECONDS`), or 90 for calls ingested from agent files. When a range is longer than what is stored, the lead says from which day on calls are stored. The page needs a current evergreen browser (ES modules, `fetch`, CSS grid).
