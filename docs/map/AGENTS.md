# TokenScope code map: where is it, and what else moves

TokenScope is a local, read-only token-usage ledger for coding agents. This folder maps the code so you can
find the owning file and the blast radius of a change without reading the tree. The source is the truth;
cards cite it and never replace it.

## Route by what you need

| If | Go to |
|---|---|
| you are about to change something | [effects](effects/CONTEXT.md): which cards to open |
| you want to know what a part is | [ledger](objects/ledger/_index.md), [ingest](objects/ingest/_index.md), [reports](objects/reports/_index.md), [experiments](objects/experiments/_index.md), [surfaces](objects/surfaces/_index.md), [delivery](objects/delivery/_index.md) |
| you want to follow something end to end | [processes](processes/_index.md) |
| you are editing the map itself | [CONTEXT.md](CONTEXT.md) |

Load one or two cards, not a whole folder.

## Names that collide

| Word | Means |
|---|---|
| context | prompt size (`tokenscope context`, the context alert), not `tokenscope/context.py`, a loopback fixture; what is in it is `tokenscope composition` |
| dashboard | three things: the standalone web page, the Hermes dashboard tab, the Hermes desktop tab |
| sources | `tokenscope/sources.py` reads existing ledgers; it is not the ingest sources (Claude Code, Codex, OpenCode) |
| gate | `tokenscope check`, a budget gate for users; not the CI merge gate `ci-ok` |
| plugin | the root Hermes plugin, or the Claude Code and Codex packages in `plugins/` |
| weighted units | a proxy for comparison, never money |

Rules that decide whether a change is accepted: [CONTRIBUTING.md](../../CONTRIBUTING.md), Ground rules.
