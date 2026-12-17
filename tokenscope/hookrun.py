"""`tokenscope hook <agent>`: the non-blocking agent-lifecycle entry used by the Claude Code and Codex plugins.

It starts one detached ingest and returns. It never exits non-zero, never reads more than 64 KiB of stdin, never
writes transcript content, and never waits for the ingest. The detached child is `tokenscope hook <agent>
--_run-ingest`: it runs `ingest <agent>` and records `<agent>.ok` only when that exits 0.

State lives in `<home>/tokenscope/hooks/` (mode 0700 on POSIX): `<agent>.lock` (holds the child pid; stale when that
process is gone, or after 6 hours as a guard against pid reuse), `<agent>.stamp` (mtime of the last start; runs less
than 60 s apart are skipped), `<agent>.ok` (mtime = start of the last successful ingest; no file means a full ingest,
else `--since` covers the time since then) and `hook.log` (bounded, fixed text only).
"""

import math
import os
import subprocess
import sys
import threading
import time

from . import sources

AGENTS = ('claude-code', 'codex')
DEBOUNCE_SECONDS = 60
STALE_LOCK_SECONDS = 6 * 3600
YOUNG_LOCK_SECONDS = 5
RETRY_FULL_SECONDS = 3600  # with no .ok, a failing full ingest is retried at most this often
MIN_SINCE_DAYS = 2
STDIN_LIMIT = 64 * 1024
LOG_LINES = 50
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)


def _drain_stdin():
    """Read and discard at most one 64 KiB chunk; never block on a TTY or on a pipe that stays silent."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return
        fd = sys.stdin.fileno()
    except (OSError, ValueError):
        return
    t = threading.Thread(target=lambda: _read(fd), daemon=True)
    t.start()
    t.join(0.25)


def _read(fd):
    try:
        os.read(fd, STDIN_LIMIT)
    except OSError:
        pass


def _write(path, text):
    """Truncating write that refuses a symlink where the OS can (POSIX O_NOFOLLOW)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)


def _alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, not ours
    return True


def _lock_is_live(path, now):
    try:
        age = now - path.stat().st_mtime
    except OSError:
        return False  # gone
    try:
        pid = int(path.read_text(encoding='ascii').strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if age < YOUNG_LOCK_SECONDS:  # just taken: its owner is still writing the pid
        return True
    return pid > 0 and age < STALE_LOCK_SECONDS and _alive(pid)  # an old empty lock is a crashed owner's


def _acquire(path, now):
    """Take the lock by O_EXCL with our pid in it from the first instant. A stale lock is reclaimed by an atomic
    rename, so of several racing reclaimers only one proceeds; a rename that moved a live lock puts it back."""
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _NOFOLLOW, 0o600)
        except FileExistsError:
            if _lock_is_live(path, now):
                return False
            grave = path.with_name(f'{path.name}.stale.{os.getpid()}.{threading.get_ident()}')
            try:
                os.rename(path, grave)
            except OSError:
                return False
            live = _lock_is_live(grave, now)  # replaced between our look and our rename?
            if live:
                try:
                    os.link(grave, path)
                except OSError:
                    pass
            grave.unlink(missing_ok=True)
            if live:
                return False
            continue
        try:
            with os.fdopen(fd, 'w', encoding='ascii') as f:
                f.write(str(os.getpid()))
        except BaseException:  # ENOSPC and the like: never leave an empty lock behind
            path.unlink(missing_ok=True)
            raise
        return True
    return False


