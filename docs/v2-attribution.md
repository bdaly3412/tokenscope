# TokenScope v2: where usage goes

Report-only, stdlib-only, zero model calls, no network. Hermes data is opened read-only (`mode=ro`) and a missing source is skipped.
Weighted numbers are **proxy, not billing**; no dollar figures. Output never contains prompts, replies or raw session IDs (8-char sha256 prefixes only).
Every command aggregates all profile ledgers (`<home>/tokenscope` plus `<home>/profiles/*`, excluding the `ts-pilot` fixture) unless `--profile NAME` (repeatable) is given. `--home` or `$TOKENSCOPE_HOME` overrides `%LOCALAPPDATA%/hermes`. Add `--json` to any command below.

| Command | What it shows |
|---|---|
| `tokenscope tools [--days N]` | Per tool / MCP server (`mcp:<server>`): calls, result tokens, re-read tokens, ranked by re-read |
| `tokenscope projects` | Raw and weighted cost per project (git root, else cwd) and per delegation tree (hub + children, across profiles). Sessions started in the home folder are `no project (home folder)` |
| `tokenscope waste [--threshold 20000]` | Repeated `read_file` of one path in a session; results over the threshold; idle-gap (>5 min) cache rebuilds |
| `tokenscope windows [--limit-5h U --limit-week U]` | Weighted units in the rolling 5h / 7d window per route (ledger `provider`). Limits are unknown unless given; the 25% interactive reserve is applied to the limit |
| `tokenscope today` / `week` | Last 24h / 7d: top model, profile, project, tool, waste, change vs the previous period, windows, one `FIRST:` line |
| `tokenscope context [--profile P]` | One line: last main-call context vs the 160K cap. `ok`, `handoff soon` (>=120K), `handoff now` (>=150K) |

## Data actually available
- `state.db` `messages` holds `tool_name`, `tool_call_id`, `content` (we only take `length(content)`) and `tool_calls` (only `read_file` path arguments are read). So tool/MCP attribution **is** supported.
- Result tokens are `chars/4`, an estimate. Re-read tokens = result tokens x assistant turns later in the same session: an **upper bound** (it ignores compression, which may have dropped the result).
- `<home>/sessions` holds only error request dumps, not session logs, so it is not used.
- Ledger rows carry `provider` but no account, so windows are per route, not per account.
- Not detectable: large results never referenced again (would need content analysis).
- `windows` reports usage against a limit you supply; Hermes quota percentages are not stored locally.

## Weekly digest (not installed by this repo)
`python scripts/tokenscope_digest.py [--pin]` writes `TokenScope-digest-YYYY-MM-DD.md` to `C:/Users/jpdal/Documents/TokenScope-Reports/` and diffs against `baseline.json` there (`--pin` writes it). The diff uses only profiles present in both runs, normalised per day, and shows the daily min-max range of each period as the interval.

To schedule it (run once yourself; nothing here installs it):

    schtasks /Create /SC WEEKLY /D MON /ST 08:00 /TN "TokenScope weekly digest" /TR "python C:\Users\jpdal\source\repos\tokenscope\scripts\tokenscope_digest.py"

Remove with `schtasks /Delete /TN "TokenScope weekly digest" /F`.
