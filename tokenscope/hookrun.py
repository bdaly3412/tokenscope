"""`tokenscope hook <agent>`: the non-blocking agent-lifecycle entry used by the Claude Code and Codex plugins.

It starts one detached `tokenscope ingest <agent> --since 2` and returns. It never exits non-zero, never reads more
than 64 KiB of stdin, never writes transcript content, and never waits for the ingest.

State lives in `<home>/tokenscope/hooks/`: `<agent>.lock` (holds the child pid; stale when that process is gone or the
file is older than 10 minutes, so a crashed child cannot wedge it), `<agent>.stamp` (mtime of the last start; runs less
than 60 s apart are skipped) and `hook.log` (bounded, fixed text only).
"""

import os
import subprocess
import sys
import threading
import time

from . import sources

AGENTS = ('claude-code', 'codex')
DEBOUNCE_SECONDS = 60
STALE_LOCK_SECONDS = 600
STDIN_LIMIT = 64 * 1024
LOG_LINES = 50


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
        pid = int(path.read_text(encoding='ascii').strip() or 0)
    except (OSError, ValueError):
        pid, age = 0, 0.0
        if path.exists():  # unreadable or half-written: give the writer a moment, then treat as stale
            try:
                age = now - path.stat().st_mtime
            except OSError:
                return False
            return age < 5
        return False
    return age < STALE_LOCK_SECONDS and _alive(pid)


def _acquire(path, now):
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_is_live(path, now):
                return False
            try:
                path.unlink()
            except OSError:
                return False
            continue
        os.close(fd)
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
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    except Exception:  # noqa: BLE001 - logging must never raise
        pass


def _spawn(agent, since):
    cmd = [sys.executable, '-m', 'tokenscope.cli', 'ingest', agent]
    if since:
        cmd += ['--since', str(since)]
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == 'nt':
        kwargs['creationflags'] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | subprocess.CREATE_NO_WINDOW)
    else:
        kwargs['start_new_session'] = True
    return subprocess.Popen(cmd, **kwargs)


def trigger(agent, event=None, now=None):
    """Start a background ingest unless one is running or one started under 60 s ago. Returns True if started."""
    now = time.time() if now is None else now
    directory = None
    try:
        directory = sources.hermes_home() / 'tokenscope' / 'hooks'
        directory.mkdir(parents=True, exist_ok=True)
        lock, stamp = directory / f'{agent}.lock', directory / f'{agent}.stamp'
        if not _acquire(lock, now):
            return False
        try:
            first = not stamp.exists()
            if not first and now - stamp.stat().st_mtime < DEBOUNCE_SECONDS:
                lock.unlink()
                return False
            proc = _spawn(agent, None if first else 2)
            lock.write_text(str(proc.pid), encoding='ascii')
            stamp.write_text('', encoding='ascii')
            os.utime(stamp, (now, now))
            return True
        except BaseException:
            try:
                lock.unlink()
            except OSError:
                pass
            raise
    except Exception as exc:  # noqa: BLE001 - a hook must never fail the agent
        if directory is not None:
            _log(directory, agent, event, type(exc).__name__)
        return False


def run(args):
    """CLI handler for ``tokenscope hook``. Always returns 0."""
    try:
        _drain_stdin()
        trigger(args.agent, args.event)
        if args.agent == 'codex':
            sys.stdout.write('{}\n')
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001
        pass
    return 0
