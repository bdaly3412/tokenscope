"""Conservative read-only possible-overlap diagnostic for independent source pairs, in one ledger and across ledgers.

Matching metadata is a warning, never proof of duplication or a reason to drop a row.
Event-ID prefixes and ledger location identify compatible formats, not authenticated provenance.
The table of source pairs and what covers each is docs/source-overlap.md.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import math
import os
from pathlib import Path
import sqlite3

from . import sdk, sources
from .core import reader


SOURCES = {'codex': 'cx-', 'opencode': 'oc-', 'claude-code': 'cc-', 'otlp': 'otlp-'}
PAIRS = (('codex', 'otlp'), ('opencode', 'otlp'), ('claude-code', 'otlp'),
         ('codex', 'other-id'), ('opencode', 'other-id'), ('other-id', 'otlp'),
         ('claude-code', 'other-id'), ('otlp', 'otlp'))
# Across ledgers every family is compared with every family, itself included. 'hermes' is an unprefixed row of a
# profile ledger (only the observer writes those); 'other-id' is an unprefixed row of an agent ledger (SDK, `record`).
FAMILIES = ('hermes', 'claude-code', 'codex', 'opencode', 'other-id', 'otlp')
CROSS_PAIRS = tuple((a, b) for i, a in enumerate(FAMILIES) for b in FAMILIES[i:])
USAGE_TIME_ONLY = ('claude-code', 'codex')  # one usage/message timestamp, not a request interval
LEDGER_LIMIT = 256
CROSS_ROW_LIMIT = 300_000  # successful rows over all ledgers together; see _shares
ROW_LIMIT = 100_000  # successful main rows per format in one ledger
COMPARISON_LIMIT = 2_000_000  # for each of the two checks
TIME_TOLERANCE = 2.0
OPTIONAL_COUNTS = ('cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
COLUMNS = ('session_id', 'provider', 'model', 'input_tokens', 'output_tokens',
           *OPTIONAL_COUNTS, 'started_at', 'ended_at')


def _sample(db, source):
    """The newest ``ROW_LIMIT`` rows of a format, and how many older ones were left out."""
    # Known prefixes use event_id primary-key ranges. Other-ID rows have no reliable producer identity.
    inside = 'event_id >= ? AND event_id < ?'
    if source == 'other-id':
        where = ' AND '.join(f'NOT ({inside})' for _ in SOURCES)
        args = [v for p in SOURCES.values() for v in (p, p[:-1] + '.')]
    else:
        prefix = SOURCES[source]
        where, args = inside, [prefix, prefix[:-1] + '.']
    selected = f"FROM requests WHERE {where} AND outcome = 'success' AND kind = 'main'"
    rows = list(db.execute(
        f"SELECT event_id, {', '.join(COLUMNS)} {selected} ORDER BY started_at DESC, event_id DESC LIMIT ?",
        (*args, ROW_LIMIT + 1)))
    if len(rows) <= ROW_LIMIT:
        return rows, 0
    return rows[:ROW_LIMIT], db.execute(f'SELECT count(*) {selected}', args).fetchone()[0] - ROW_LIMIT


def _hit(limit, maximum, skipped, **detail):
    return {'limit': limit, 'max': maximum, 'skipped': skipped, **detail}


# What one unit of each limit is, and of what it skipped.
LIMITS = {'rows_per_format': ('rows per format', 'older rows'), 'rows': ('rows over all ledgers', 'older rows'),
          'ledgers': ('ledgers', 'ledgers'), 'comparisons': ('comparisons', 'rows that were not fully compared')}


def describe_limits(report):
    """One plain clause for each limit a check hit: what it was and what was skipped."""
    return '; '.join(f"skipped {h['skipped']:,} {LIMITS[h['limit']][1]} (limit: {h['max']:,} {LIMITS[h['limit']][0]})"
                     for h in report.get('limits_hit', ()))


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
    if source in USAGE_TIME_ONLY:
        return row['started_at'] if _time(row['started_at']) else None
    if _time(row['started_at']) and _time(row['ended_at']) and row['started_at'] <= row['ended_at']:
        return row['ended_at']
    return None


def _compatible(left, right, source):
    if any(left[k] is not None and right[k] is not None and left[k] != right[k] for k in OPTIONAL_COUNTS):
        return False
    if source in ('opencode', 'other-id', 'otlp'):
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


def possible_overlap(db, matched=None):
    """Count left-hand rows with at least one plausible match in each selected format pair (``pairs``), and the distinct
    rows on either side of any match (``matched_rows``).

    The bounded sample considers recent successful main rows only. No values leave this function; the event ids of the
    matched rows are added to ``matched`` when given, so a caller can count rows once across checks.
    """
    pairs = {left + '/' + right: 0 for left, right in PAIRS}
    inspected, uncomparable, comparisons = {}, {}, 0
    samples, indices, older, unfinished = {}, {}, {}, {}
    for source in (*SOURCES, 'other-id'):
        samples[source], skipped = _sample(db, source)
        if skipped:
            older[source] = skipped
        inspected[source] = len(samples[source])
        indices[source], uncomparable[source] = _index(samples[source], source)
    either = set()  # event ids on either side of a match

    def partner(pair, row, source, indexed, first=0, last=None, swapped=False):
        """The first compatible row in ``indexed`` near ``row``, or None; ``swapped``: ``row`` is the right-hand one."""
        nonlocal comparisons
        key, end = _key(row), _completion_time(row, source)
        if key not in indexed or end is None:
            return None
        times, candidates = indexed[key]
        lo, hi = bisect_left(times, end - TIME_TOLERANCE), bisect_right(times, end + TIME_TOLERANCE)
        for i in range(max(lo, first), hi if last is None else min(hi, last)):
            if comparisons >= COMPARISON_LIMIT:
                unfinished[pair] = unfinished.get(pair, 0) + 1
                break
            comparisons += 1
            other = candidates[i]
            if _compatible(other, row, pair.split('/')[0]) if swapped else _compatible(row, other, source):
                return other
        return None

    def ordered(source):
        return ((i, row) for _, group in indices[source].values() for i, row in enumerate(group))

    for left, right in PAIRS:
        # A format paired with itself compares each row with later ones only: never with itself, and N copies count N-1.
        for i, row in ordered(left) if left == right else ((-1, row) for row in samples[left]):
            other = partner(left + '/' + right, row, left, indices[right], i + 1)
            if other is not None:
                pairs[left + '/' + right] += 1
                either.update((row['event_id'], other['event_id']))
    # A left-hand row stops at its first partner, so other right-hand rows may match too. Looked for only now, so that
    # these comparisons cannot lower the pair counts above.
    for left, right in PAIRS:
        if not pairs[left + '/' + right]:
            continue
        for i, row in ordered(right) if left == right else ((None, row) for row in samples[right]):
            if row['event_id'] not in either and partner(left + '/' + right, row, right, indices[left], last=i,
                                                         swapped=True) is not None:
                either.add(row['event_id'])
    if matched is not None:
        matched.update(either)
    hits = []
    if older:
        hits.append(_hit('rows_per_format', ROW_LIMIT, sum(older.values()), by_format=older))
    if unfinished:
        hits.append(_hit('comparisons', COMPARISON_LIMIT, sum(unfinished.values()), by_pair=unfinished))
    state = 'possible_overlap' if any(pairs.values()) else ('incomplete' if hits else 'none_detected')
    return {'state': state, 'pairs': pairs, 'matched_rows': len(either), 'rows_sampled': inspected,
            'uncomparable_rows': uncomparable,
            'truncated': bool(hits), 'limits_hit': hits, 'time_tolerance_seconds': TIME_TOLERANCE,
            'note': 'This ledger only. Possible matching metadata only; pair counts are left-hand rows with a possible match, not proven duplicates '
                    'or additive across pairs; matched_rows counts each row on either side of a match once. ID formats are not authenticated sources; other-id has unknown producer. '
                    'No rows removed. A negative result cannot rule out uncomparable rows or other source pairs.'}


def home_of(db_path):
    """The home whose reports sum the ledger at ``db_path``, or None when it does not sit in a home's layout."""
    path = Path(os.path.abspath(db_path))
    if path.name != 'ledger.sqlite3' or path.parent.name != 'tokenscope':
        return None
    owner = path.parents[1]  # the home, a profile or an agent directory
    if owner.parent.name == 'agents' and owner.parents[1].name == 'tokenscope':
        return owner.parents[2]
    return owner.parents[1] if owner.parent.name == 'profiles' else owner


