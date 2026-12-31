---
name: dashboard
description: Use when the user wants to see their agent token usage visually, open the TokenScope dashboard, or browse sessions, models and trends in a browser. Starts the local dashboard.
---

# Local dashboard

## If the CLI is missing

Run `tokenscope --version`. If the command is not found, tell the user to install it (do not install it for them):
`uv tool install tokenscope-ai` or `pipx install tokenscope-ai` (the PyPI name is `tokenscope-ai`; plain `tokenscope` on PyPI is an unrelated project). The plugin hooks need a release that ships `tokenscope hook`.

## Steps

1. Newer releases bring the ledgers up to date when the dashboard starts and on Refresh (the page says when). If the page does not say so, do it first: `tokenscope ingest claude-code --since 2`, `tokenscope ingest codex --since 2`, `tokenscope ingest opencode --since 2`.
2. Start it: `tokenscope dashboard --days 7` (opens a browser; use `--no-open` to only print the URL, `--port N` for a fixed port).
3. It runs in the foreground until Ctrl-C, so start it as a background process if your shell tool supports that, then give the user the printed URL (it carries a per-run token). Do not leave it running unasked: tell the user how to stop it.
4. Explain what the page shows, from top to bottom: the total and how full each current chat is; a line on whether the data can be trusted; a timeline of usage by agent, cache use and sessions per UTC day (click a day to read it); what to look at first; what fills the largest prompt; the heaviest sessions, two of which can be compared; the days before and after a change; tools and models.
5. Explain the marks if asked: solid is measured, hatched is estimated, a dashed cap means "at least", a dashed outline "not reported", an open bracket "not recorded", and orange a cache rebuild.

## Notes

- Loopback only. It never changes an agent's files and makes no external request. It may add new calls to TokenScope's own ledgers; `--no-ingest` stops that.
- Source switcher: Hermes profiles, Claude Code, Codex, OpenCode and SDK agents each show only what was ingested.
## Honesty rules

- Token counts and weighted units are a **proxy for use, not billing**. Never turn them into dollars, savings or "you wasted X".
- The user's subscription plan limits are **not visible** to TokenScope. Do not say how much plan is left.
- `null`/"unknown" means the agent did not report the field. It is **not zero**; say "unknown".
- Claude Code transcripts carry **no latency**; Codex rows may lack some fields. Do not estimate either.
- Report only numbers the commands printed. If a command returns nothing or fails, say so and stop; do not invent figures.
