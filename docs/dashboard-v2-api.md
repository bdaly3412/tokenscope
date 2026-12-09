# Dashboard v2 API (backend contract)

Mounted by Hermes at `/api/plugins/tokenscope/`; same host auth as `/summary` (unchanged, still this profile's ledger only). All routes are GET, read-only, aggregate **all profiles** (excluding `ts-pilot`), and accept `?profile=NAME` (must be a known profile name, else `status:"error"` with `profiles:[...]`) and, where marked, `?days=N` (default 7, clamped 1..90). Responses are cached 30 s per (route, profile, days). Weighted numbers are `label: "proxy, not billing"`; no dollars, no savings claims; no prompts, replies, tool arguments or raw session IDs (8-char sha256 prefixes only).

Every payload has `status`: `ok` | `error` (+`issues`) | `unavailable` (tokenscope not importable). Code: `tokenscope/dashboard_data.py`; routes: `dashboard/plugin_api.py`.

| Route | Shape |
|---|---|
| `/overview?days` | `{label, week_days, today, week}`; each period `{calls, weighted, prev_weighted\|null, change_pct\|null, by_model:[[name,pct]], by_profile:[[name,pct]], by_project:[[name,weighted]]}` |
| `/tools?days` | `{days, note, terminal_note, tool_results, bounded_results, cce_calls, cce_calls_terminal, cce_calls_mcp, tools:[{tool, calls, result_tokens, reread_tokens, max_result_tokens, upper_bound_calls, upper_bound:bool}], terminal_families:[{family, calls, result_tokens, reread_tokens, upper_bound_calls, upper_bound}]}`. Result tokens = chars/4 (estimate); `upper_bound` = no compression boundary seen, re-read is an upper bound. Family = first command word only |
| `/waste?days` | `{days, heuristic_note, estimate_note, findings:[{what, kind, count, tokens, worst, heuristic:bool, fix}]}` sorted by tokens |
| `/context` | `{status: ok\|handoff soon\|handoff now\|unknown, context_tokens\|null, cap, pct\|null, session, profile}` (newest main call; handoff >=120K / >=150K of 160K) |
| `/windows` | `{label, interactive_reserve, note, routes:{<provider>:{"5h"\|"week":{used, peak_in_data, limit, pct_of_limit, background_budget_pct}}}}`; `limit`/`pct_of_limit`/`background_budget_pct` are the string `"unknown"` when `limits.json` has no entry |
| `/recommendations?days` | `{days, label, note, recommendations:[{rank, title, evidence:{...numbers}, action, confidence: "measured"\|"estimate"}]}`, at most 5 |

Recommendation rules (deterministic, measured data only; ranked by evidence tokens): home-folder share of weighted units > 50%; latest context >= 120K; idle-gap cache rebuilds; repeated file reads; results >= 20K tokens; one tool > 40% of re-read tokens (and >= 100K). `measured` = ledger counts; `estimate` = chars/4 results or upper-bound re-read.

CLI: `tokenscope tools --terminal` adds terminal families (JSON always includes them) and a `cce calls` line (terminal `cce` + `mcp:cce`).
