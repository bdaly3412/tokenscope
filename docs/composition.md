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
| not explained | A measured prompt minus the estimate of its known parts. It holds messages, replies, every part the source does not record and the error of the estimate |

Measured and estimated figures are never added. Where the estimate is larger than the measured prompt, nothing is said about the rest; those requests are counted and left out of the "not explained" total. That total is not shared out over the known parts.

Known parts are tool results by tool or MCP server, and what a source records of its system prompt, tool definitions, skill and tool listings, MCP instructions, memory files and other instructions. An item counts in every request after it entered, until a recorded compaction or a prompt below 60% of the one before. A system prompt, and tool definitions sent beside the conversation, stay through both; they count until the source records another one. Content removed in another way is not seen, so the estimate can be too high.

## Size of the system prompt and tool definitions

Where a source records them, they are parts like any other. Where it does not, `START OF A CONTEXT` (`prompt_start` in JSON) gives a bound: the measured first prompt of a context, minus everything recorded that was in it. What is left holds the missing parts, anything else the source added without recording it, and the error of the estimate.

- The missing parts cannot be larger than the measured first prompt. That is the only certain limit.
- The figure is an estimate at 4 characters a token. `est_not_recorded_range` repeats its median at 2 and at 5.
- `est_resent_tokens` is the same size in every later request, if it did not change.
- A context is counted, not judged, when its first request is not in the ledger, reported no prompt size, or held something without a recorded size: an image, encrypted text, or the history of the session it was forked from.

Contexts with both parts recorded have nothing left to bound. They show how far off the estimate is on your data (`est_of_measured`). On one machine in December 2026, characters / 4 gave 0.67 times the measured size for Claude Code (373 contexts, 0.40 to 0.73) and 1.08 times for Codex (72 contexts, 0.95 to 1.11). So the estimates for Claude models are about a third too low, and the rest reads too high. That is 1.6 to 4.4 characters a token; 33 of the 445 contexts, all Claude, were below 2.

## The five questions

1. **Repeated across requests.** Estimated: each part once, and again for every later request that carried it. Measured beside it: tokens read from cache, which is prompt the provider had already stored.
2. **Cached prefix invalidated.** Measured, by the rule of [`cachebust`](cache-bust.md): the earlier request read from cache, the later one wrote, and at least 1,024 cached tokens were not read again. Unlike `cachebust`, the loss is limited to the size of the later prompt. The cause is a recorded compaction, a model change, an idle gap, a change the request digests prove (`tokenscope cachebust on`, Hermes only), or another system prompt or tool set recorded between the two requests (Claude Code, Codex); otherwise `unknown`. A recorded change says what happened in between, not that nothing else did. Where a provider never reports a cache write (Codex sends 0 every time), a break is a later request that read at least 1,024 fewer cached tokens than the one before. A prompt that only got shorter (a rewind, pruning) is counted apart, not as a break.
3. **Growing over a session.** Measured, from the first to the last request of a stretch without a compaction, model change, large drop or unknown prompt size. What entered meanwhile is estimated.
4. **Loaded, no recorded use.** No recorded use in the sessions read, with their number. This is not "unused": a use that was not recorded cannot be ruled out. A session with unreadable lines is not judged. A skill you typed as a command counts as used; so does a Codex skill whose `SKILL.md` a call names, and an MCP tool named inside a script. `est_tokens_without_recorded_use` is the size of these names together, so it also answers question 5 for definitions and listings.
5. **Large, not referenced later.** A tool result of at least 5,000 estimated tokens, sent in at least one later request, where no later reply or tool argument in that context repeats a file name or id-like word from it. A result with fewer than three such words cannot be judged and is counted. It can still have been useful. (`waste` uses the same test from 20,000 tokens.)

## What each source supports

