#!/usr/bin/env python3
"""Contrast of the dashboard colours, computed from the token tables in DESIGN.md (WCAG 2.2 relative luminance).

    python scripts/design_tokens.py            print every token with its ratio on each surface
    python scripts/design_tokens.py --check    fail when a recorded ratio is wrong or a colour is below its minimum

A row is `| --token | light | dark | role | light ratio | dark ratio |`. The recorded ratio is the lowest one over the
three surfaces a token can sit on. `text` needs 4.5:1, `mark` (anything that carries data or marks a control) 3:1."""

import argparse
import re
import sys
from pathlib import Path

DESIGN = Path(__file__).resolve().parents[1] / 'DESIGN.md'
SURFACES = ('--ground', '--sheet', '--well')
MINIMUM = {'text': 4.5, 'mark': 3.0}
ROW = re.compile(r'^\| `(--[\w-]+)` \| `(#[0-9a-f]{6})` \| `(#[0-9a-f]{6})` \| (\w+) \| (\S+) \| (\S+) \|', re.M)


def luminance(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def tokens(text):
    """{token: (light, dark, role, recorded light, recorded dark)}"""
    return {m[1]: m.groups()[1:] for m in ROW.finditer(text)}


def problems(table):
    if missing := [s for s in SURFACES if s not in table]:
        return [f'no surface token {", ".join(missing)}: the table is not in the expected form']
    out = []
    for name, row in table.items():
        role, need = row[2], MINIMUM.get(row[2])
        if need is None:
            continue
        for theme, i in (('light', 0), ('dark', 1)):
            low = min(contrast(row[i], table[s][i]) for s in SURFACES)
            if low < need:
                out.append(f'{name} {theme}: {low:.2f}, a {role} colour needs {need}')
            if row[3 + i] != f'{low:.2f}':
                out.append(f'{name} {theme}: DESIGN.md says {row[3 + i]}, computed {low:.2f}')
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--check', action='store_true')
    table = tokens(DESIGN.read_text(encoding='utf-8'))
    if p.parse_args().check:
        found = problems(table)
        print('\n'.join(found) or f'{len(table)} tokens: every ratio is as recorded and above its minimum')
        return 1 if found else 0
    for name, row in table.items():
        for theme, i in (('light', 0), ('dark', 1)):
            print(f'{name:<14}{theme:<6}{row[i]}  ' + '  '.join(f'{s[2:]} {contrast(row[i], table[s][i]):5.2f}' for s in SURFACES if s in table))
    return 0


if __name__ == '__main__':
    sys.exit(main())
