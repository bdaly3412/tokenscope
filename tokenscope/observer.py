"""Bounded, fail-open worker for projected Hermes metadata."""

import logging
import queue
import sqlite3
import threading
from collections import Counter

from .core import connect_writer, insert, project

logger = logging.getLogger(__name__)


class Observer:
    def __init__(self, db_path, capacity=512):
        if capacity < 1:
            raise ValueError('capacity must be positive')
        self.db_path = db_path
        self.queue = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._counts = Counter({'worker_starts': 1})
        self._db = None
        self._warned = False
        self._thread = threading.Thread(target=self._run, name='tokenscope-writer', daemon=True)
        self._thread.start()

    def callback(self, hook):
        def observe(**payload):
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
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.warning('TokenScope observer shutdown timed out; queued metadata may be lost')
            return False
        return True

    def _write(self, row):
        with self._lock:
            pending = self._counts.copy()
        if self._db is None:
            self._db = connect_writer(self.db_path)
        with self._db:
            if row is not None:
                insert(self._db, row)
            self._db.executemany('''INSERT INTO observer_health VALUES (?, ?)
                ON CONFLICT(name) DO UPDATE SET count = count + excluded.count''', pending.items())
        with self._lock:
            self._counts.subtract(pending)
            self._counts = +self._counts
        self._warned = False

    def _persist(self, row=None):
        try:
            self._write(row)
        except (OSError, sqlite3.Error):
            if row is not None or not self._warned:
                with self._lock:
                    self._counts['write_errors'] += 1
            if not self._warned:
                logger.warning('TokenScope observer cannot write ledger; metadata may be lost')
                self._warned = True
            if self._db is not None:
                self._db.close()
                self._db = None

    def _run(self):
        try:
            while not self._stop.is_set() or not self.queue.empty():
                try:
                    row = self.queue.get(timeout=0.2)
                except queue.Empty:
                    with self._lock:
                        pending = bool(self._counts)
                    if pending:
                        self._persist()
                else:
                    try:
                        self._persist(row)
                    finally:
                        self.queue.task_done()
            with self._lock:
                pending = bool(self._counts)
            if pending:
                self._persist()
        finally:
            if self._db is not None:
                self._db.close()
