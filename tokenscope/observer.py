"""Bounded, fail-open worker for projected Hermes metadata."""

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
        with self._lock:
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
        self._warned = False

    def _persist(self, row=None):
        for attempt in range(self._retries + 1):
            try:
                self._write(row)
                return
            except (OSError, sqlite3.Error) as error:
                code = getattr(error, 'sqlite_errorcode', 0) & 255
                busy = code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                if busy and attempt < self._retries:
                    if row is not None:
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
                return

    def _maintain(self):
        if self._db is not None:
            try:
                maintain(self._db, self.db_path, self._max_bytes)
            except (OSError, sqlite3.Error):
                with self._lock:
                    self._counts['maintenance_errors'] += 1

    def _flush_health(self):
        with self._lock:
            pending = bool(self._counts)
        if pending:
            self._persist()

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
                if self._db is not None and time.monotonic() >= next_maintenance:
                    self._maintain()
                    self._flush_health()
                    next_maintenance = time.monotonic() + 1
            # Open/migrate even if close raced startup and no callback was received.
            if self._db is None:
                self._flush_health()
            self._maintain()
            self._flush_health()
        finally:
            if self._db is not None:
                self._db.close()