| | Hermes | Claude Code | Codex | OpenCode | SDK, OTLP |
|---|---|---|---|---|---|
| System prompt size | stored per session (`sessions.system_prompt`) | recorded per request | recorded per session | not recorded: bounded | no |
| Tool definition size | not recorded: bounded | recorded per request | recorded when sent as `additional_tools`, else bounded | tools behind `execute` recorded, built-in ones bounded | no |
| 1 repeated | yes | yes | yes | yes | measured cache reads only |
| 2 cache breaks | yes; changed system prompt, tools or history need `cachebust on` | compaction, model change, changed system prompt or tools named, the rest `unknown` | from cache reads alone; compaction, model change and added tools named, the rest `unknown` | compaction, idle gap and model change named, the rest `unknown` | no: a session may hold several contexts |
| 3 growth | yes | yes | yes | yes | no: same reason |
| 4 no recorded use | number of tool definitions only, with `cachebust on` | names of tools, deferred tools, skills, agent types and MCP servers | names of tools, deferred tool namespaces and skills; not the functions described inside `exec` | names of skills, MCP servers and tools behind `execute`; not the built-in tools | no |
| 5 large, not referenced | yes | yes | yes | yes | no |

No source records whether a memory file or another instruction was followed, so they are only counted.

`support` in the JSON gives, per question, the state for your data (`available`, `partial`, `unavailable`) with the reason, what in the answer is `measured`, what is `estimated`, and what the source does `not_recorded`. An unavailable part is `null`, not 0 or empty.

## What was checked

On real sessions of one Linux machine, December 2026, as structure, counts and ratios only:

| Source | Versions | Seen |
|---|---|---|
| Claude Code | 2.1.355, 2.1.358 | all 5,882 responses follow a recorded request (`api-request`, `api-request-shape`) |
| Codex | 0.89 to 0.180 | base instructions in every header of a sample of 300 rollouts; `additional_tools` from 0.163, not in every session; a later `additional_tools` adds to the prompt, which grows by about its size; no cache write above 0 in 29,300 calls |
| OpenCode | 2.6.6, 2.6.7 | `instruction_state` and `instruction_blob` for 12 sessions |
| Hermes | none | `sessions.system_prompt` is in Hermes' [storage documentation](https://hermes-agent.nousresearch.com/docs/developer-guide/session-storage) and tested on synthetic data only. Hermes may replace it during a session, so its size can be a later one |

## What does not count as growth or a break

- **Subagents.** A Claude Code subagent has its parent's session id in the ledger. Its requests are placed by the transcript file that holds them. Requests that no file places are measured but left out of sequences and estimates.
- **Forks.** A fork starts at its own first request. Its copy of the parent's results counts in the fork's own requests only.
- **Missing usage.** Nothing is compared across a request that did not report its prompt size.

## Privacy

Text is measured in memory and dropped. The stored system prompt of Hermes is not read, only its length. The output holds tool, skill, agent type and MCP server names, counts, and 8-character session hashes; no prompt, result, path or description. A name that is not a plain identifier is shown as `unknown`. Nothing is written, and nothing new is recorded from requests. Session files are read only for sessions in this home's ledgers.

## Limits

- The lines and tables behind the system prompt, tools and listings are internal to each agent and can change between versions. Missing or changed ones make an answer `partial` or `unavailable`, not empty. Memory files that Claude Code loads later from a subfolder were not seen in a real transcript.
- Codex on Python below 3.14 cannot read compressed rollouts; their sessions are not matched.
- Client-supplied tools of older Codex versions (`dynamic_tools`) are not read: nothing says whether they were sent or deferred.
- OpenCode records the values of its instruction blocks, not the text it makes of them, and only the ones in force since the last compaction.
- The size of an image is not recorded. A part whose results held images shows how many (`image_results`): its sizes are the least they can be, and `unknown` when nothing else in it has a size. The tokens of the images are in "not explained".
- A tool result from before a session's first recorded request (rows expire with retention) is not a known part, so it is in "not explained".
- Run `tokenscope ingest claude-code` (or `codex`, `opencode`) first: only recorded requests are shown.

JSON: [`schemas/composition.json`](../schemas/composition.json) (`tokenscope.composition.v1`). Exit codes: 0 ok, 2 unknown `--session`, 3 no ledger.
