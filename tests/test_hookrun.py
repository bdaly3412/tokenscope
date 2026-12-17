"""`tokenscope hook`: always exits 0, prints the right stdout, spawns one detached ingest, single-flight + debounce."""

import io
import os
import subprocess
import sys
import time

import pytest

from tokenscope import cli, hookrun


class _Proc:
    pid = os.getpid()  # a live pid, so the lock this run writes reads as held


@pytest.fixture
def spawned(monkeypatch, tmp_path):
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path))
    calls = []
    monkeypatch.setattr(subprocess, 'Popen', lambda cmd, **kw: calls.append((cmd, kw)) or _Proc())
    return calls


def _hook(monkeypatch, agent, stdin='{}'):
    monkeypatch.setattr(sys, 'stdin', io.StringIO(stdin))
    return cli.main(['hook', agent, '--event', 'SessionEnd'])


def test_codex_prints_empty_json_and_claude_prints_nothing(spawned, monkeypatch, tmp_path, capsys):
    assert _hook(monkeypatch, 'codex') == 0
    assert capsys.readouterr().out.strip() == '{}'
    assert _hook(monkeypatch, 'claude-code') == 0
    assert capsys.readouterr().out == ''


def test_first_run_ingests_history_then_since_two_and_is_detached(spawned, monkeypatch, tmp_path):
    _hook(monkeypatch, 'claude-code')
    cmd, kw = spawned[0]
    assert cmd == [sys.executable, '-m', 'tokenscope.cli', 'ingest', 'claude-code']  # no stamp yet: no --since
    assert kw['stdin'] == kw['stdout'] == kw['stderr'] == subprocess.DEVNULL
    if os.name == 'nt':
        want = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        assert kw['creationflags'] & want == want
    else:
        assert kw['start_new_session'] is True
    stamp = tmp_path / 'tokenscope' / 'hooks' / 'claude-code.stamp'
    os.utime(stamp, (time.time() - 120, time.time() - 120))
    (tmp_path / 'tokenscope' / 'hooks' / 'claude-code.lock').unlink()
    _hook(monkeypatch, 'claude-code')
    assert spawned[1][0][-2:] == ['--since', '2']


def test_debounce_and_single_flight(spawned, monkeypatch, tmp_path):
    hooks = tmp_path / 'tokenscope' / 'hooks'
    _hook(monkeypatch, 'codex')
    _hook(monkeypatch, 'codex')  # lock held by a live pid
    assert len(spawned) == 1
    (hooks / 'codex.lock').unlink()
    _hook(monkeypatch, 'codex')  # lock free but the last start was under 60 s ago
    assert len(spawned) == 1 and not (hooks / 'codex.lock').exists()
    _hook(monkeypatch, 'claude-code')  # agents are independent
    assert len(spawned) == 2


def test_stale_lock_is_replaced(spawned, monkeypatch, tmp_path):
    hooks = tmp_path / 'tokenscope' / 'hooks'
    hooks.mkdir(parents=True)
    lock = hooks / 'codex.lock'
    lock.write_text(str(os.getpid()))
    old = time.time() - hookrun.STALE_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    _hook(monkeypatch, 'codex')
    assert len(spawned) == 1
    lock.write_text('999999999')  # no such process
    (hooks / 'codex.stamp').unlink()
    _hook(monkeypatch, 'codex')
    assert len(spawned) == 2


def test_never_fails_and_logs_fixed_text(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path))

    def boom(*a, **k):
        raise OSError('secret transcript text')
    monkeypatch.setattr(subprocess, 'Popen', boom)
    assert _hook(monkeypatch, 'codex', stdin='\x00garbage' * 20000) == 0
    log = (tmp_path / 'tokenscope' / 'hooks' / 'hook.log').read_text()
    assert 'OSError' in log and 'secret' not in log
    assert not (tmp_path / 'tokenscope' / 'hooks' / 'codex.lock').exists()
    # home is a file: nothing can be created, still exit 0
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    monkeypatch.setenv('TOKENSCOPE_HOME', str(blocker))
    assert _hook(monkeypatch, 'claude-code') == 0
    assert capsys.readouterr().out.count('{}') == 1  # only the first (codex) call printed


def test_returns_quickly_on_a_silent_stdin(spawned, monkeypatch):
    r, w = os.pipe()  # open, never written: a naive read would block
    monkeypatch.setattr(sys, 'stdin', os.fdopen(r))
    t = time.perf_counter()
    assert cli.main(['hook', 'claude-code']) == 0
    assert time.perf_counter() - t < 1
    os.close(w)
