"""Links between the documentation pages lead somewhere, and the index lists every page. Offline: web addresses are not opened."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.docs

ROOT = Path(__file__).resolve().parents[1]
FENCE = re.compile(r'^ {0,3}```.*?^ {0,3}```', re.M | re.S)
LINK = re.compile(r'\]\(([^)\s]+)(?: "[^"]*")?\)|(?:href|src)="([^"]+)"')


def pages():
    return [*(ROOT / name for name in ('README.md', 'ROADMAP.md', 'CONTRIBUTING.md', 'SECURITY.md')),
            *sorted((ROOT / 'docs').glob('*.md'))]


def anchors(path):
    """The ids GitHub gives the headings of a page: lower case, spaces to hyphens, punctuation dropped, repeats numbered."""
    text = FENCE.sub('', path.read_text(encoding='utf-8'))
    out, seen = set(re.findall(r'<a id="([^"]+)"', text)), {}
    for title in re.findall(r'^#{1,6} +(.+?) *#*$', text, re.M):
        title = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', title).replace('`', '')
        slug = re.sub(r'[^\w\- ]', '', title.strip().lower()).replace(' ', '-')
        count = seen[slug] = seen.get(slug, -1) + 1
        out.add(f'{slug}-{count}' if count else slug)
    return out


def test_every_internal_link_and_anchor_resolves():
    broken = []
    for page in pages():
        text = re.sub(r'`[^`\n]+`', '', FENCE.sub('', page.read_text(encoding='utf-8')))
        for target in (a or b for a, b in LINK.findall(text)):
            if re.match(r'[a-z]+:', target):
                continue
            name, _, anchor = target.partition('#')
            path = page.parent / name if name else page
            if not path.exists() or anchor and path.suffix == '.md' and anchor not in anchors(path):
                broken.append(f'{page.relative_to(ROOT).as_posix()} -> {target}')
    assert broken == []


def test_the_index_lists_every_page():
    index = (ROOT / 'docs' / 'README.md').read_text(encoding='utf-8')
    linked = {target.partition('#')[0] for target, _ in LINK.findall(index)}
    assert {p.name for p in (ROOT / 'docs').glob('*.md')} - linked - {'README.md'} == set()
