"""Bounded, fail-open worker for projected Hermes metadata.

Several writers can share one ledger: a gateway and a CLI on the same profile, or an old and a new plugin
instance while a reload hands over (the old one is closed through ``ctx.on_unload``). SQLite's write lock
serialises them and the event-id primary key makes replays idempotent. The worker runs off the agent's
thread, so it can wait for the lock. Health counters stay in memory until they can be written, and a busy
ledger is counted as an error only when a row is actually lost.
"""

import logging
import queue
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path

from .core import (HEALTH_RESERVE, LedgerFull, add_health, admit, connect_writer, insert,
                   maintain, max_ledger_bytes, project, retention_window, runtime_setting,
                   writer_transaction)

logger = logging.getLogger(__name__)

# Housekeeping (checkpoint, expiry) runs each second while there is work for it, otherwise once a minute,
# so an idle observer does not take the ledger's write lock every second.
MAINTAIN_BUSY_S = 1.0
MAINTAIN_IDLE_S = 60.0
# At shutdown, wait at most this long for another writer to release the lock so the health counters
# (including `dropped`) are saved rather than discarded. Always within the close() timeout.
FINAL_FLUSH_S = 2.0


def _busy(error):
    code = getattr(error, 'sqlite_errorcode', 0) & 255
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class Observer:
    def __init__(self, db_path, capacity=None):
        if capacity is not None and capacity < 1:
            raise ValueError('capacity must be positive')
        self.db_path = db_path
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._counts = Counter({'worker_starts': 1})
        self._db = None
        self._warned = False
        self._thread = None
        self._wrote = False
        self._flush_deadline = 0.0
        try:
            self.queue = queue.Queue(maxsize=capacity or runtime_setting('TOKENSCOPE_QUEUE_CAPACITY', 512, 1, 8192))
            self._max_bytes = max_ledger_bytes()
            self._retention = retention_window()
            self._retries = runtime_setting('TOKENSCOPE_WRITE_RETRIES', 3, 0, 5)
        except ValueError as error:
            logger.warning('TokenScope observer disabled: %s', error)
            self._stop.set()
        else:
            self._thread = threading.Thread(target=self._run, name='tokenscope-writer', daemon=True)
            self._thread.start()

    def callback(self, hook):
        def observe(**payload):
            if self._stop.is_set():
                return
            try:
                row = project(hook, payload)
            except ValueError:
                with self._lock:
                    self._counts['invalid'] += 1
                return
            with self._lock:
                if self._stop.is_set():
                    return
                try:
                    self.queue.put_nowait(row)
                except queue.Full:
                    self._counts['dropped'] += 1
        return observe

    def close(self, timeout=3):
        """Stop accepting work and give the worker a bounded time to drain."""
        # The margin covers the one write attempt still in flight at the deadline and timer granularity.
        budget = FINAL_FLUSH_S if timeout is None else max(0.0, min(FINAL_FLUSH_S, timeout - 0.5))
        with self._lock:
            if not self._stop.is_set():
                self._flush_deadline = time.monotonic() + budget
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if self._thread is not None and self._thread.is_alive():
            logger.warning('TokenScope observer shutdown timed out; queued metadata may be lost')
            return False
        return True

    def _write(self, row):
        with self._lock:
            pending = self._counts.copy()
        if self._db is None:
            self.db_path = Path(self.db_path).resolve()
            self._db = connect_writer(self.db_path, max_bytes=self._max_bytes, retention_seconds=self._retention)
        with writer_transaction(self._db):
            if row is not None and not insert(self._db, row, self._retention):
                with self._lock:
                    self._counts['duplicates'] += 1
                return
            if pending:
                add_health(self._db, pending)
            admit(self._db, self.db_path, self._max_bytes, reserve=HEALTH_RESERVE if row is not None else 0)
        with self._lock:
            self._counts.subtract(pending)
            self._counts = +self._counts
        self._wrote = self._wrote or row is not None
        self._warned = False

    def _persist(self, row=None):
        """Write one row, or only the pending health counters when ``row`` is None.

        A busy ledger is retried with backoff; a row counts as lost only once every retry has failed.
        Counters stay in memory when a write fails, so a busy counters-only flush is simply deferred to
        the next one: it loses nothing and is not an error. Return False only for that deferral.
        """
        attempts = self._retries + 1 if row is not None else 1
        for attempt in range(attempts):
            try:
                self._write(row)
                return True
            except (OSError, sqlite3.Error) as error:
                busy = _busy(error)
                if busy and row is None:
                    return False
                if busy and attempt + 1 < attempts:
                    with self._lock:
                        self._counts['retried'] += 1
                    time.sleep(min(0.025 * 2**attempt, 0.1))
                    continue
                disk = isinstance(error, LedgerFull)
                if not busy and not disk and self._db is not None:
                    self._db.close()
                    self._db = None
                with self._lock:
                    if row is not None:
                        self._counts['dropped'] += 1
                        self._counts['disk_dropped' if disk else 'retry_exhausted' if busy else 'permanent'] += 1
                    if not disk and (row is not None or not self._warned):
                        self._counts['write_errors'] += 1
                if not self._warned:
                    logger.warning('TokenScope ledger %s; metadata may be lost',
                                   'disk budget exhausted' if disk else 'busy' if busy else 'unavailable')
                self._warned = True
                return True

    def _maintain(self):
        """Run housekeeping; return True if more is likely due soon."""
        if self._db is None:
            return False
        wrote, self._wrote = self._wrote, False
        try:
            return maintain(self._db, self.db_path, self._max_bytes) or wrote
        except (OSError, sqlite3.Error) as error:
            with self._lock:
                # Another writer holding the lock only postpones housekeeping; nothing is lost.
                self._counts['maintenance_deferred' if _busy(error) else 'maintenance_errors'] += 1
            return True

    def _flush_health(self, until=None):
        """Save pending counters. With ``until`` (shutdown), keep retrying a busy ledger until then.

        Return False only when shutdown gave up on a busy ledger.
        """
        while True:
            with self._lock:
                if not self._counts:
                    return True
            if self._persist() or until is None:
                return True
            if time.monotonic() >= until:
                logger.warning('TokenScope ledger busy at shutdown; health counters not saved')
                return False
            time.sleep(0.05)

    def _run(self):
        next_maintenance = time.monotonic()
        try:
            while not self._stop.is_set() or not self.queue.empty():
                try:
                    row = self.queue.get(timeout=0.2)
                except queue.Empty:
                    self._flush_health()
                else:
                    try:
                        self._persist(row)
                    finally:
                        self.queue.task_done()
                now = time.monotonic()
                if self._db is not None and now >= next_maintenance:
                    due_soon = self._maintain()
                    self._flush_health()
                    next_maintenance = time.monotonic() + (MAINTAIN_BUSY_S if due_soon else MAINTAIN_IDLE_S)
                elif self._wrote:
                    next_maintenance = min(next_maintenance, now + MAINTAIN_BUSY_S)
            # Open/migrate even if close raced startup and no callback was received.
            if self._db is None and not self._flush_health(until=self._flush_deadline):
                return  # the ledger stayed busy until the deadline; do not spend more of close()'s time
            self._maintain()
            self._flush_health(until=self._flush_deadline)
        finally:
            if self._db is not None:
                self._db.close()
