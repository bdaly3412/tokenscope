# Map schema

Two node types, no others.

| type | folder | one card per |
|---|---|---|
| object | `objects/<cluster>/` | a part an editor would ask about |
| process | `processes/` | a movement that actually runs |

Frontmatter: `type`, `universe` (live, leftover, ghost), `status` (stub, verified, stale), `title`, `description`
(one line, used by the index); objects add `files:` (list of repository paths or folders the card owns) and
`tests:` (list of test files); a verified card adds `verified:` (date and short commit).

Citations are `` `path:symbol` `` (`tokenscope/core.py:LEDGER_SCHEMA_VERSION`, `tokenscope/sources.py:Class.method`),
not line numbers. This departs from the ICM default of `path:line` on purpose: line numbers go wrong on the next
edit and nothing notices, while a symbol survives edits and a script can check that it still exists. For a file
that is not Python, the part after the colon is text that must appear in it, without spaces.

Every `.py` file in `tokenscope/` is owned by exactly one object card. A card stays under 4,500 characters.