def _count_rows(db):
    return db.execute("SELECT count(*) FROM requests WHERE outcome = 'success'").fetchone()[0]


def _ledger_rows(db, limit):
    return list(db.execute(
        f"SELECT event_id, request_id, {', '.join(COLUMNS)} FROM requests WHERE outcome = 'success' "
        'ORDER BY started_at DESC LIMIT ?', (limit,)))


def _shares(counts):
    """Split ``CROSS_ROW_LIMIT`` over ledgers: small ledgers are read whole, and what they leave goes to the large."""
    shares, left = [0] * len(counts), CROSS_ROW_LIMIT
    for position, i in enumerate(sorted(range(len(counts)), key=counts.__getitem__)):
        shares[i] = min(counts[i], left // (len(counts) - position))
        left -= shares[i]
    return shares


def _family(event_id, agent_ledger):
    named = next((name for name, prefix in SOURCES.items() if event_id.startswith(prefix)), None)
    return named or ('other-id' if agent_ledger else 'hermes')


def _request_key(row):
    """The hash of the provider request id a row carries, or None. Transcript rows already store the hash."""
    event_id, request_id = row['event_id'], row['request_id']
    if type(request_id) is not str or not request_id or request_id == event_id:
        return None
    return request_id if event_id.startswith('cc-') else sdk.request_hash(request_id)


def _no_contradiction(left, right):
    return all(left[k] is None or right[k] is None or left[k] == right[k] for k in (*COLUMNS[1:5], *OPTIONAL_COUNTS))


def cross_ledger_overlap(db_path, matched_into=None):
    """Count rows that another ledger of the same home may also hold, by format pair. Reports sum ledgers, so such a
    request would be counted twice. Two rows may match by a shared provider request id, or by the same metadata as
    the one-ledger check. Nothing is removed: across ledgers no id is proven to be provider-issued in both.

    Bounded: at most ``LEDGER_LIMIT`` ledgers, ``CROSS_ROW_LIMIT`` successful rows over all of them,
    ``COMPARISON_LIMIT`` candidate comparisons; ``limits_hit`` says which were reached and what was skipped.
    Only counts leave this function; (ledger path, event id) of every row on either side of a match is added to
    ``matched_into`` when given, so a caller can count rows once across checks."""
    home = home_of(db_path)
    if home is None:
        return {'state': 'not_checked', 'note': 'The ledger is not inside a TokenScope home, so the other ledgers '
                                                 'its reports would sum are unknown.'}
    rows, unreadable, uncomparable = [], 0, 0
    by_key, by_request = defaultdict(list), defaultdict(list)
    present = [(name, directory / 'tokenscope' / 'ledger.sqlite3') for name, directory in sources.profile_dirs(home)]
    present = [(name, path) for name, path in present if path.is_file()]
    readable = []
    for name, path in present[:LEDGER_LIMIT]:
        try:
            with reader(path) as db:
                readable.append((name, path, _count_rows(db)))
        except (OSError, sqlite3.Error):
            unreadable += 1
    ledgers = len(present[:LEDGER_LIMIT])
    older, older_ledgers = 0, 0
    shares = _shares([count for _, _, count in readable])
    for ledger, ((name, path, _), share) in enumerate(zip(readable, shares), 1):
        try:
            with reader(path) as db:
                count, found = _count_rows(db), _ledger_rows(db, share)
        except (OSError, sqlite3.Error):
            unreadable += 1
            continue
        if count > len(found):
            older, older_ledgers = older + count - len(found), older_ledgers + 1
        for row in found:
            if type(row['event_id']) is not str:
                uncomparable += 1
                continue
            family = _family(row['event_id'], name.startswith('agent:'))
            key, end, request = _key(row), _completion_time(row, family), _request_key(row)
            entry = (len(rows), ledger, family, row, end)
            rows.append(entry)
            if key is not None and end is not None:
                by_key[key].append(entry)
            if request is not None:
                by_request[request].append(entry)
            if request is None and (key is None or end is None):
                uncomparable += 1

    order = {family: i for i, family in enumerate(FAMILIES)}
    matched = defaultdict(set)  # pair -> rows of its first family (of the earlier ledger, for a family with itself)
    comparisons, unfinished, either = 0, set(), set()

    def count(left, right):
        a, b = order[left[2]], order[right[2]]
        if a < b or (a == b and left[1] < right[1]):  # every match is seen from both sides; this is one of them
            matched[left[2] + '/' + right[2]].add(left[0])
            either.add(left[0])
            either.add(right[0])

    for group, timed in [(g, False) for g in by_request.values()] + [(g, True) for g in by_key.values()]:
        if len({e[1] for e in group}) < 2:
            continue  # one ledger only
        if timed:
            group.sort(key=lambda e: e[4])
            times = [e[4] for e in group]
        for left in group:
            lo, hi = (bisect_left(times, left[4] - TIME_TOLERANCE), bisect_right(times, left[4] + TIME_TOLERANCE)) \
                if timed else (0, len(group))
            for i in range(lo, hi):
                if comparisons >= COMPARISON_LIMIT:
                    unfinished.add(left[0])
                    break
                comparisons += 1
                right = group[i]
                if left[1] == right[1]:
                    continue
                if not _no_contradiction(left[3], right[3]):
                    continue
                if timed and not (left[2] in USAGE_TIME_ONLY or right[2] in USAGE_TIME_ONLY) \
                        and abs(left[3]['started_at'] - right[3]['started_at']) > TIME_TOLERANCE:
                    continue
                count(left, right)

    hits = []
    if len(present) > LEDGER_LIMIT:
        hits.append(_hit('ledgers', LEDGER_LIMIT, len(present) - LEDGER_LIMIT))
    if older:
        hits.append(_hit('rows', CROSS_ROW_LIMIT, older, ledgers_cut=older_ledgers))
    if unfinished:
        hits.append(_hit('comparisons', COMPARISON_LIMIT, len(unfinished)))
    if matched_into is not None:
        matched_into.update((os.path.abspath(readable[rows[i][1] - 1][1]), rows[i][3]['event_id']) for i in either)
    pairs = {a + '/' + b: len(matched[a + '/' + b]) for a, b in CROSS_PAIRS}
    state = 'possible_overlap' if any(pairs.values()) else (
        'incomplete' if hits or unreadable else 'none_detected')
    return {'state': state, 'pairs': pairs, 'matched_rows': len(either), 'ledgers_checked': ledgers, 'unreadable_ledgers': unreadable,
            'rows_sampled': len(rows), 'uncomparable_rows': uncomparable, 'truncated': bool(hits), 'limits_hit': hits,
            'time_tolerance_seconds': TIME_TOLERANCE,
            'note': 'Rows in different ledgers that may be the same request, which reports would count twice. Not proven '
                    'duplicates, pairs not additive (matched_rows counts each matched row once), no rows removed. A negative result cannot rule out '
                    'uncomparable rows, failed calls or rows outside the bounded sample.'}
