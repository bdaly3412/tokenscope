# MCP server (`tokenscope mcp`)

An MCP server that lets Claude Code, Codex or any MCP client ask TokenScope about your own token usage. It speaks JSON-RPC 2.0 over stdio (newline-delimited, protocol revision 2025-06-18; it also accepts 2024-11-05; 2025-03-26 is not offered because it allows JSON-RPC batches, which are not supported). Standard library only.

## Set up

Claude Code:

```bash
claude mcp add tokenscope -- tokenscope mcp
```

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.tokenscope]
command = "tokenscope"
args = ["mcp"]
```

Add `--home <hermes home>` to point at a different ledger home (default: as for the other commands).

## Tools

All tools except `explain_session` take `days` (1-90, default 7; `context_waste`, `recommendations` and `cache_efficiency` read tool results and are capped at 30) and, except `compare_agents`, `agent` (`all`, `hermes`, `claude-code`, `codex`, `opencode`; default `all`). Each returns a short text and `structuredContent`.

| Tool | Use it when you ask | Returns |
| --- | --- | --- |
| `usage_summary` | how many tokens, and where | totals, per day, per model (top 10), per agent, one recorded through the SDK included; calls with unknown usage |
| `expensive_sessions` (`limit` 1-50, default 10) | which sessions used the most | session id (8 hex), agent, model, calls, weighted units, peak prompt size, cache rebuilds, duration; `unattributed`: the calls that name no session |
| `explain_session` (`session`: 8 hex or `latest`, the default) | why one session was heavy | what [`tokenscope session`](session.md) says of it: usage and counters, the five largest steps of its prompt and what entered just before each, cache rebuilds, how many files were read again, what it delegated, its waste findings. It reads the whole session, so it takes no `days`. When no session or several fit, `session` is null and `candidates` lists up to eight it could be |
| `context_waste` | why context fills up | repeated reads, very large tool results, idle-gap cache rebuilds (counts and token estimates), plus the [context status](context-alert.md#context-status) of each agent's latest main chat |
| `recommendations` | what to change | the `optimise` problems with their findings: how they are related, evidence level, impact, risk, limitations, how to verify |
| `cache_efficiency` | how well caching works | cache-read share, cache-write tokens, per day and model, idle rebuilds |
| `compare_agents` | how Hermes, Claude Code, Codex, OpenCode and agents recorded through the SDK compare | calls, weighted units, cache share, unknown counts and what each source cannot measure |

Weighted units are a proxy for token load, not billing; no dollar or savings figure is ever returned. Missing usage stays `null` and is counted as unknown, never as zero. Claude Code and Codex are read from transcripts, so they have no latency (`latency_available: false`), and some of their token fields can be unknown. OpenCode records call times, and its token totals are a lower bound.

Tool results come from the same place as in the CLI: Hermes `state.db`, Claude Code transcripts (only when the home has ingested Claude Code), and Codex and OpenCode files for the sessions their ledgers hold. `context_waste` and `recommendations` return `tool_output: {status, not_checked}`. When a session's output could not be read, the text says it was not checked and never reports no findings.

## Privacy and safety

- It never changes an agent's files, makes no network call and runs no model. Before a tool answers, it [brings the ledgers up to date](commands.md#automatic-update) for agents this home already records. That writes TokenScope's own ledgers, checkpoints and state, and nothing else.
- So every tool is annotated `readOnlyHint: false`, with `destructiveHint: false`, `openWorldHint: false` and `idempotentHint: true`. A client may ask you before it runs a tool that is not read-only. Start the server with `tokenscope mcp --no-ingest`, or set `TOKENSCOPE_AUTO_INGEST=0`, and it writes nothing and annotates `readOnlyHint: true`; run `tokenscope ingest` yourself then.
- `updates` lists each ingested agent with `state` and `updated_at` (epoch seconds, null when unknown), and the text says the same.
- Results hold aggregates and identifiers already in your ledgers (model names, 8-hex session ids, tool names). They never include prompts, replies, file paths, file names or command lines. `explain_session` leaves out the project and the names of files read again, which the command shows. Two Hermes profiles can have a session with the same id: no profile name is sent, so only the command can tell those apart.
- Bounds: arguments are validated (unknown parameters are rejected, values are never echoed), a result is at most 64 KiB, a request line at most 1 MiB. A malformed or oversize line gets a JSON-RPC error and the server keeps running; it exits cleanly at end of input.
- Text that originates in session logs (model, tool and project names, finding titles) is stripped of control characters and paths, capped at 80 characters (300 for advice prose), and Claude Code path-encoded project dirs lose this machine's home prefix (`source-repos-my-app`; a dir outside it becomes an opaque `project-<hex>`), so no user name or absolute path is returned. A model id with the prefix of a known router, such as `openrouter/anthropic/claude-x`, is not a path and stays whole. A finding's `worst` is returned only for kinds on an allow-list (tool name or idle-gap bucket), never a file or command.
- Cost: a result is memoised for the same tool and arguments until a ledger file changes (or a minute passes), and the ledgers are scanned once per call. Unknown-parameter errors are a fixed text.
- Reports open ledgers with SQLite `mode=ro`: reading never creates or migrates a database, but SQLite itself may leave empty `-wal`/`-shm` files beside a WAL ledger. Stray `print` output from any module is routed to stderr.
- Errors use fixed text (`isError: true`); details go to stderr. stdout carries only JSON-RPC.

## Directories

A local stdio server is not a hosted app. OpenAI's public plugin directory lists local stdio MCP servers only for approved partners, so use the config above rather than expecting a listing. The Claude Code and Codex plugin packages that bundle this server are a separate step.
