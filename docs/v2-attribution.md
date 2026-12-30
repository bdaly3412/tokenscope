# TokenScope v2: where usage goes

Report-only, stdlib-only, zero model calls, no network. Hermes data is opened read-only (`mode=ro`) and a missing source is skipped.
Weighted numbers are **proxy, not billing**; no dollar figures. Output never contains prompts, replies or raw session IDs (8-char sha256 prefixes only).
Every command aggregates all profile ledgers (`<home>/tokenscope` plus `<home>/profiles/*`, excluding the `ts-pilot` fixture) unless `--profile NAME` (repeatable) is given. `--home` or `$TOKENSCOPE_HOME` overrides `%LOCALAPPDATA%/hermes`. Add `--json` to any command below. Run as `tokenscope ...` (installed entry point `tokenscope.cli:main`) or `python -m tokenscope ...`.

| Command | What it shows |
|---|---|
| `tokenscope tools [--days N]` | Per tool / MCP server (`mcp:<server>`): calls, result tokens, re-read tokens, ranked by re-read |
| `tokenscope projects` | Raw and weighted cost per project (git root, else cwd) and per delegation tree (hub + children, across profiles). Sessions started in the home folder are `no project (home folder)`. A one-line `unmatched sessions: N` appears only when N>0 (ledger rows whose session is in no `state.db`) |
| `tokenscope waste [--threshold 20000]` | (threshold applies to both the large-result finding and the unreferenced heuristic, `>=`) Repeated `read_file` of one path in a session; results over the threshold; **heuristic** large results never referenced again; idle-gap (>5 min) cache rebuilds |
| `tokenscope windows [--limit-5h U --limit-week U]` | Weighted units in the rolling 5h / 7d window per route (ledger `provider`). Limits come from `--limit-*` flags (all routes) or `limits.json` (per route); otherwise `unknown`, never guessed. The 25% interactive reserve is applied to the limit; `today`/`week` print it as `background budget used` |
| `tokenscope today` / `week [--calendar]` | Last 24h / 7d (rolling), or with `--calendar` the local calendar day / Monday-start week so far, compared with the same elapsed span of the previous day/week: top model, profile, project, tool, waste, change vs the previous period, windows, one `FIRST:` line |
| `tokenscope context [--profile P]` | One line: context of the most recent main call across profiles (or `--profile`), with its profile name, vs the 160K cap. Context = total prompt (the ledger's `input_tokens` is already uncached + cache read + cache write; verified on real data, cache read never exceeds it). `ok`, `handoff soon` (>=120K), `handoff now` (>=150K) |

## Data actually available
- `state.db` `messages` holds `tool_name`, `tool_call_id`, `content` (we only take `length(content)`) and `tool_calls` (only `read_file` path arguments are read). So tool/MCP attribution **is** supported.
- Result tokens are `chars/4`, an estimate. Re-read tokens = result tokens x assistant turns later in the same session, **stopping at a detected compression summary** (a message with `_compressed_summary = 1`). Where a session has no such boundary the figure stays an **upper bound** (`upper_bound_calls` in `--json` counts those results).
- `<home>/sessions` holds only error request dumps, not session logs, so it is not used.
- Ledger rows carry `provider` but no account, so windows are per route, not per account: per-route is the finest grain available.
- Large results never referenced again are a **heuristic**: for results >= the threshold, the content is compared in-process (never printed) with later assistant text and tool-call arguments in the same session; if none shares any file name or id-like token (needs >= 3 such tokens in the result) it is flagged `unreferenced_large_results_heuristic`. Results without distinctive tokens, or with no later assistant turn, are not judged. Paraphrased use is invisible to it, so treat it as a lead, not a verdict.
- Weighted views (`today`, `week`, `projects`, `windows`) apply per-model multipliers (model from the ledger row, else the session in `state.db`; substring match, as in `diagnose`) on top of the default weights. Multipliers come from `limits.json` and/or `--multipliers '{"opus": 1.67}'` (flag wins). With none configured the multiplier is 1.0 and the output says so.
- `windows` reports usage against a limit you supply; Hermes quota percentages are not stored locally.

- Text output of `tools` states `upper bound for X/Y results` (results with no detectable compression boundary). Project names are case-normalised. Flags/config with wrong types (`--days` < 1, non-numeric multipliers, non-dict `routes`) are rejected or dropped (limit `unknown`). Rows with no `started_at` are ignored. The unreferenced heuristic matches whole tokens only (`a.py` does not match `data.py`).

## Optional config: `limits.json`
Read-only for TokenScope (never written; create it yourself). Location: `<hermes home>/tokenscope/limits.json`, e.g. `%LOCALAPPDATA%/hermes/tokenscope/limits.json` on Windows or `~/.hermes/tokenscope/limits.json` elsewhere. Route = ledger `provider`. Absent file, route or key => limit `unknown`.

    {"routes": {"claude-subscription-directsdk-experimental": {"5h": 3000000, "week": 40000000}},
     "multipliers": {"opus": 1.67}}

## Weekly digest (not installed by this repo)
`python scripts/tokenscope_digest.py [--pin]` writes `TokenScope-digest-YYYY-MM-DD.md` to a folder (default `~/Documents/TokenScope-Reports/`, override with `--out`) and diffs against `baseline.json` there (`--pin` writes it). Files are written atomically; a malformed or old-schema baseline prints `baseline unreadable` and the report is still written. The report body is a **rolling** last-N-days summary (includes today, applies `limits.json` multipliers) and is labelled so; the diff metrics cover the last N **full local days** (today excluded), default weights, **no model multipliers** (stated in the diff header). The diff covers every profile both runs looked at, normalised per day, and shows the daily min-max range of each period as the interval. A period with missing usage or an unreadable ledger has no per-day figure or range (`null`), and no change figure is given; `unknown_usage_profiles` and `partly_unknown_profiles` name the profiles with missing usage.

To schedule it (run once yourself; nothing here installs it):

    schtasks /Create /SC WEEKLY /D MON /ST 08:00 /TN "TokenScope weekly digest" /TR "python <path to your tokenscope checkout>\scripts\tokenscope_digest.py"

Remove with `schtasks /Delete /TN "TokenScope weekly digest" /F`.
