# Synthetic adapter fixtures

Invented data, no real session. Each directory is named for the format it stands for; `truth.json` holds the totals and
tool results counted by hand, and `tests/test_agent_profiling.py` reconciles the adapters against it. A format change gets
a new directory beside the old one, so older histories stay covered.

| Directory | Stands for | Checked against a real session |
|---|---|---|
| `codex-rollout-0.163/` | Codex rollout JSONL as of CLI 0.163 | usage records: see docs/codex.md. Tool items, `compacted` and the subagent source: no |
| `opencode-db-2.3/` | OpenCode v2 SQLite database (2.3) | no: table names and usage fields follow docs/opencode.md; tool parts, `parent_id` and compaction are unchecked |
| `claude-code-2.1/` | Claude Code transcripts as of 2.1 | the shape the reader already relies on; `cwd` for project names is unchecked here |

`SECRETMARKER-4711` stands for text that must never reach a ledger or a report.
