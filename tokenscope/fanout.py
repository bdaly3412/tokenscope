"""Read many files at once in separate processes (#231). Parsing them is most of a report's time, and each file stands
alone. Only the command line turns this on: a host that imports TokenScope never gets child processes from it."""

import os
import sys
import threading
from contextlib import contextmanager

WORKERS = 1
MIN_BYTES = 32 << 20  # below this, starting the processes costs more than they save
# One batch at a time: routes asked for at once do not each start their own readers, and the second one to want a file
# finds it read
ONE = threading.RLock()


class Gone(BaseException):
    """Whoever asked is no longer there. Not an ``Exception``: the cache then lets another waiter compute."""


class Turns:
    """One answer is computed at a time in a server: side by side, Python threads take longer together than one after
    the other. Those that read no tool output go first, so they are not held up by those that do."""

    def __init__(self):
        self._free = threading.Condition()
        self._busy, self._first = False, 0

    @contextmanager
    def turn(self, *, heavy, gone=None):
        """Raises ``Gone`` instead of taking a turn for a caller that ``gone()`` says has left."""
        with self._free:
            self._first += not heavy
            try:
                while self._busy or heavy and self._first:
                    if gone and gone():
                        raise Gone
                    self._free.wait(0.1)
                if gone and gone():
                    raise Gone
                self._busy = True
            finally:
                self._first -= not heavy
        try:
            yield
        finally:
            with self._free:
                self._busy = False
                self._free.notify_all()


def cpus():
    """The CPUs this process may use, which a container or ``taskset`` can make far fewer than the host's."""
    if hasattr(os, 'process_cpu_count'):  # 3.13
        return os.process_cpu_count() or 1
    if hasattr(os, 'sched_getaffinity'):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def enable():
    global WORKERS
    WORKERS = min(8, cpus())


def _size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _end_with_parent():
    """In a worker: end when the process that started it does. One that is killed cannot stop its workers, and they would
    wait for work for good."""
    import multiprocessing
    parent = multiprocessing.parent_process()

    def wait():
        parent.join()
        os._exit(1)

    threading.Thread(target=wait, daemon=True).start()


@contextmanager
def _safe_path():
    """Python processes started in here do not look for modules in the current folder, which may be anybody's repository:
    ``multiprocessing`` starts them with ``-c``, and that puts the folder before the standard library."""
    before = os.environ.get('PYTHONSAFEPATH')
    os.environ['PYTHONSAFEPATH'] = '1'
    try:
        yield
    finally:
        if before is None:
            del os.environ['PYTHONSAFEPATH']
        else:
            os.environ['PYTHONSAFEPATH'] = before


def each(fn, paths, *args):
    """``[fn(path, *args) for path in paths]``, in that order. ``fn`` is a module-level function that only reads. Where
    processes cannot be used (some sandboxes), it runs here."""
    paths = list(paths)
    with ONE:
        return _each(fn, paths, args)


def _each(fn, paths, args):
    if WORKERS > 1 and len(paths) > 1 and (sys.flags.safe_path or not sys.flags.ignore_environment):  # with -E, _safe_path says nothing
        sizes = [_size(p) for p in paths]
        if sum(sizes) >= MIN_BYTES:
            import multiprocessing  # here: a third of the start of every hook, ingest and statusline went into importing these
            from concurrent.futures import ProcessPoolExecutor
            from concurrent.futures.process import BrokenProcessPool
            try:
                # spawn everywhere: a fork could copy a lock the dashboard's threads hold, forkserver needs a socket
                with _safe_path():  # this starts a process too, multiprocessing's resource tracker
                    pool = ProcessPoolExecutor(min(WORKERS, len(paths)), multiprocessing.get_context('spawn'),
                                               initializer=_end_with_parent)
                try:
                    with _safe_path():
                        jobs = {i: pool.submit(fn, paths[i], *args) for i in sorted(range(len(paths)), key=lambda i: -sizes[i])}
                    return [jobs[i].result() for i in range(len(paths))]
                finally:  # the workers exit while the report goes on; 3.11 printed errors at exit when not waited for
                    pool.shutdown(wait=sys.version_info < (3, 12), cancel_futures=True)
            except (OSError, ImportError, BrokenProcessPool):
                pass
    return [fn(p, *args) for p in paths]
