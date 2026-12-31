"""The README says what the code supports and what the latest release has (#201). Offline: the release is the record that
`python scripts/readme_sync.py --record` wrote to scripts/released.json."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

from tokenscope import cli, optimise, sources

ROOT = Path(__file__).resolve().parents[1]
RELEASED = json.loads((ROOT / 'scripts' / 'released.json').read_text(encoding='utf-8'))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync, quickstart = load('readme_sync'), load('quickstart_check')


def choices(parser):
    return next(a.choices for a in parser._actions if a.dest in ('command', 'source') and isinstance(a.choices, dict))


def test_source_table_covers_what_the_code_reads():
    ingest = set(choices(choices(cli.build_parser())['ingest']))
    assert ingest <= set(sources.SUPPORT) and set(sources.AGENT_READERS) <= ingest
    assert set(optimise.NAMED_AGENTS) == set(sources.AGENT_READERS)
    assert {k for k, s in sources.SUPPORT.items() if s['results']} == {'hermes', 'claude-code', *sources.RESULT_AGENTS}


@pytest.mark.docs
def test_readme_matches_the_code_and_the_latest_release():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert sync.render(readme, RELEASED) == readme, 'run python scripts/readme_sync.py'


@pytest.mark.docs
def test_every_command_the_readme_names_exists_and_unreleased_ones_are_marked():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    current = {*choices(cli.build_parser()), 'statusline'}
    table = readme.split('## Everyday commands\n')[1].split('\n\n`profile`')[0]
    named = [(c, mark) for row in table.splitlines() if row.startswith('| `')
             for c, mark in re.findall('`([^`]+)`(\u2020?)', row.split(' | ')[0])]
    assert len(named) > 20
    for text, mark in named:
        command = text.removeprefix('hermes tokenscope ')
        assert command in current, text
        assert bool(mark) == (command not in RELEASED['commands']), text
    for command in quickstart.commands(readme, released=True):
        assert command[0] in RELEASED['commands'], command


@pytest.mark.docs
def test_what_is_only_on_main_is_said_in_one_place():
    """Prose describes the release. The section names every unreleased command and source, so the two tables hold the only marks."""
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    commands = {*choices(cli.build_parser()), 'statusline'} - {*RELEASED['commands']}
    source_names = {s['name'] for k, s in sources.SUPPORT.items()
                    if k not in ('hermes', 'sdk') and k not in RELEASED['ingest'] or s['results'] and k not in RELEASED['tool_output']}
    assert ('\n## New on main\n' in readme) == bool(commands or source_names)
    if commands or source_names:
        section = readme.split('\n## New on main\n')[1].split('\n## ')[0]
        assert f"not in release {RELEASED['version']}." in section and f"published release, {RELEASED['version']}." in readme
        assert {c for c in commands if f'`{c}`' not in section} == set()
        assert {s for s in source_names if s not in section} == set()
    marked = [line for line in readme.splitlines() if sync.DAGGER in line and not line.startswith(('| `', '| [', '# '))]
    assert set(marked) <= {'A \u2020 marks what is [new on main](#new-on-main) and not in the release.'}


def test_marks_follow_the_record():
    readme = (f"{sync.TABLE[0]}\n{sync.TABLE[1]}\n## Everyday commands\n| `today`\u2020, `health` | x |\n\n"
              "`profile` reads")
    out = sync.render(readme, dict(commands=['today'], ingest=['codex'], tool_output=['hermes']))
    assert '| `today`, `health`\u2020 | x |' in out
    assert '[OpenCode](docs/opencode.md)\u2020 |' in out and '[Codex](docs/codex.md) |' in out and 'Yes\u2020' in out


def test_quickstart_skips_what_is_marked_unreleased():
    readme = ('\n## Quick start\n```bash\nuvx --from tokenscope-ai tokenscope init\n\n# new\u2020\n'
              'uvx --from tokenscope-ai tokenscope health\n```\n## Next\n')
    assert quickstart.commands(readme) == [['init'], ['health']]
    assert quickstart.commands(readme, released=True) == [['init']]
    with pytest.raises(SystemExit):
        quickstart.commands('\n## Quick start\n```bash\ntokenscope init\n```\n')
