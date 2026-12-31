"""Keep the README's source table and release marks in step with the code and the latest published package.

    python scripts/readme_sync.py            # rewrite the table and the dagger marks in README.md
    python scripts/readme_sync.py --record   # after a release: first read the latest tokenscope-ai from PyPI

`--record` downloads the published wheel (the one step here that needs the network) and writes what it offers to
scripts/released.json. tests/test_readme.py compares README.md with the two, offline. Standard library only.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASED = Path(__file__).with_name('released.json')
TABLE = ('<!-- sources:start (written by scripts/readme_sync.py) -->', '<!-- sources:end -->')
DAGGER = '\u2020'

# Run in a fresh interpreter against the unpacked wheel, so nothing is imported from the checkout.
PROBE = """
import argparse, json, sys
sys.path.insert(0, sys.argv[1])
from tokenscope import cli, sources
def choices(parser):
    return next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
commands = choices(cli.build_parser())
print(json.dumps(dict(commands=sorted({*commands, 'statusline'}), ingest=sorted(choices(commands['ingest'])),
                      tool_output=sorted({'claude-code', 'hermes', *getattr(sources, 'RESULT_AGENTS', ())}))))
"""


def record():
    """What the latest release on PyPI offers."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, '-m', 'pip', 'download', '-q', '--no-deps', '--only-binary', ':all:',
                        '--no-cache-dir', '-d', tmp, 'tokenscope-ai'], check=True, cwd=tmp)
        wheel, = Path(tmp).glob('*.whl')
        zipfile.ZipFile(wheel).extractall(Path(tmp) / 'unpacked')
        out = subprocess.run([sys.executable, '-I', '-c', PROBE, str(Path(tmp) / 'unpacked')], check=True, cwd=tmp,
                             capture_output=True, text=True, encoding='utf-8').stdout
    return dict(version=wheel.name.split('-')[1], **json.loads(out))


def table(released):
    """The README's table of sources, marked where the latest release lacks what the code has."""
    sys.path.insert(0, str(ROOT))
    try:
        from tokenscope.sources import SUPPORT
    finally:
        sys.path.remove(str(ROOT))
    rows = ['| Source | How usage arrives | Tool-output analysis (CLI) | Worth knowing |', '|---|---|---|---|']
    for key, s in SUPPORT.items():
        new = key not in ('hermes', 'sdk') and key not in released['ingest']
        tools = 'No' if not s['results'] else 'Yes' + (DAGGER if key not in released['tool_output'] else '')
        rows.append(f"| [{s['name']}]({s['doc']}){DAGGER if new else ''} | {s['arrives']} | {tools} | {s['note']} |")
    return '\n'.join(rows)


def render(readme, released):
    start, end = TABLE
    head, rest = readme.split(start)
    readme = f'{head}{start}\n{table(released)}\n{end}{rest.split(end)[1]}'

    def mark(match):
        name = match[1].removeprefix('hermes tokenscope ').split()[0]
        return f'`{match[1]}`' + ('' if name in released['commands'] else DAGGER)

    head, rest = readme.split('## Everyday commands\n')
    commands, sep, tail = rest.partition('\n\n`profile`')  # the command table only: the prose below names flags too
    commands = '\n'.join(re.sub(rf'`([^`]+)`{DAGGER}?', mark, line.split(' | ')[0]) + line[len(line.split(' | ')[0]):]
                         for line in commands.split('\n'))
    return f'{head}## Everyday commands\n{commands}{sep}{tail}'


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--record', action='store_true', help='read the latest published package first (network)')
    args = parser.parse_args()
    if args.record:
        RELEASED.write_text(json.dumps(record(), indent=1) + '\n', encoding='utf-8', newline='\n')
    path = ROOT / 'README.md'
    released = json.loads(RELEASED.read_text(encoding='utf-8'))
    path.write_text(render(path.read_text(encoding='utf-8'), released), encoding='utf-8', newline='\n')
    print(f"README.md marked against tokenscope-ai {released['version']}")


if __name__ == '__main__':
    main()
