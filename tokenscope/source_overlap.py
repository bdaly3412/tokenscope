"""Conservative read-only possible-overlap diagnostic for independent source pairs.

Matching metadata is a warning, never proof of duplication or a reason to drop a row.
Event-ID prefixes identify compatible formats, not authenticated provenance.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import math


SOURCES = {'codex': 'cx-', 'opencode': 'oc-', 'claude-code': 'cc-', 'otlp': 'otlp-'}
PAIRS = (('codex', 'otlp'), ('opencode', 'otlp'), ('claude-code', 'otlp'),
         ('codex', 'other-id'), ('opencode', 'other-id'), ('other-id', 'otlp'))
ROW_LIMIT = 10_000
COMPARISON_LIMIT = 100_000
TIME_TOLERANCE = 2.0
OPTIONAL_COUNTS = ('cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
COLUMNS = ('session_id', 'provider', 'model', 'input_tokens', 'output_tokens',
           *OPTIONAL_COUNTS, 'started_at', 'ended_at')


def _sample(db, source):
    # Known prefixes use event_id primary-key ranges. Other-ID rows have no reliable producer identity.
    inside = 'event_id >= ? AND event_id < ?'
    if source == 'other-id':
        where = ' AND '.join(f'NOT ({inside})' for _ in SOURCES)
        args = [v for p in SOURCES.values() for v in (p, p[:-1] + '.')]
    else:
        prefix = SOURCES[source]
        where, args = inside, [prefix, prefix[:-1] + '.']
    return list(db.execute(
        f"SELECT {', '.join(COLUMNS)} FROM requests WHERE {where} "
        "AND outcome = 'success' AND kind = 'main' ORDER BY started_at DESC, event_id DESC LIMIT ?",
        (*args, ROW_LIMIT + 1)))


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


def _completion_time(row, source):
    # Codex usage records and Claude transcript rows have a usage/message timestamp, not a request interval.
    if source in ('codex', 'claude-code'):
        return row['started_at'] if _time(row['started_at']) else None
    if _time(row['started_at']) and _time(row['ended_at']) and row['started_at'] <= row['ended_at']:
        return row['ended_at']
    return None


def _compatible(left, right, source):
    if any(left[k] is not None and right[k] is not None and left[k] != right[k] for k in OPTIONAL_COUNTS):
        return False
    if source in ('opencode', 'other-id'):
        # Both request endpoints are available for these formats.
        return abs(left['started_at'] - right['started_at']) <= TIME_TOLERANCE
    return True


def _index(rows, source):
    grouped = defaultdict(list)
    unavailable = 0
    for row in rows:
        key, end = _key(row), _completion_time(row, source)
        if key is None or end is None:
            unavailable += 1
        else:
            grouped[key].append((end, row))
    indexed = {}
    for key, entries in grouped.items():
        entries.sort(key=lambda r: r[0])
        indexed[key] = ([t for t, _ in entries], [r for _, r in entries])
    return indexed, unavailable


def possible_overlap(db):
    """Count left-hand rows with at least one plausible match in each selected format pair.

    The bounded sample considers recent successful main rows only. No IDs or values leave this function.
    """
    pairs = {left + '/' + right: 0 for left, right in PAIRS}
    truncated, inspected, uncomparable, comparisons = False, {}, {}, 0
    samples, indices = {}, {}
    for source in (*SOURCES, 'other-id'):
        rows = _sample(db, source)
        truncated |= len(rows) > ROW_LIMIT
        samples[source] = rows[:ROW_LIMIT]
        inspected[source] = len(samples[source])
        indices[source], uncomparable[source] = _index(samples[source], source)
    for left, right in PAIRS:
        indexed = indices[right]
        for row in samples[left]:
            key, end = _key(row), _completion_time(row, left)
            if key not in indexed or end is None:
                continue
            times, candidates = indexed[key]
            lo, hi = bisect_left(times, end - TIME_TOLERANCE), bisect_right(times, end + TIME_TOLERANCE)
            for i in range(lo, hi):
                if comparisons >= COMPARISON_LIMIT:
                    truncated = True
                    break
                comparisons += 1
                if _compatible(row, candidates[i], left):
                    pairs[left + '/' + right] += 1
                    break
            if comparisons >= COMPARISON_LIMIT:
                truncated = True
                break
    state = 'possible_overlap' if any(pairs.values()) else ('incomplete' if truncated else 'none_detected')
    return {'state': state, 'pairs': pairs, 'rows_sampled': inspected, 'uncomparable_rows': uncomparable,
            'truncated': truncated, 'time_tolerance_seconds': TIME_TOLERANCE,
            'note': 'Possible matching metadata only; counts are left-hand rows with a possible match, not proven duplicates '
                    'or additive across pairs. ID formats are not authenticated sources; other-id has unknown producer. '
                    'No rows removed. A negative result cannot rule out uncomparable rows or other source pairs.'}
