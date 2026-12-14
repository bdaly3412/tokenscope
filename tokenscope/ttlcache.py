"""A small bounded, thread-safe TTL cache with per-key single flight. Standard library only.

Used by the dashboard for route payloads and for the shared ledger / state.db scans (``sources``). One primitive
instead of several hand-rolled dicts, because the hand-rolled ones kept every key forever: a lock and a payload per
route x profile x date range, expired or not.

Guarantees:

* at most ``max_entries`` values, and (with ``weigh``) at most ``max_weight`` total weight; least recently used goes
  first, expired entries are swept on every insert; a value heavier than the whole budget is returned, never kept;
* one computation per key at a time: concurrent callers of the same key wait for the running one and share its
  result -- or its exception (a failing source is not hammered by every waiter); a failure is never cached;
* flight records exist only while a computation runs, so lock/flight bookkeeping is bounded by the number of
  concurrent callers, not by the number of keys ever seen;
* waiters read the finished flight, not the cache, so an eviction right after a computation cannot make them
  recompute it;
* ``stats()`` reports counters only; it never holds or exposes keys or values.

``accept(value)`` lets a caller reject a fresh value that does not cover what it needs (e.g. a scan whose window
starts too late); ``compute(old)`` then receives that fresh value so it can widen it. ``ttl <= 0`` disables storage
(every call computes, concurrent identical calls still coalesce).
"""
import threading
import time
from collections import OrderedDict

__all__ = ['TTLCache']


class _Flight:
    __slots__ = ('done', 'value', 'error', 'waiters')

    def __init__(self):
        self.done = threading.Event()
        self.value = self.error = None
        self.waiters = 0


class TTLCache:
    def __init__(self, ttl, max_entries, *, max_weight=None, weigh=None, clock=time.monotonic, name=''):
        if not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError('max_entries must be a positive integer')
        if max_weight is not None and weigh is None:
            raise ValueError('max_weight needs a weigh function')
        self.ttl, self.max_entries, self.max_weight, self.weigh = ttl, max_entries, max_weight, weigh
        self.name, self._clock = name, clock
        self._data = OrderedDict()  # key -> (stored at, value, weight); most recently used last
        self._flights = {}  # key -> _Flight, only while a computation runs
        self._guard = threading.Lock()
        self._weight = 0
        self._n = dict(hits=0, misses=0, coalesced=0, evictions=0, expired=0, failures=0, not_retained=0)
        self._wait_s = 0.0

    # ---- lookups ----------------------------------------------------------------------------------------------
    def _fresh(self, key, now):
        """Value under the guard, or None (expired entries are dropped)."""
        hit = self._data.get(key)
        if hit is None:
            return None
        if now - hit[0] >= self.ttl:
            self._drop(key, 'expired')
            return None
        self._data.move_to_end(key)
        return hit

    def _drop(self, key, why):
        _, _, w = self._data.pop(key)
        self._weight -= w
        self._n[why] += 1

    def get_or_compute(self, key, compute, accept=None, ttl=None):
        """Cached value for ``key`` if fresh (and accepted), else ``compute(old)``'s result, computed once for all
        concurrent callers. ``old`` is the fresh value ``accept`` rejected, or None."""
        while True:
            with self._guard:
                now = self._clock()
                hit = self._fresh(key, now) if self.ttl > 0 else None
                if hit is not None and (accept is None or accept(hit[1])):
                    self._n['hits'] += 1
                    return hit[1]
                flight = self._flights.get(key)
                if flight is None:
                    flight = self._flights[key] = _Flight()
                    self._n['misses'] += 1
                    old, mine = (hit[1] if hit is not None else None), True
                else:
                    flight.waiters += 1
                    self._n['coalesced'] += 1
                    mine = False
            if not mine:
                t0 = time.perf_counter()
                flight.done.wait()
                with self._guard:
                    self._wait_s += time.perf_counter() - t0
                if flight.error is not None:
                    raise flight.error
                if accept is None or accept(flight.value):
                    return flight.value
                continue  # the running computation did not cover this caller: go again (it may now widen)
            try:
                value = compute(old)
            except BaseException as exc:
                with self._guard:
                    self._n['failures'] += 1
                    del self._flights[key]
                    flight.error = exc
                flight.done.set()
                raise
            with self._guard:
                del self._flights[key]
                flight.value = value
                self._store(key, value)
            flight.done.set()
            return value

    def _store(self, key, value):
        if self.ttl <= 0:
            return
        if key in self._data:
            self._drop(key, 'evictions')
            self._n['evictions'] -= 1  # a replacement, not an eviction
        w = self.weigh(value) if self.weigh else 0
        if self.max_weight is not None and w > self.max_weight:
            self._n['not_retained'] += 1
            return
        now = self._clock()
        for k in [k for k, (t, _, _) in self._data.items() if now - t >= self.ttl]:
            self._drop(k, 'expired')
        self._data[key] = (now, value, w)
        self._weight += w
        while len(self._data) > self.max_entries or (self.max_weight is not None and self._weight > self.max_weight):
            self._drop(next(iter(self._data)), 'evictions')

    # ---- maintenance / diagnostics ------------------------------------------------------------------------------
    def clear(self):
        """Drop every stored value (running computations finish and store normally)."""
        with self._guard:
            self._data.clear()
            self._weight = 0

    def keys(self):
        with self._guard:
            return list(self._data)

    def __len__(self):
        with self._guard:
            return len(self._data)

    def stats(self):
        """Counters only (no keys, no values). ``weight`` is in the weigher's unit (documented by the owner)."""
        with self._guard:
            looked = self._n['hits'] + self._n['misses'] + self._n['coalesced']
            return dict(name=self.name, entries=len(self._data), max_entries=self.max_entries, weight=self._weight,
                        max_weight=self.max_weight, in_flight=len(self._flights),
                        waiting=sum(f.waiters for f in self._flights.values()), **self._n,
                        hit_rate=round((self._n['hits'] + self._n['coalesced']) / looked, 4) if looked else None,
                        wait_s=round(self._wait_s, 4))
