# tokenscope composition

Shows what the context of your agents' requests is made of, and which parts repeat, break the cache, grow, or were loaded without a recorded use. Read-only and local. (`tokenscope context` is something else: how full the latest chat is.)

```
tokenscope composition [--days 7] [--session ID] [--profile P] [--top 5] [--json] [--claude-dir D] [--home H]
```

Every session with a request in the window is read from its first recorded request. Each source (Hermes, Claude Code, Codex, OpenCode, SDK) is reported apart, with a reason where it cannot answer.

## Measured, estimated, not explained

| Label | Means |
|---|---|
| measured | Token counters the provider reported, from the ledger |
| estimated (`~`, `est_`) | Characters / 4 of text a session file recorded. Not a tokenizer |
| not explained | A measured prompt minus the estimate of its known parts. It holds the system prompt, tool definitions, messages, replies and the error of the estimate |

Measured and estimated figures are never added. Where the estimate is larger than the measured prompt, nothing is said about the rest; those requests are counted and left out of the "not explained" total. That total is not shared out over the known parts.

Known parts are tool results by tool or MCP server and, for Claude Code, the listings its transcripts record. An item counts in every request after it entered, until a recorded compaction or a prompt below 60% of the one before. Content removed in another way is not seen, so the estimate can be too high.

## The five questions

1. **Repeated across requests.** Estimated: each part once, and again for every later request that carried it. Measured beside it: tokens read from cache, which is prompt the provider had already stored.
2. **Cached prefix invalidated.** Measured, by the rule of [`cachebust`](cache-bust.md): the earlier request read from cache, the later one wrote, and at least 1,024 cached tokens were not read again. Unlike `cachebust`, the loss is limited to the size of the later prompt. The cause is a recorded compaction, a model change, an idle gap, or a change the request digests prove (`tokenscope cachebust on`, Hermes only); otherwise `unknown`. A prompt that only got shorter (a rewind, pruning) is counted apart, not as a break.
3. **Growing over a session.** Measured, from the first to the last request of a stretch without a compaction, model change, large drop or unknown prompt size. What entered meanwhile is estimated.
4. **Loaded, no recorded use.** No recorded use in the sessions read, with their number. This is not "unused": a use that was not recorded cannot be ruled out. A session with unreadable lines is not judged. A skill you typed as a command counts as used.
5. **Large, not referenced later.** A tool result of at least 5,000 estimated tokens, sent in at least one later request, where no later reply or tool argument in that context repeats a file name or id-like word from it. A result with fewer than three such words cannot be judged and is counted. It can still have been useful. (`waste` uses the same test from 20,000 tokens.)

## What each source supports

| | Hermes | Claude Code | Codex | OpenCode | SDK, OTLP |
|---|---|---|---|---|---|
| 1 repeated | yes | yes | yes | yes | measured cache reads only |
| 2 cache breaks | yes; changed system prompt, tools or history need `cachebust on` | compaction and model change named, the rest `unknown` | only if cache writes are reported | idle gap and model change named, the rest `unknown` | no: a session may hold several contexts |
| 3 growth | yes | yes | yes | yes | no: same reason |
| 4 no recorded use | number of tool definitions only, with `cachebust on` | names of deferred tools, skills, agent types and MCP servers; for memory files, use is not recorded | no: not read | no: not read | no |
| 5 large, not referenced | yes | yes | yes | yes | no |

`support` in the JSON gives the state for your data (`available`, `partial`, `unavailable`) and the reason. An unavailable part is `null`, not 0 or empty.

## What does not count as growth or a break

- **Subagents.** A Claude Code subagent has its parent's session id in the ledger. Its requests are placed by the transcript file that holds them. Requests that no file places are measured but left out of sequences and estimates.
- **Forks.** A fork starts at its own first request. Its copy of the parent's results counts in the fork's own requests only.
- **Missing usage.** Nothing is compared across a request that did not report its prompt size.

## Privacy

Text is measured in memory and dropped. The output holds tool, skill, agent type and MCP server names, counts, and 8-character session hashes; no prompt, result, path or description. A name that is not a plain identifier is shown as `unknown`. Nothing is written, and nothing new is recorded from requests. Session files are read only for sessions in this home's ledgers.

## Limits

- The Claude Code listing lines (`attachment`) are internal to Claude Code. They were checked against one session of version 2.1.358, except memory files loaded later from a subfolder. Missing or changed lines make question 4 unavailable, not empty.
- The system prompt and built-in tool definitions have no recorded size in any source, so they are always in "not explained".
- Images count as 0 characters.
- A tool result from before a session's first recorded request (rows expire with retention) is not a known part, so it is in "not explained".
- Run `tokenscope ingest claude-code` (or `codex`, `opencode`) first: only recorded requests are shown.

JSON: [`schemas/composition.json`](../schemas/composition.json) (`tokenscope.composition.v1`). Exit codes: 0 ok, 2 unknown `--session`, 3 no ledger.
