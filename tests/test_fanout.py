"""Speed guards without timing (#231): files are read in processes only where that pays and the caller is the command
line, the result is the same as reading them one by one, and stored request bodies are never parsed."""
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from tokenscope import claudecode, cli, fanout, sources

SID = 'sess-1'


def jsonl(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(x, separators=(',', ':')) + '\n' for x in lines), encoding='utf-8')


def turn(i, chars=90_000, sid=SID):
    base = dict(sessionId=sid, timestamp=f'2026-12-01T00:00:{i:02d}Z')
    use = dict(type='tool_use', id=f't{i}', name='Read', input={'file_path': '/w/a.py'})
    return [dict(base, type='assistant', requestId=f'r{i}', message=dict(id=f'm{i}', model='claude-x', content=[use])),
            dict(base, type='user', message=dict(content=[dict(type='tool_result', tool_use_id=f't{i}', content='x_y ' * (chars // 4))]))]


@pytest.fixture
def transcripts(tmp_path):
    """One session in two folders (resumed elsewhere), a subagent, and a branch."""
    shape = dict(type='api-request-shape', sessionId=SID, shapeHash='h', shape=dict(system='s' * 100, tools=[dict(name='T')]))
    sent = dict(type='api-request', sessionId=SID, shapeHash='h', timestamp='2026-12-01T00:00:00Z')
    said = dict(type='user', sessionId=SID, timestamp='2026-12-01T00:00:00Z', message=dict(content='hello'))
    jsonl(tmp_path / 'a' / f'{SID}.jsonl', said, shape, sent, *turn(1), *turn(2))
    jsonl(tmp_path / 'b' / f'{SID}.jsonl', said, shape, sent, *turn(3))
    jsonl(tmp_path / 'a' / SID / 'subagents' / 'agent-1.jsonl', *turn(4))
    jsonl(tmp_path / 'a' / 'other.jsonl', *turn(5, sid='other'))
    return tmp_path


def everything(root):
    read = set()
    return claudecode.load_tool_results(root, read=read), read, claudecode.load_contexts(root, {SID, 'other'})


def test_files_read_in_processes_give_the_same_answer(transcripts, monkeypatch):
    one_by_one = everything(transcripts)
    assert len(one_by_one[0]) == 5
    monkeypatch.setattr(fanout, 'WORKERS', 2)
    monkeypatch.setattr(fanout, 'MIN_BYTES', 0)
    with mock.patch.object(concurrent.futures, 'ProcessPoolExecutor', wraps=concurrent.futures.ProcessPoolExecutor) as pool:
        together = everything(transcripts)
    assert pool.call_count == 2
    assert together == one_by_one
    assert list(together[2][1]) == list(one_by_one[2][1])  # the order of contexts decides ties in a report


def test_without_processes_the_files_are_read_here(transcripts, monkeypatch):
    one_by_one = everything(transcripts)
    monkeypatch.setattr(fanout, 'WORKERS', 2)
    monkeypatch.setattr(fanout, 'MIN_BYTES', 0)
    with mock.patch.object(concurrent.futures, 'ProcessPoolExecutor', side_effect=PermissionError):
        assert everything(transcripts) == one_by_one


def test_few_bytes_and_library_callers_start_no_process(transcripts, monkeypatch, tmp_path):
    monkeypatch.setattr(fanout, 'WORKERS', 1)
    with mock.patch.object(concurrent.futures, 'ProcessPoolExecutor', side_effect=AssertionError('started a process')):
        cli.main(['today', '--home', str(tmp_path / 'none')])  # a test or a host passes its arguments
        assert fanout.WORKERS == 1
        with mock.patch.object(sys, 'argv', ['tokenscope', 'today', '--home', str(tmp_path / 'none')]):
            cli.main()
        assert fanout.WORKERS >= 1
        monkeypatch.setattr(fanout, 'WORKERS', 8)
        assert everything(transcripts)[0]  # far below MIN_BYTES


def test_a_stored_request_body_is_not_parsed(tmp_path, monkeypatch):
    jsonl(tmp_path / 'a' / f'{SID}.jsonl', {'type': 'api-request-blob', 'sessionId': SID, 'message': {'content': 'BODY "assistant"'}},
          *turn(1), {'type': 'api-request-blob', 'sessionId': 'only-a-blob', 'message': {}})
    parsed = []
    real = json.loads
    monkeypatch.setattr(claudecode.json, 'loads', lambda text: parsed.append(text) or real(text))
    rows, read, _ = everything(tmp_path)
    assert len(rows) == 1 and read == {SID, 'only-a-blob'}
    assert parsed and not any('BODY' in line for line in parsed)


def test_a_report_opens_only_the_transcripts_its_calls_need(tmp_path, monkeypatch):
    """A session's folder comes from its transcript; a report without folders, or without that session, need not open it."""
    claude, home = tmp_path / 'claude', tmp_path / 'home'
    for sid in ('old', 'new'):
        jsonl(claude / 'p' / f'{sid}.jsonl', dict(type='user', sessionId=sid, cwd=f'/w/{sid}', message=dict(content='hi')))
    monkeypatch.setattr(sources, 'agent_sessions', lambda home, only=None: {'claude-code': {'old', 'new'}})
    opened = []
    real = claudecode._lines
    monkeypatch.setattr(claudecode, '_lines', lambda path, *a, **k: opened.append(path.stem) or real(path, *a, **k))
    load = lambda **k: sources.load_sessions(home, dirs={'claude-code': claude}, **k)
    assert load(folders=False) == {} and opened == []
    assert set(load(rows=[{'session_id': 'new'}])) == {'new'} and opened == ['new']
    assert load()['old']['cwd'] == '/w/old' and sorted(opened) == ['new', 'new', 'old']


def pause(path):
    path.with_suffix('.on').touch()
    time.sleep(1)


KILLED = """
import sys
from pathlib import Path
from tokenscope import fanout
from tests.test_fanout import pause
if __name__ == '__main__':
    fanout.WORKERS, fanout.MIN_BYTES = 2, 0
    fanout.each(pause, map(Path, sys.argv[1:]))
"""


def test_the_processes_end_when_the_command_is_killed(tmp_path):
    root = str(Path(__file__).parents[1])
    (tmp_path / 'command.py').write_text(KILLED, encoding='utf-8')
    paths = [tmp_path / 'one', tmp_path / 'two']
    p = subprocess.Popen([sys.executable, str(tmp_path / 'command.py'), *map(str, paths)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, 'PYTHONPATH': root})
    try:
        until = time.monotonic() + 60
        while not all(x.with_suffix('.on').exists() for x in paths) and time.monotonic() < until:
            time.sleep(0.01)
        p.kill()
        p.communicate(timeout=30)  # the workers hold the output open: it ends when the last of them does
    finally:
        p.kill()
    assert all(x.with_suffix('.on').exists() for x in paths)


PLANTED = """
import sys
from pathlib import Path
sys.path[0] = sys.argv.pop(1)
from tokenscope import claudecode, fanout
if __name__ == '__main__':
    fanout.WORKERS, fanout.MIN_BYTES = 2, 0
    print(len(claudecode.load_tool_results(Path(sys.argv[1]))), fanout.ONE.acquire(False))
"""


@pytest.mark.parametrize('flags', [[], ['-E']])
def test_the_processes_import_nothing_from_the_current_folder(transcripts, tmp_path, flags):
    """A command runs in whatever repository its user, or the agent that started the MCP server, is in."""
    repo, ran = tmp_path / 'repo', tmp_path / 'ran'
    repo.mkdir()
    for name in ('multiprocessing', 'pickle', 'struct', 'tokenscope'):
        (repo / f'{name}.py').write_text(f'open({str(ran)!r}, "a").write({name!r})', encoding='utf-8')
    (tmp_path / 'command.py').write_text(PLANTED, encoding='utf-8')
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONSAFEPATH'}
    r = subprocess.run([sys.executable, *flags, str(tmp_path / 'command.py'), str(Path(__file__).resolve().parents[1]), str(transcripts)],
                       cwd=repo, env=env, capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == ['5', 'True'], r.stderr
    assert not ran.exists(), ran.read_text(encoding='utf-8')


def test_starting_the_processes_leaves_the_environment_as_it_was(transcripts, monkeypatch):
    monkeypatch.setattr(fanout, 'WORKERS', 2)
    monkeypatch.setattr(fanout, 'MIN_BYTES', 0)
    for before in (None, ''):
        monkeypatch.delenv('PYTHONSAFEPATH', raising=False) if before is None else monkeypatch.setenv('PYTHONSAFEPATH', before)
        everything(transcripts)
        assert os.environ.get('PYTHONSAFEPATH') == before


def test_a_hook_does_not_load_what_only_large_reports_need():
    """A third of the start of every hook, ingest and statusline went into importing these."""
    code = "import sys; from tokenscope import claudecode, cli, hookrun; print([m for m in ('logging', 'multiprocessing', 'concurrent.futures') if m in sys.modules])"
    r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
    assert r.stdout.strip() == '[]', r.stdout + r.stderr
