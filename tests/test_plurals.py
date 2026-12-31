import re

from test_codex import count, ctx, line, meta, use, write

from tokenscope.cli import main
from tokenscope.measure import plural

ONE = re.compile(r'\b1 (calls|sessions|requests)\b|\((s)\)')


def test_plural():
    assert [plural(n, 'call') for n in (0, 1, 2, 1000)] == ['0 calls', '1 call', '2 calls', '1,000 calls']


def test_one_of_something_is_not_said_in_the_plural(tmp_path, capsys, monkeypatch):
    write(tmp_path / 'codex', [meta(), ctx(), use(1, 'r1'), count(2, 110), line('event_msg', {'type': 'task_complete'}, 3)])
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'codex'))
    home = ['--home', str(tmp_path / 'home')]
    said = []
    for command in (['ingest', 'codex'], ['today'], ['week'], ['health'], ['models'], ['profile'], ['anomalies'],
                    ['composition'], ['session', 'latest'], ['optimise']):
        assert main(command + home) == 0, command
        said += [f'{command[0]}: {text}' for text in capsys.readouterr().out.splitlines() if ONE.search(text)]
    assert said == []
