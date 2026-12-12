"""Check that a release tag matches the code, and print its notes from CHANGELOG.md.

  python scripts/release_check.py v0.3.0                 # exit 1 with reasons if anything disagrees
  python scripts/release_check.py v0.3.0 --notes out.md  # also write the release notes
  python tooling/release_check.py v0.2.0 --root .        # check another checkout's files

The release workflow runs this before it builds or publishes anything. Standard library only.
"""
import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r'v(\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?)')


def versions(root=ROOT):
    with open(root / 'pyproject.toml', 'rb') as handle:
        pyproject = tomllib.load(handle)['project']['version']
    plugin = re.search(r'''^version:\s*['"]?([^'"\s]+)['"]?\s*$''', (root / 'plugin.yaml').read_text(encoding='utf-8'), re.M)
    manifest = json.loads((root / 'dashboard' / 'manifest.json').read_text(encoding='utf-8'))['version']
    return {'pyproject.toml': pyproject, 'plugin.yaml': plugin[1] if plugin else None,
            'dashboard/manifest.json': manifest}


def notes(version, root=ROOT):
    """Return the body of the CHANGELOG section for ``version``, or None if there is none."""
    text = (root / 'CHANGELOG.md').read_text(encoding='utf-8').replace('\r\n', '\n')
    # A section ends at the next "## [" heading, or at the link-reference block that closes the file; a
    # reference-style link inside a section is part of it.
    match = re.search(rf'^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|(?:^\[[^\]]+\]: [^\n]*\n?)+\s*\Z|\Z)',
                      text, re.M | re.S)
    if not match:
        return None
    body = match[1].strip()
    return body or None


def check(tag, root=ROOT):
    """Return (version, problems)."""
    match = TAG.fullmatch(tag)
    if not match:
        return None, [f'tag {tag!r} is not vMAJOR.MINOR.PATCH (optionally -alpha.N, -beta.N or -rc.N)']
    version = match[1]
    problems = [f'{name} says {found!r}, the tag says {version!r}'
                for name, found in versions(root).items() if found != version]
    if notes(version, root) is None:
        problems.append(f'CHANGELOG.md has no non-empty "## [{version}]" section')
    return version, problems


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('tag')
    parser.add_argument('--notes', type=Path, help='write the release notes to this file')
    parser.add_argument('--root', type=Path, default=root, help='checkout to check (default: this script\'s repository)')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    version, problems = check(args.tag, root)
    for problem in problems:
        print(f'release check: {problem}', file=sys.stderr)
    if problems:
        return 1
    if args.notes:
        args.notes.write_text(notes(version, root) + '\n', encoding='utf-8')
    print(version)
    return 0


if __name__ == '__main__':
    sys.exit(main())
