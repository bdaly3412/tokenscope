"""What a new user meets with an installed TokenScope: answers that must be readable, true and followed by a step that works."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import synthetic_homes as S

from tokenscope import sources, whatif
from tokenscope.cli import main


@pytest.fixture
def home(tmp_path):
    h = S.Home(tmp_path)
    for i, agent in enumerate(S.AGENTS):
        h.add(agent, S.scenario(11 + i))
    h.ingest()
    return h


def test_whatif_tells_the_profiles_apart(home):
    text = home.cli('whatif', '--home', home.home)
    row = next(x for x in text.splitlines() if x.startswith('compress at 60K'))
    for name in ('claude-code', 'codex', 'opencode', 'default'):
        assert f'{name} ' in row  # they were all cut to "agent:" and "defaul"


def test_whatif_keeps_the_full_name_where_the_short_one_is_taken():
    assert whatif.labels(['agent:codex', 'codex', 'agent:opencode']) == ['agent:codex', 'codex', 'opencode']


def test_waste_says_which_rebuilds_could_not_be_judged(home):
    d = home.json('waste', '--home', home.home, '--source', 'claude-code', '--claude-dir', home.dirs['claude-code'], '--json')
    assert d['idle_gap_rebuilds_unknown'] == 3 and d['idle_gap_rebuilds'] == 0
    text = home.cli('waste', '--home', home.home, '--source', 'claude-code', '--claude-dir', home.dirs['claude-code'])
    assert '3 more calls may be rebuilds after an idle gap' in text  # silence read as: there were none


def test_projects_prints_no_heading_over_nothing(home):
    assert 'delegation trees' not in home.cli('projects', '--home', home.home)


OUTCOME = [['record', '--id', 'a', '--passed'], ['run', '--id', 'a', '--', sys.executable, '-c', '']]


def stored_session(home):
    return json.loads((home.home / 'tokenscope' / 'outcomes.jsonl').read_text().splitlines()[-1])['session_id']


def outcome(home, command, session, *extra):
    with home.world():
        return main(['outcome', command[0], '--session', session, *extra, '--home', str(home.home), *command[1:]])


@pytest.mark.parametrize('command', OUTCOME)
def test_outcome_takes_the_short_id_that_reports_print(home, command, capsys):
    short = sources.sid8('session-11-0')
    assert outcome(home, command, short) == 0
    err = capsys.readouterr().err
    assert stored_session(home) == 'session-11-0'
    assert f'{short} is the short id of one recorded session (' in err and 'session-11-0' not in err
    assert outcome(home, command, 'session-11-0', '--replace') == 0
    assert 'short id' not in capsys.readouterr().err


@pytest.mark.parametrize('command', OUTCOME)
def test_outcome_does_not_guess_between_sessions_of_one_short_id(home, command, capsys, monkeypatch):
    monkeypatch.setattr(sources, 'sid8', lambda s: 'abcd1234')
    assert outcome(home, command, 'abcd1234') == 0
    assert stored_session(home) == 'abcd1234' and 'is the short id of several recorded sessions' in capsys.readouterr().err


@pytest.mark.parametrize('command', OUTCOME)
def test_outcome_with_a_short_id_that_nothing_has_says_so(home, command, capsys):
    assert outcome(home, command, '0123abcd') == 0
    assert stored_session(home) == '0123abcd' and 'no call is recorded under 0123abcd' in capsys.readouterr().err


@pytest.mark.parametrize('where', ['under a file', 'no permission'])
def test_demo_that_cannot_write_says_so(tmp_path, capsys, where, monkeypatch):
    (tmp_path / 'file').write_text('x')
    out = tmp_path / 'file' / 'sub'
    if where == 'no permission':
        out = tmp_path / 'demo'

        def refuse(*a, **kw):
            raise PermissionError(13, 'Permission denied')

        monkeypatch.setattr('pathlib.Path.mkdir', refuse)
    assert main(['demo', '--out', str(out)]) == 2
    assert capsys.readouterr().err.startswith(f'tokenscope demo: cannot write to {out}: ')


def test_history_update_does_not_advise_itself(tmp_path, monkeypatch, capsys):
    import sqlite3

    from tokenscope import history

    assert main(['demo', '--out', str(tmp_path)]) == 0

    def refuse(*a, **kw):
        error = sqlite3.OperationalError('attempt to write a readonly database')
        error.sqlite_errorcode = sqlite3.SQLITE_READONLY
        raise error

    monkeypatch.setattr(history, 'roll', refuse)
    capsys.readouterr()
    assert main(['history', 'update', '--home', str(tmp_path)]) == 2
    out = json.dumps(capsys.readouterr())
    assert 'cannot be opened or written' in out and 'repairs that' not in out


def command(home, *args, **kw):
    """`tokenscope` as its own process on a demo home, so that its real stdout is under test."""
    env = dict({k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}, HOME=str(home), USERPROFILE=str(home),
               HERMES_HOME=str(home), TOKENSCOPE_AUTO_INGEST='0', CLAUDE_CONFIG_DIR=str(home / 'none'),
               CODEX_HOME=str(home / 'none'), OPENCODE_DATA_DIR=str(home / 'none'), XDG_DATA_HOME=str(home / 'none'),
               PYTHONPATH=str(Path(__file__).resolve().parents[1]), **kw.pop('env', {}))
    return subprocess.run([sys.executable, '-m', 'tokenscope', *args], env=env, cwd=home, stderr=subprocess.PIPE, timeout=120, **kw)


@pytest.fixture(scope='module')
def demo_home(tmp_path_factory):
    out = tmp_path_factory.mktemp('journey') / 'demo'
    assert main(['demo', '--out', str(out)]) == 0
    return out


@pytest.mark.parametrize(('args', 'code'), [
    (['optimise', '--json'], 0), (['export', '--format', 'otlp-json'], 0), (['export', '--format', 'jsonl'], 0),
    (['composition', '--json'], 0), (['today'], 0), (['check', '--max-week', '1'], 1)])  # a gate keeps its verdict
def test_a_reader_that_leaves_early_is_no_error(demo_home, args, code):
    read, write = os.pipe()
    os.close(read)  # `| head` has what it wanted: every write fails
    try:
        done = command(demo_home, *args, stdout=write)
    finally:
        os.close(write)
    assert done.returncode == code, done.stderr
    assert b'Traceback' not in done.stderr and b'BrokenPipe' not in done.stderr, done.stderr


@pytest.mark.parametrize('encoding', ['ascii', 'cp1252'])
def test_init_prints_a_folder_that_the_console_cannot_encode(tmp_path, encoding):
    home = tmp_path / 'p\u00e2th \u6f22'
    home.mkdir()
    done = command(home, 'init', env={'PYTHONIOENCODING': encoding}, stdout=subprocess.PIPE)
    assert done.returncode == 0, done.stderr
    assert b'\\u6f22' in done.stdout and b'No agent data found' in done.stdout
