"""Every `tokenscope` command line in the docs uses commands and flags that exist.

Read: the README, the pages the documentation index lists above "Records of earlier work", and the plugin skills.
A line is a command when it starts with `tokenscope` (after `$`, a variable, `uvx`, `python -m` or `hermes`), in a code
block or in backticks. Only names are checked, not values: placeholders stay as they are.
"""

import argparse
import re
from pathlib import Path

import pytest

from tokenscope import cli

ROOT = Path(__file__).resolve().parents[1]
START = re.compile(r'^\s*(?:\$ )?(?:[A-Z_]+=\S* )*(?:uvx --from \S+ |pipx run --spec \S+ |python3? -m |hermes )?'
                   r'tokenscope (?![a-z -]+: )(?=\S)')  # not `tokenscope outcome: ...`, which is output
END = re.compile(r'\s(?:--|\||&&|;|\d?>|#)(?=\s|$)|[`"]')


def pages():
    index = (ROOT / 'docs' / 'README.md').read_text(encoding='utf-8').split('## Records of earlier work')[0]
    listed = dict.fromkeys(re.findall(r'\]\(([\w./-]+\.md)\)', index))
    return [ROOT / 'README.md', ROOT / 'docs' / 'README.md', *(ROOT / 'docs' / name for name in listed),
            *(ROOT / 'plugins' / 'shared-skills').glob('*/SKILL.md')]


def lines(text):
    """The lines of code blocks, and what stands in backticks outside them."""
    for i, part in enumerate(re.split(r'^[ \t]*```.*$', text, flags=re.M)):
        if i % 2:
            for line in re.sub(r'\\\n\s*', ' ', part).splitlines():
                yield line
                yield from re.findall(r'`([^`]+)`', line)
        else:
            yield from (span.replace('\n', ' ') for span in re.findall(r'`([^`]+)`', part))


def commands_of(parser):
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def wrong(line, parser):
    """What the command line names and the program does not have, else None."""
    start = START.match(line)
    if not start:
        return None
    words = END.split(line[start.end():])[0].replace('[', ' ').replace(']', ' ').split()
    known, path = set(parser._option_string_actions), []
    for i, word in enumerate(words):
        choices = commands_of(parser)
        if word.startswith('-'):
            flag = word.split('=')[0].rstrip('.,:)')
            if re.fullmatch(r'--[a-z0-9-]+', flag) and flag not in known:
                return f'`{" ".join(path)}` has no {flag}'
        elif choices and re.fullmatch(r'[a-z][a-z0-9-]*', word) and not (i and words[i - 1].startswith('-')):
            if word not in choices:
                return f'no command `{" ".join([*path, word])}`'
            parser, path = choices[word], [*path, word]
            known |= set(parser._option_string_actions)
    return None


def test_the_check_sees_a_command_or_flag_that_is_not_there():
    parser = cli.build_parser()
    assert wrong('tokenscope today --jsno', parser) and wrong('$ tokenscope outcome recrod --passed', parser)
    assert wrong('uvx --from tokenscope-ai tokenscope toady', parser)
    assert not wrong('hermes tokenscope experiment list --home <dir> | head --lines 3', parser)
    assert not wrong('tokenscope outcome run --session ID -- pytest --maxfail=1', parser)


@pytest.mark.docs
def test_every_command_line_in_the_docs_exists():
    parser = cli.build_parser()
    problems = [f'{page.relative_to(ROOT)}: {found} in: {line.strip()}' for page in pages()
                for line in lines(page.read_text(encoding='utf-8')) if (found := wrong(line, parser))]
    assert not problems, '\n'.join(problems)
