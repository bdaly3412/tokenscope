# tokenscope session

Explains one session: why it was heavy, and what to look at first. Read-only and local, no model calls.

```
tokenscope session ID [--compare OTHER] [--top 5] [--json] [--profile P] [--multipliers JSON] [--claude-dir D] [--home H]
```

`tokenscope sessions` lists the sessions; this command opens one. It reads the whole session, not a window, so `sessions --days 1` can show fewer calls of a session that began earlier.

## Which session

| You give | It means |
|---|---|
| `620f8540` | the short id that `sessions` and the dashboard print, or the start of it |
| the agent's own id | the full id, as the agent names its files or prints it |
| `coder/620f8540` | the same, in one profile: for an id that two profiles have |
| `latest` | the session with the newest call. If two share that time, both are named and you choose |

An id that fits no session, or more than one, ends with exit code 3 and the sessions it could be. Nothing is guessed.

## What it says, in this order

1. **Usage.** Weighted units and token counters, and how many calls did not report theirs. A sum with calls missing is `at least`.
2. **Where the prompt grew.** The largest steps between two neighbouring calls of one context, measured from the provider's counters. Under each step stands what the agent's own files say entered just before it: tool results by tool, and what was loaded. These sizes are estimates (characters / 4). The rest of the step is `not named`: messages, replies and the error of the estimate.
3. **Cache rebuilds.** Calls that wrote 30,000 tokens or more to the cache, as `sessions` counts them, with the time since the call before. Where the end of that call was not recorded the time is `at most`, from its start.
4. **Read again.** Files read more than once, by the rule of `waste`. The tokens are the reads after the first, estimated.
5. **Children.** What the session delegated, heaviest first.
6. **Look at first.** The largest finding of the `waste` rules for this session, or why there is none. It is not a score.

A call number counts every attempt in the session, as the session detail of the dashboard does.

## What each source can say

| | Hermes | Claude Code | Codex | OpenCode | SDK, OTLP |
|---|---|---|---|---|---|
| Usage, largest prompt, steps | yes | yes | yes | yes | yes, if reported |
| What entered before a step | yes | yes | yes | yes | no |
| Files read again | yes | yes | no: it has no whole-file read tool | yes | no |
| Children | sessions of their own | subagents inside the session | sessions of their own | sessions of their own | not recorded |

- What entered, and files read again, need the agent's own files. When they are gone or only partly readable, the report says `not checked` or `partial` with the reason, never "none".
- **Children are not counted alike.** A Claude Code subagent has the session id of its parent, so its calls are in the total of the session. A child in Hermes, Codex or OpenCode is a session of its own, and its usage is not in the total.
- Hermes also records a parent when a chat goes on after its history was compressed. A child that Hermes does not mark as a subagent is shown with that remark.
- For Codex and OpenCode, children are looked for among the sessions that began while this one ran, or up to a day later. If some of those do not say what started them, the number of children is `partial`.
- A provider that never reports cache writes has an unknown number of rebuilds, not 0.

## Two sessions

`--compare OTHER` puts the same facts in two columns. It says nothing about which is better: a smaller session may have done less. To compare a change with evidence, use [`experiment`](experiments.md) and [`outcomes`](outcomes.md).

## Privacy

The output holds the short id, tool, model and project names, counts, and file names without their folder. It has no prompt, no tool output, no path and no full id. The MCP tool [`explain_session`](mcp.md) gives the same without file, project and profile names.

## Speed

Only the records of the asked session are read. On synthetic homes with 10,000 sessions (Linux, 24 cores, Python 3.14, December 2026) the whole command took 0.3 to 0.4 s for Hermes with 200,000 calls, and 0.3 to 0.9 s for Claude Code, Codex and OpenCode with 80,000 calls each, the check for new data included.

JSON: [`schemas/session.json`](../schemas/session.json) (`tokenscope.session.v1`). Exit codes: 0 ok, 2 wrong arguments, 3 no ledger, or no one session with this id.
