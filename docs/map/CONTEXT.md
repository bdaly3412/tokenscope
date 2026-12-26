# How to walk and keep the map

## Universes

- **live**: in force. Change and cite against it.
- **leftover**: present but no longer the main path.
- **ghost**: named or filed, not wired. Do not build against it.

## Reading

1. Changing something: [effects](effects/CONTEXT.md), then only the cards it names.
2. Each card's **If you change this** is first-order only: **Hits** moves, **Does not hit** is the look-alike that does not.
3. Before relying on a claim that decides a change, open the cited symbol.

## Editing

Copy [_templates/object.md](_templates/object.md) or [_templates/process.md](_templates/process.md). The rules are in
[_meta/schema.md](_meta/schema.md). Then, from the repository root:

    python docs/map/_tools/check.py --write   # rebuild the _index.md files
    python docs/map/_tools/check.py           # must print "ok"

## Check

`check.py` (run by `tests/test_code_map.py`) fails on a broken link, a citation whose file or symbol no longer
exists, a source module no card owns (or two claim), a stale index, or an oversized card. It cannot tell whether a
sentence is still true: that needs a person or a reviewer reading the cited code.
