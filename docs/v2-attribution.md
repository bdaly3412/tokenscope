# TokenScope v2: where usage goes

Report-only, stdlib-only, zero model calls, no network. Hermes data is opened read-only (`mode=ro`) and a missing source is skipped.
Weighted numbers are **proxy, not billing**; no dollar figures. Output never contains prompts, replies or raw session IDs (8-char sha256 prefixes only).
Every command aggregates all profile ledgers (`<home>/tokenscope` plus `<home>/profiles/*`, excluding the `ts-pilot` fixture) unless `--profile NAME` (repeatable) is given. `--home` or `$TOKENSCOPE_HOME` overrides `%LOCALAPPDATA%/hermes`. Add `--json` to any command below. Run as `tokenscope ...` (installed entry point `tokenscope.cli:main`) or `python -m tokenscope ...`.

| Command | What it shows |
|---|---|
| `tokenscope tools [--days N]` | Per tool / MCP server (`mcp:<server>`): calls, result tokens, re-read tokens, ranked by re-read |
| `tokenscope projects` | Raw and weighted cost per [project](projects.md) (repository, else folder) and per delegation tree (hub + children, across profiles). Sessions started in the home folder are `no project (home folder)`. A one-line `unmatched sessions: N` appears only when N>0 (calls without a recorded project) |
| `tokenscope waste [--threshold 20000]` | (threshold applies to both the large-result finding and the unreferenced heuristic, `>=`) Repeated `read_file` of one path in a session; results over the threshold; **heuristic** large results never referenced again; idle-gap (>5 min) cache rebuilds |
| `tokenscope windows [--limit-5h U --limit-week U]` | Weighted units in the rolling 5h / 7d window per route (ledger `provider`). Limits come from `--limit-*` flags (all routes) or `limits.json` (per route); otherwise `unknown`, never guessed. The 25% interactive reserve is applied to the limit; `today`/`week` print it as `background budget used` |
| `tokenscope today` / `week [--calendar]` | Last 24h / 7d (rolling), or with `--calendar` the local calendar day / Monday-start week so far, compared with the same elapsed span of the previous day/week: top model, profile, project, tool, waste, change vs the previous period, windows, one `FIRST:` line |
| `tokenscope context [--profile P]` | One line per latest main chat, the newest first: prompt size against its context size, `ok`, `handoff soon`, `handoff now` or `idle, old reading` (over 6 h), and when it was read. Then the ledgers without a reading and why. Context = total prompt (the ledger's `input_tokens` is already uncached + cache read + cache write; verified on real data, cache read never exceeds it). [Rules](context-alert.md#context-status) |

## Tasks across agents

A session is not a task: one conversation can hold several, and one task can run in several agents. `tokenscope task` names a task and says which recorded calls belong to it, whichever ledger holds them, then shows what all of it cost.

```bash
tokenscope task define ship --project shop
tokenscope task define ship.tests --parent ship
tokenscope task bind ship --profile default --session SESSION_ID --agent-version 1.2 --config-version sha-a1
tokenscope task bind ship.tests --profile agent:codex --session THREAD_ID --start 2026-12-30T10:00 --end 2026-12-30T11:00 --attempt 1
tokenscope outcome record --id ship --passed
tokenscope task show ship          # --json: schemas/task.json
tokenscope task unbind BINDING_ID  # the ids are at the end of `task show`
```

`define` and `bind` append identifiers and times (without a zone: local time) to `<home>/tokenscope/tasks.jsonl`, never a title or other text. The ledgers are not touched. `--profile` is the name reports use: `default`, a Hermes profile, or `agent:NAME`. Repeating a command changes nothing. A definition that contradicts the recorded one needs `--replace` (exit 2 without it), and a loop of parents is refused. Python: [`sdk.define_task`, `sdk.bind_task` and the event field `task_id`](sdk.md#tasks). `task inspect` and `task export` still read one ledger.

| What ties a call to the task | Marked |
|---|---|
| its event id (`--call`), its own `task_id`, or a binding in the ledger (`core.bind_task`) | explicit |
| its session (`--session`), or the part of it from `--start` up to, not including, `--end` | explicit |
| a recorded parent session that is bound whole | explicit |
| a recorded parent session of which only a part is bound, if the child began in that part | inferred |
| a period of a profile (`--start` and `--end` without `--session`) | inferred |

- **The nearest statement counts.** What a call or its session is bound to beats the binding of the session that delegated it. Inferred ties apply only to calls without an explicit one.
- **Subtasks are included.** A call bound to a task and to its subtask belongs to the subtask and counts once in the parent.
- **Conflicts are not resolved.** Calls that unrelated tasks claim are in neither total. They are listed under `conflicts` and widen the upper end. A common parent counts them once.
- **Every attempt is part of the cost**, failed calls and retries included. `--attempt N` splits the task by attempt. Calls without usage are counted and make the total "at least", never 0 ([measurement.md](measurement.md)).
- **The total has no upper end** when it may not be all: calls that are gone or were deleted, a session that began before the record, calls without a session id made meanwhile, a ledger that cannot be read, or any inferred tie. `incomplete` gives the reasons. Inferred calls never raise the lower end, and nothing here supports a claim that one task is cheaper than another.
- **Versions.** The model comes from each call. The agent and configuration versions are what the binding states, for the calls it names and not for what they delegated; otherwise "not given". Give a hash or a name, never the configuration.
- **Project** is explicit when `define` gave one, inferred when `state.db` shows the same one for every call, otherwise unknown.
- **Outcomes are separate.** They come from the [outcome store](outcomes.md): the outcome whose id is the task's, or whose label `task_id` names it. Without one the task reads "no outcome recorded", whatever its subtasks did. An outcome with an `attempt` label is about that attempt only.

What an agent does not record is named in `unavailable`:

| Agent | Delegated work | Failed calls |
|---|---|---|
| Hermes | followed through `state.db`, across profiles | recorded |
| Claude Code | sub-agents use the session id of their parent, so they are in its cost but cannot be told apart | not in transcripts |
| Codex | followed when the thread's own file names its parent and is still in `$CODEX_HOME`; otherwise bind each thread | not in transcripts |
| OpenCode | followed when the session's `parent_id` is in the database under `$OPENCODE_DATA_DIR`; otherwise bind each session | recorded |
| SDK | whatever you bind, or name in `task_id` | recorded if you send them |

## Data actually available
- `state.db` `messages` holds `tool_name`, `tool_call_id`, `content` (we only take `length(content)`) and `tool_calls` (only `read_file` path arguments are read). So tool/MCP attribution **is** supported.
- Result tokens are `chars/4`, an estimate. Re-read tokens = result tokens x assistant turns later in the same session, **stopping at a detected compression summary** (a message with `_compressed_summary = 1`). Where a session has no such boundary the figure stays an **upper bound** (`upper_bound_calls` in `--json` counts those results).
- `<home>/sessions` holds only error request dumps, not session logs, so it is not used.
- Ledger rows carry `provider` but no account, so windows are per route, not per account: per-route is the finest grain available.
- Large results never referenced again are a **heuristic**: for results >= the threshold, the content is compared in-process (never printed) with later assistant text and tool-call arguments in the same session; if none shares any file name or id-like token (needs >= 3 such tokens in the result) it is flagged `unreferenced_large_results_heuristic`. Results without distinctive tokens, or with no later assistant turn, are not judged. Paraphrased use is invisible to it, so treat it as a lead, not a verdict.
- Weighted views (`today`, `week`, `projects`, `windows`) apply per-model multipliers (model from the ledger row, else the session in `state.db`; substring match, as in `diagnose`) on top of the default weights. Multipliers come from `limits.json` and/or `--multipliers '{"opus": 1.67}'` (flag wins). With none configured the multiplier is 1.0 and the output says so.
- `windows` reports usage against a limit you supply; Hermes quota percentages are not stored locally.

- Text output of `tools` states `upper bound for X/Y results` (results with no detectable compression boundary). Capitals count in [project](projects.md) names, except where the filesystem ignores them. Flags/config with wrong types (`--days` < 1, non-numeric multipliers, non-dict `routes`) are rejected or dropped (limit `unknown`). Rows with no `started_at` are ignored. The unreferenced heuristic matches whole tokens only (`a.py` does not match `data.py`).

## Optional config: `limits.json`
Read-only for TokenScope (never written; create it yourself). Location: `<hermes home>/tokenscope/limits.json`, e.g. `%LOCALAPPDATA%/hermes/tokenscope/limits.json` on Windows or `~/.hermes/tokenscope/limits.json` elsewhere. Route = ledger `provider`. Absent file, route or key => limit `unknown`.

    {"routes": {"claude-subscription-directsdk-experimental": {"5h": 3000000, "week": 40000000}},
     "multipliers": {"opus": 1.67}}

## Weekly digest (not installed by this repo)
`python scripts/tokenscope_digest.py [--pin]` writes `TokenScope-digest-YYYY-MM-DD.md` to a folder (default `~/Documents/TokenScope-Reports/`, override with `--out`) and diffs against `baseline.json` there (`--pin` writes it). Files are written atomically; a malformed or old-schema baseline prints `baseline unreadable` and the report is still written. The report body is a **rolling** last-N-days summary (includes today, applies `limits.json` multipliers) and is labelled so; the diff metrics cover the last N **full local days** (today excluded), default weights, **no model multipliers** (stated in the diff header). The diff covers every profile both runs looked at, normalised per day, and shows the daily min-max range of each period as the interval. A period with missing usage or an unreadable ledger has no per-day figure or range (`null`), and no change figure is given; `unknown_usage_profiles` and `partly_unknown_profiles` name the profiles with missing usage.

To schedule it (run once yourself; nothing here installs it):

    schtasks /Create /SC WEEKLY /D MON /ST 08:00 /TN "TokenScope weekly digest" /TR "python <path to your tokenscope checkout>\scripts\tokenscope_digest.py"

Remove with `schtasks /Delete /TN "TokenScope weekly digest" /F`.
