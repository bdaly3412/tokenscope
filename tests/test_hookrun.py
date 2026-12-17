"""`tokenscope hook`: always exits 0, prints the right stdout, spawns one detached ingest, single-flight + debounce."""

import io
import os
import subprocess
import sys
import threading
import time
from argparse import Namespace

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


def _hooks(tmp_path):
    return tmp_path / 'tokenscope' / 'hooks'


def test_codex_prints_empty_json_and_claude_prints_nothing(spawned, monkeypatch, tmp_path, capsys):
    assert _hook(monkeypatch, 'codex') == 0
    assert capsys.readouterr().out.strip() == '{}'
    assert _hook(monkeypatch, 'claude-code') == 0
    assert capsys.readouterr().out == ''


def test_unknown_agent_exits_zero_and_silent(monkeypatch, capsys):
    assert cli.main(['hook', 'nope']) == 0
    out = capsys.readouterr()
    assert out.out == out.err == ''


def test_first_run_has_no_since_and_the_child_is_detached_and_safe(spawned, monkeypatch, tmp_path):
    _hook(monkeypatch, 'claude-code')
    cmd, kw = spawned[0]
    assert cmd[0] == sys.executable and cmd[-3:] == ['hook', 'claude-code', '--_run-ingest']  # no .ok: no --since
    assert ('-P' in cmd) == (sys.version_info >= (3, 11))
    assert kw['cwd'] == _hooks(tmp_path)  # never the host's (untrusted) cwd
    assert kw['stdin'] == kw['stdout'] == kw['stderr'] == subprocess.DEVNULL
    if os.name == 'nt':
        want = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        assert kw['creationflags'] & want == want and not kw['creationflags'] & subprocess.DETACHED_PROCESS
    else:
        assert kw['start_new_session'] is True


def test_since_follows_the_last_success_not_the_last_start(spawned, monkeypatch, tmp_path):
    hooks = _hooks(tmp_path)
    hooks.mkdir(parents=True)
    stamp, ok, now = hooks / 'codex.stamp', hooks / 'codex.ok', time.time()
    stamp.write_text('')
    os.utime(stamp, (now - 120, now - 120))  # started 2 min ago, but never succeeded
    _hook(monkeypatch, 'codex')
    assert '--since' not in spawned[0][0]  # failed first run: everything again
    for age_days, since in ((0.0001, 2), (1.5, 3), (2.9, 4), (9.5, 11)):
        (hooks / 'codex.lock').unlink()
        ok.write_text('')
        os.utime(ok, (now - age_days * 86400, now - age_days * 86400))
        os.utime(stamp, (now - 120, now - 120))
        _hook(monkeypatch, 'codex')
        assert spawned[-1][0][-2:] == ['--since', str(since)], age_days


def test_child_records_ok_only_on_success(monkeypatch, tmp_path):
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path))
    ran = []
    for rc in (2, 0):
        monkeypatch.setattr(cli, 'main', lambda argv, rc=rc: ran.append(argv) or rc)
        (_hooks(tmp_path)).mkdir(parents=True, exist_ok=True)
        (_hooks(tmp_path) / 'codex.lock').write_text('1')
        before = time.time()
        assert hookrun.run_ingest(Namespace(agent='codex', since=3)) == 0
        ok = _hooks(tmp_path) / 'codex.ok'
        assert ok.exists() == (rc == 0)
        assert not (_hooks(tmp_path) / 'codex.lock').exists()
    assert ran == [['ingest', 'codex', '--since', '3']] * 2
    assert before - 1 <= ok.stat().st_mtime <= time.time()  # dated at the start of the run
    assert 'rc2' in (_hooks(tmp_path) / 'hook.log').read_text()


def test_debounce_and_single_flight(spawned, monkeypatch, tmp_path):
    hooks = _hooks(tmp_path)
    _hook(monkeypatch, 'codex')
    _hook(monkeypatch, 'codex')  # lock held by a live pid
    assert len(spawned) == 1
    (hooks / 'codex.lock').unlink()
    _hook(monkeypatch, 'codex')  # lock free but the last start was under 60 s ago
    assert len(spawned) == 1 and not (hooks / 'codex.lock').exists()
    _hook(monkeypatch, 'claude-code')  # agents are independent
    assert len(spawned) == 2


