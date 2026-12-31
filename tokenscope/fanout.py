"""Read many files at once in separate processes (#231). Parsing them is most of a report's time, and each file stands
alone. Only the command line turns this on: a host that imports TokenScope never gets child processes from it."""

import multiprocessing
import os
import sys
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

WORKERS = 1
MIN_BYTES = 32 << 20  # below this, starting the processes costs more than they save


def enable():
    global WORKERS
    WORKERS = min(8, os.cpu_count() or 1)


def _size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _end_with_parent():
    """In a worker: end when the process that started it does. One that is killed cannot stop its workers, and they would
    wait for work for good."""
    parent = multiprocessing.parent_process()

    def wait():
        parent.join()
        os._exit(1)

    threading.Thread(target=wait, daemon=True).start()


def each(fn, paths, *args):
    """``[fn(path, *args) for path in paths]``, in that order. ``fn`` is a module-level function that only reads. Where
    processes cannot be used (some sandboxes), it runs here."""
    paths = list(paths)
    if WORKERS > 1 and len(paths) > 1:
        sizes = [_size(p) for p in paths]
        if sum(sizes) >= MIN_BYTES:
            try:
                # spawn everywhere: a fork could copy a lock the dashboard's threads hold, forkserver needs a socket
                pool = ProcessPoolExecutor(min(WORKERS, len(paths)), multiprocessing.get_context('spawn'),
                                           initializer=_end_with_parent)
                try:
                    jobs = {i: pool.submit(fn, paths[i], *args) for i in sorted(range(len(paths)), key=lambda i: -sizes[i])}
                    return [jobs[i].result() for i in range(len(paths))]
                finally:  # the workers exit while the report goes on; 3.11 printed errors at exit when not waited for
                    pool.shutdown(wait=sys.version_info < (3, 12), cancel_futures=True)
            except (OSError, ImportError, BrokenProcessPool):
                pass
    return [fn(p, *args) for p in paths]
