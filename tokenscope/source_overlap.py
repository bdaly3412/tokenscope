"""Conservative read-only possible-overlap diagnostic for independent source pairs.

No provider request identity is available for native Codex and OpenCode records.
Matching metadata is a warning, never proof of duplication or a reason to drop a row.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import math


SOURCES = {'codex': 'cx-', 'opencode': 'oc-'}
ROW_LIMIT = 10_000
COMPARISON_LIMIT = 100_000
TIME_TOLERANCE = 2.0
OPTIONAL_COUNTS = ('cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
COLUMNS = ('session_id', 'provider', 'model', 'input_tokens', 'output_tokens',
           *OPTIONAL_COUNTS, 'started_at', 'ended_at')


def _sample(db, prefix):
    # The range addresses the event_id primary key; the additional row tells us whether the sample is incomplete.
    return list(db.execute(
        f"SELECT {', '.join(COLUMNS)} FROM requests WHERE event_id >= ? AND event_id < ? "
        "AND outcome = 'success' AND kind = 'main' ORDER BY started_at DESC, event_id DESC LIMIT ?",
        (prefix, prefix[:-1] + '.', ROW_LIMIT + 1)))


def _key(row):
    # Require independently reported totals and context. Do not turn missing values into zero.
    fields = tuple(row[k] for k in COLUMNS[:5])
    if not all(type(x) is str and x for x in fields[:3]):
        return None
    if not all(type(x) is int and x >= 0 for x in fields[3:]):
        return None
    return fields


def _time(value):
    return type(value) in (float, int) and math.isfinite(value)


def _compatible(native, span, agent):
    if any(native[k] is not None and span[k] is not None and native[k] != span[k] for k in OPTIONAL_COUNTS):
        return False
    if agent == 'opencode':
        # Unlike Codex's usage timestamp, OpenCode preserves both actual request endpoints.
        return _time(native['started_at']) and _time(span['started_at']) and (
            abs(native['started_at'] - span['started_at']) <= TIME_TOLERANCE)
    return True


def possible_overlap(db):
    """Report counts of native rows with at least one plausible matching OTLP span in this ledger.

    The bounded sample considers recent successful main rows only. No IDs or values leave this function.
    """
    pairs = {name + '/otlp': 0 for name in SOURCES}
    truncated, inspected, comparisons = False, {}, 0
    spans = _sample(db, 'otlp-')
    truncated |= len(spans) > ROW_LIMIT
    spans = spans[:ROW_LIMIT]
    inspected['otlp'] = len(spans)
    grouped = defaultdict(list)
    for span in spans:
        key = _key(span)
        if key is not None and _time(span['ended_at']):
            grouped[key].append(span)
    indexed = {}
    for key, rows in grouped.items():
        rows.sort(key=lambda r: r['ended_at'])
        indexed[key] = ([r['ended_at'] for r in rows], rows)
    for agent, prefix in SOURCES.items():
        native_rows = _sample(db, prefix)
        truncated |= len(native_rows) > ROW_LIMIT
        native_rows = native_rows[:ROW_LIMIT]
        inspected[agent] = len(native_rows)
        for native in native_rows:
            key = _key(native)
            end = native['started_at'] if agent == 'codex' else native['ended_at']
            if key not in indexed or not _time(end):
                continue
            times, rows = indexed[key]
            lo, hi = bisect_left(times, end - TIME_TOLERANCE), bisect_right(times, end + TIME_TOLERANCE)
            for i in range(lo, hi):
                if comparisons >= COMPARISON_LIMIT:
                    truncated = True
                    break
                comparisons += 1
                if _compatible(native, rows[i], agent):
                    pairs[agent + '/otlp'] += 1
                    break
            if comparisons >= COMPARISON_LIMIT:
                truncated = True
                break
    state = 'possible_overlap' if any(pairs.values()) else ('incomplete' if truncated else 'none_detected')
    return {'state': state, 'pairs': pairs, 'rows_sampled': inspected, 'truncated': truncated,
            'time_tolerance_seconds': TIME_TOLERANCE,
            'note': 'Possible matching metadata only; counts are native rows with a possible match, not proven duplicates. '
                    'No rows removed. A negative result cannot rule out missing metadata or other source pairs.'}