def _log(directory, agent, event, error):
    """One fixed-text line: time, agent, event, exception class. Bounded to the last LOG_LINES lines."""
    try:
        path = directory / 'hook.log'
        try:
            lines = path.read_text(encoding='utf-8').splitlines()[-(LOG_LINES - 1):]
        except OSError:
            lines = []
        lines.append(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {agent} {event or '-'} {error}")
        _write(path, '\n'.join(lines) + '\n')
    except Exception:  # noqa: BLE001 - logging must never raise
        pass


def _child_command(agent, since):
    cmd = [sys.executable]
    if sys.version_info >= (3, 11):
        cmd.append('-P')  # no cwd on sys.path: the host's cwd is an untrusted repo (not -I: it hides user site)
    cmd += ['-m', 'tokenscope.cli', 'hook', agent, '--_run-ingest']
    if since:
        cmd += ['--since', str(since)]
    return cmd


def _spawn(agent, since, cwd):
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                  cwd=cwd)
    cmd = _child_command(agent, since)
    if os.name != 'nt':
        return subprocess.Popen(cmd, start_new_session=True, **kwargs)
    # Not DETACHED_PROCESS: a venv launcher's real python would then open a visible console.
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:  # leave a kill-on-close job object when the host allows it
        return subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kwargs)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        return subprocess.Popen(cmd, creationflags=flags, **kwargs)


def _since_days(ok, now):
    """None (everything) until an ingest has succeeded, then the days since its start plus one, at least two."""
    try:
        return max(MIN_SINCE_DAYS, math.ceil((now - ok.stat().st_mtime) / 86400) + 1)
    except OSError:
        return None


def _state_dir():
    directory = sources.hermes_home() / 'tokenscope' / 'hooks'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != 'nt':
        os.chmod(directory, 0o700)  # an existing directory too
    return directory


def trigger(agent, event=None, now=None):
    """Start a background ingest unless one is running or one started under 60 s ago. Returns True if started."""
    now = time.time() if now is None else now
    directory = None
    try:
        directory = _state_dir()
        lock, stamp = directory / f'{agent}.lock', directory / f'{agent}.stamp'
        if not _acquire(lock, now):
            return False
        try:
            ok = directory / f'{agent}.ok'
            wait = DEBOUNCE_SECONDS if ok.exists() else RETRY_FULL_SECONDS
            if stamp.exists() and now - stamp.stat().st_mtime < wait:
                lock.unlink()
                return False
            proc = _spawn(agent, _since_days(ok, now), directory)
            try:
                with open(lock, 'r+', encoding='ascii') as f:  # hand the lock to the child; it may already be done
                    f.write(str(proc.pid))
                    f.truncate()
            except OSError:
                pass
            _write(stamp, '')
            os.utime(stamp, (now, now))
            return True
        except BaseException:
            lock.unlink(missing_ok=True)
            raise
    except Exception as exc:  # noqa: BLE001 - a hook must never fail the agent
        if directory is not None:
            _log(directory, agent, event, type(exc).__name__)
        return False


def _release(lock):
    """Unlink the lock only if it is still ours: this process's pid, or its launcher's (a venv python.exe redirector)."""
    try:
        if lock.read_text(encoding='ascii').strip() in (str(os.getpid()), str(os.getppid())):
            lock.unlink(missing_ok=True)
    except OSError:
        pass


def run_ingest(args):
    """The detached child: ingest, record `<agent>.ok` (dated at the start) only on exit 0, release the lock."""
    started = time.time()
    directory = None
    try:
        directory = _state_dir()
        from . import cli, core
        rc = cli.main(['ingest', args.agent] + (['--since', str(args.since)] if args.since else []),
                      ingest_timeout=core.WRITER_TIMEOUT)  # background: never outwait a person's ingest
        if rc == 0:
            ok = directory / f'{args.agent}.ok'
            _write(ok, '')
            os.utime(ok, (started, started))
        else:
            _log(directory, args.agent, 'ingest', f'rc{rc}')
    except BaseException as exc:  # noqa: BLE001
        if directory is not None:
            _log(directory, args.agent, 'ingest', type(exc).__name__)
    finally:
        if directory is not None:
            _release(directory / f'{args.agent}.lock')
    return 0


def run(args):
    """CLI handler for ``tokenscope hook``. Always returns 0."""
    if args.run_ingest:
        return run_ingest(args)
    try:
        _drain_stdin()
        trigger(args.agent, args.event)
        if args.agent == 'codex':
            sys.stdout.write('{}\n')
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001
        pass
    return 0
