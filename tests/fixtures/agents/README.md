# Synthetic adapter fixtures

Invented data, no real session. Each directory is named for the format it stands for; `truth.json` holds the totals and
tool results counted by hand, and `tests/test_agent_profiling.py` reconciles the adapters against it. A format change gets
a new directory beside the old one, so older histories stay covered.

| Directory | Stands for | Checked against real data |
|---|---|---|
| `codex-rollout-0.163/` | Codex rollout JSONL with `function_call` shell items, `compacted` and the two-field subagent source | usage records: yes. No real session inspected holds these shell items or a compaction |
| `codex-rollout-0.179/` | Codex 0.179.0: `exec` custom tool calls, an output without a call line, a forked subagent thread | shape: yes (docs/codex.md) |
| `opencode-db-2.3/` | an earlier assumed OpenCode v2 shape: tool items in `content`, `bash` | no |
| `opencode-db-2.6/` | OpenCode 2.6.6: tool and text parts in `session_part`, `shell`, a compaction with its own tokens | shape: yes (docs/opencode.md) |
| `claude-code-2.1/` | Claude Code transcripts as of 2.1 | the shape the reader already relies on; `cwd` for project names is unchecked here |

The 0.179 and 2.6 fixtures also hold the source's own running totals (`total_token_usage`; `session_v2.tokens_*`).

`SECRETMARKER-4711` stands for text that must never reach a ledger or a report.