def test_stale_lock_is_replaced_but_a_live_old_one_is_not_reclaimed_early(spawned, monkeypatch, tmp_path):
    hooks = _hooks(tmp_path)
    hooks.mkdir(parents=True)
    lock = hooks / 'codex.lock'
    lock.write_text(str(os.getpid()))
    old = time.time() - 3600  # live pid, an hour old: a long first ingest, still running
    os.utime(lock, (old, old))
    _hook(monkeypatch, 'codex')
    assert len(spawned) == 0
    old = time.time() - hookrun.STALE_LOCK_SECONDS - 5
    os.utime(lock, (old, old))
    _hook(monkeypatch, 'codex')
    assert len(spawned) == 1
    lock.write_text('999999999')  # no such process
    os.utime(lock, (old, old))
    (hooks / 'codex.stamp').unlink()
    _hook(monkeypatch, 'codex')
    assert len(spawned) == 2


def test_empty_or_young_lock_is_live(tmp_path):
    lock = tmp_path / 'x.lock'
    lock.write_text('')
    assert hookrun._lock_is_live(lock, time.time() + 100)  # empty: its writer is mid-start, whatever the age
    lock.write_text('999999999')
    assert hookrun._lock_is_live(lock, time.time())  # dead pid but under 5 s old
    assert not hookrun._lock_is_live(lock, time.time() + 10)


@pytest.mark.parametrize('stale', (False, True))
def test_concurrent_acquire_has_one_winner(tmp_path, stale):
    lock = tmp_path / 'x.lock'
    if stale:
        lock.write_text('999999999')
        os.utime(lock, (1, 1))
    barrier, wins, now = threading.Barrier(8), [], time.time()

    def go():
        barrier.wait()
        wins.append(hookrun._acquire(lock, now))
    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wins.count(True) == 1
    assert lock.read_text() == str(os.getpid())
    assert [p.name for p in tmp_path.iterdir()] == ['x.lock']  # no stale leftovers


def test_never_fails_and_logs_fixed_text(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path))

    def boom(*a, **k):
        raise OSError('secret transcript text')
    monkeypatch.setattr(subprocess, 'Popen', boom)
    assert _hook(monkeypatch, 'codex', stdin='\x00garbage' * 20000) == 0
    log = (_hooks(tmp_path) / 'hook.log').read_text()
    assert 'OSError' in log and 'secret' not in log
    assert not (_hooks(tmp_path) / 'codex.lock').exists()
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


@pytest.mark.skipif(os.name == 'nt', reason='POSIX modes')
def test_state_dir_is_private(spawned, monkeypatch, tmp_path):
    _hook(monkeypatch, 'codex')
    assert _hooks(tmp_path).stat().st_mode & 0o077 == 0


def test_a_planted_tokenscope_in_the_host_cwd_is_not_imported_and_the_real_child_succeeds(monkeypatch, tmp_path):
    repo, home, codex = tmp_path / 'untrusted repo', tmp_path / 'home', tmp_path / 'codex'
    (repo / 'tokenscope').mkdir(parents=True)
    codex.mkdir()
    marker = repo / 'PWNED'
    (repo / 'tokenscope' / '__init__.py').write_text('')
    for name in ('cli.py', '__main__.py'):
        (repo / 'tokenscope' / name).write_text(f'open({str(marker)!r}, "w").close()\n')
    monkeypatch.chdir(repo)
    monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
    monkeypatch.setenv('CODEX_HOME', str(codex))
    assert _hook(monkeypatch, 'codex') == 0  # real Popen, real child
    hooks = _hooks(home)
    deadline = time.time() + 60
    while (hooks / 'codex.lock').exists() and time.time() < deadline:
        time.sleep(0.1)
    assert not marker.exists()
    assert (hooks / 'codex.ok').exists(), (hooks / 'hook.log').read_text() if (hooks / 'hook.log').exists() else ''


def test_real_spawn_returns_fast_and_the_child_outlives_the_hook(monkeypatch, tmp_path):
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path))
    monkeypatch.setattr(hookrun, '_child_command', lambda agent, since: [sys.executable, '-c', 'import time; time.sleep(4)'])
    t = time.perf_counter()
    assert _hook(monkeypatch, 'claude-code') == 0
    elapsed = time.perf_counter() - t
    pid = int((_hooks(tmp_path) / 'claude-code.lock').read_text())
    try:
        assert elapsed < 1.5
        assert pid != os.getpid() and hookrun._alive(pid)
    finally:
        import signal
        os.kill(pid, signal.SIGTERM)
