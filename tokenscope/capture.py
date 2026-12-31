"""Were all the calls recorded? A question of its own: that every recorded call reports its tokens does not answer it.

A source that keeps a total of its own (OpenCode's sessions, Codex's running total) is compared at ingest with the calls read
from it. Per session the ledger keeps what the total holds and no call accounts for: counts and a hash of the session id. A
comparison takes that amount as the most that is missing. Rules: docs/measurement.md, "Calls that were never recorded".
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import core, sdk, sources
from .diagnose import DEFAULT_WEIGHTS
from .history import DAY, MAX_DAYS, UNDATED, Record, day_of, digest, kept_from, path_of
from .measure import COUNTERS, UNBOUNDED, bounds, plural

# Beside the requests, like core.REQUEST_TIMING, so no schema step: a ledger without it was never compared. No input count means
# that calls are missing and nothing says how large they were; no cache-write count, that the total does not split it off.
TABLE = '''CREATE TABLE IF NOT EXISTS session_capture (
    session TEXT PRIMARY KEY, first_at REAL, last_at REAL, input_tokens INTEGER, output_tokens INTEGER,
    cached_input_tokens INTEGER, cache_write_tokens INTEGER
) WITHOUT ROWID'''
OWN_TOTALS = {'agent:codex': 'codex', 'agent:opencode': 'opencode'}  # profile: what `ingest` calls the source
UNSIZED = dict.fromkeys(COUNTERS)
MOST = 2**53  # tokens a gap can have: more is a broken total, and SQLite could not add such numbers up


def shortfall(total, calls):
    """What `total` counts and `calls` (usage dicts) do not, per counter. None when the total cannot vouch for these calls: it
    lacks input or output, holds less than they do, or is out of all proportion."""
    out = {}
    for k in COUNTERS:
        have = [c.get(k) for c in calls]
        if total.get(k) is None or k == 'cache_write_tokens' and None in have:
            if k in ('input_tokens', 'output_tokens'):
                return None
            out[k] = None
            continue
        out[k] = total[k] - sum(v or 0 for v in have)
        if not 0 <= out[k] <= MOST:
            return None
    return out


def plus(a, b):
    """Two shortfalls of one session added up; a counter that either does not know stays unknown."""
    return {k: None if a[k] is None or b[k] is None else a[k] + b[k] for k in COUNTERS}


def summary(found):
    """What `ingest` reports: sessions compared, those with a gap, and the tokens missing where that is known."""
    gaps = [f['missing'] for f in found.values() if f['missing'] and _gap(f['missing'])]
    bare = sum(f['missing'] == UNSIZED for f in found.values())  # made calls and left no number: counted in both, with no total
    return dict(sessions_compared=sum(f['missing'] is not None for f in found.values()), sessions_with_gap=len(gaps),
                missing_tokens={k: sum(g[k] or 0 for g in gaps) for k in COUNTERS}, **({'sessions_without_numbers': bare} if bare else {}))


def compared(agent, s):
    """The line `ingest` prints about summary()."""
    lost, bare = s['missing_tokens'], s.get('sessions_without_numbers', 0)
    compared, short = s['sessions_compared'] - bare, s['sessions_with_gap'] - bare
    out = [f"compared with {agent}'s own totals: {plural(compared, 'session')}, {short} with use that is not in its recorded calls"
           + (f" (at least {lost['input_tokens']:,} input and {lost['output_tokens']:,} output tokens)" if short else '')] if compared else []
    if bare:
        out.append(f"{plural(bare, 'session')} made calls and left no count of tokens, so what was used is not known")
    return ('' if compared else f'{agent}: ') + '; '.join(out)


def save(path, found, replace=True, now=None):
    """Keep `found`, {session id: dict(missing=shortfall() or None, first=, last=)}, in the ledger at `path`. A session whose
    total vouches for nothing loses its entry, so it reads as not checked. `replace` False: other files of these sessions were
    not read this time, so an amount only grows. Kept as long as the history."""
    path, now = Path(path), time.time() if now is None else now
    if not any(f['missing'] and _gap(f['missing']) for f in found.values()) and not path.exists():
        return  # nothing recorded and nothing missing
    columns = ('session', 'first_at', 'last_at', *COUNTERS)
    grow = {'first_at': 'min(first_at, excluded.first_at)', **{k: f'max({k}, excluded.{k})' for k in columns[2:]}}
    with closing(core.connect_writer(path)) as db, core.writer_transaction(db):
        db.execute(TABLE)
        db.executemany('DELETE FROM session_capture WHERE session = ?', [(digest(s),) for s, f in found.items() if f['missing'] is None])
        db.executemany(f"INSERT INTO session_capture ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
                       'ON CONFLICT (session) DO UPDATE SET '
                       + ', '.join(f"{k} = {f'excluded.{k}' if replace else grow[k]}" for k in columns[1:]),
                       [(digest(s), f['first'], f['last'], *(f['missing'][k] for k in COUNTERS))
                        for s, f in found.items() if f['missing'] is not None])
        db.execute('DELETE FROM session_capture WHERE last_at < ?', (now - MAX_DAYS * 86400,))
        core.admit(db, path.resolve(), core.max_ledger_bytes(db))


def _gap(row):
    return row['input_tokens'] is None or any(row[k] for k in COUNTERS)


def _stored(db):
    return [dict(r) for r in db.execute('SELECT * FROM session_capture')] if core._has_table(db, 'session_capture') else []


def _stored_from(db):
    """(the time before which calls that were read are not all in this ledger, why); (None, None) when all are."""
    meta = sdk.file_meta(db)
    cut, why = meta.get('from'), 'ledger_full' if meta.get('floor') else 'expired'
    if cut is None and 'full' not in meta and _pruned(db):  # deleted by an earlier version, and not read again since
        cut = kept_from(db, time.time())
    if meta.get('since', 0) > (cut or 0):
        cut, why = meta['since'], 'not_read'
    return (None, None) if cut is None else (cut, why)


def check(db, name, since=None, summed=False):
    """Capture state of one ledger, for the sessions with calls from `since` on and those that may have lost some since:
    known_gap | not_checked (not every session was compared) | partly_stored (all were, and nothing is missing from what was read,
    but the ledger does not hold all of it: calls expired, it was full, or an ingest was told to begin later) | reconciled.
    `summed`: for a report that reads the daily history, which keeps the sums of calls that are no longer stored."""
    if name not in OWN_TOTALS and not core._has_table(db, 'session_capture'):  # `--db` reads any ledger as `default`
        return dict(state='not_checked', sessions=None, sessions_with_gap=None, sessions_not_checked=None, sessions_partly_stored=None,
                    stored_from=None, not_stored_because=None, missing_tokens=None)
    where, args = (' WHERE started_at >= ?', (since,)) if since is not None else ('', ())
    seen = {r[0] and digest(r[0]) for r in db.execute(f'SELECT DISTINCT session_id FROM requests{where}', args)}
    stored = {r['session']: r for r in _stored(db)}
    late = {s for s, r in stored.items() if since is None or r['last_at'] is None or r['last_at'] >= since}
    gaps = {s: r for s, r in stored.items() if _gap(r) and (s in seen or s in late)}
    cut, why = (None, None) if summed else _stored_from(db)
    if cut is not None and since is not None and cut <= since:
        cut = why = None
    partly = {s for s in late if cut is not None and stored[s]['first_at'] is not None and stored[s]['first_at'] < cut}
    unchecked = len(seen - stored.keys())
    sized = all(r['input_tokens'] is not None for r in gaps.values())
    return dict(state='known_gap' if gaps else 'not_checked' if unchecked or not (seen or partly) else 'partly_stored' if partly else 'reconciled',
                sessions=len(seen | gaps.keys() | partly), sessions_with_gap=len(gaps), sessions_not_checked=unchecked,
                sessions_partly_stored=len(partly), stored_from=cut if partly else None, not_stored_because=why if partly else None,
                missing_tokens={k: sum(r[k] or 0 for r in gaps.values()) for k in COUNTERS} if sized else None)


def not_stored(c):
    """Which calls that were read the ledger does not hold, in words; None when it has them all."""
    if not c['sessions_partly_stored']:
        return None
    what = f"calls from before {time.strftime('%Y-%m-%d', time.gmtime(c['stored_from']))} are "
    return what + {'expired': 'no longer stored', 'ledger_full': 'not stored, because the ledger is full (TOKENSCOPE_MAX_BYTES)',
                   'not_read': 'not stored, because `ingest` was told to begin there (--since)'}[c['not_stored_because']]


def reason(name, c):
    """One known gap in words."""
    lost = c['missing_tokens']
    return (f"{name}: its own totals count more than its recorded calls in {c['sessions_with_gap']:,} of {plural(c['sessions'], 'session')}, "
            + ('by an amount that is not known' if lost is None else
               f"by {lost['input_tokens']:,} input and {lost['output_tokens']:,} output tokens"))


def ledgers(home, only, since=None, summed=False):
    """{ledger name: check()} of the ledgers `only` names. One that cannot be read is left out: the report itself names it."""
    out = {}
    for name, folder in sources.profile_dirs(Path(home), sorted(only)) if only else ():
        try:
            with core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is not None:
                    out[name] = check(db, name, since, summed)
        except (OSError, sqlite3.Error):
            continue
    return out


def beside(home, profiles, since=None, summed=False):
    """What a verdict about these profiles says of their capture: {'profiles': {name: state}, 'notes': [...]}. A state that is
    not known withholds nothing by itself, so it is stated here."""
    states, notes, silent = ledgers(home, profiles, since, summed), [], []
    for name, c in states.items():
        if c['state'] == 'known_gap':
            notes.append(reason(name, c) + '. Set against the claim')
        if said := not_stored(c):
            notes.append(f'{name}: {said}')
        if name not in OWN_TOTALS:
            silent.append(name)
        elif c['sessions_not_checked']:
            notes.append(f"{name}: {c['sessions_not_checked']:,} of {c['sessions']:,} sessions were not compared with its own totals, so calls "
                         f'may be missing that this does not show (`tokenscope ingest {OWN_TOTALS[name]}` compares those that have a total)')
    if silent:
        hermes = any(not n.startswith('agent:') for n in silent)
        notes.append(f"{', '.join(silent)}: whether every call was recorded is not checked, no total of tokens to compare with"
                     + (" (Hermes' own count of answered main calls is compared)" if hermes else ''))
    return dict(profiles={name: c['state'] for name, c in states.items()}, notes=notes)


def _missing(home):
    """(profile, id hash, input tokens missing at most or None, entry) of every session with a known gap."""
    for name, folder in sources.profile_dirs(Path(home), list(OWN_TOTALS)):
        try:
            with core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                gaps = [r for r in _stored(db) if _gap(r)] if db else []
        except (OSError, sqlite3.Error):
            continue
        for r in gaps:
            size = r['input_tokens']
            if size is not None:  # the counters are compared one by one, so their differences need not fit together
                size = max(size, (r['cached_input_tokens'] or 0) + (r['cache_write_tokens'] or 0))
            yield name, r['session'], size, r


def _span(r):
    return -UNBOUNDED if r['first_at'] is None else r['first_at'], UNBOUNDED if r['last_at'] is None else r['last_at']


def load(home, rows=(), mult=None, hashed=False, cold=False):
    """{(profile, session id): (most weighted units missing, from, to)} for every session with a known gap; infinite when its
    size is not known. The id is the one `rows` use, or its hash for a session without any (and with `hashed`, the history).
    `cold`: as if none of it had been read from a cache, for a report that sends the calls to another model."""
    out, ids, factor = {}, {}, max([1.0, *(mult or {}).values()])  # which model made a missing call is not known: the dearest
    for name, session, size, r in _missing(home):
        if name not in ids:
            ids[name] = {} if hashed else {digest(s): s for s in {x['session_id'] for x in rows if x['profile'] == name} if s}
        r = dict(r, input_tokens=size, **(dict(cached_input_tokens=None, cache_write_tokens=None) if cold else {}))
        out[name, ids[name].get(session, session)] = (bounds(r, DEFAULT_WEIGHTS, factor)[1], *_span(r))
    return out


def writes(home, silent=()):
    """{(profile, id hash): (most tokens its missing calls wrote to cache, from, to)} for every session with a known gap. A 0 is
    no evidence where a model of that ledger never reports its writes (`silent`: measure.silent_writers)."""
    blind = {profile for profile, *_ in silent}
    return {(name, session): (UNBOUNDED if size is None else size if r['cache_write_tokens'] is None or name in blind else r['cache_write_tokens'],
                              *_span(r)) for name, session, size, r in _missing(home)}


def deleted(home, profiles, since, meta=None, now=None):
    """{profile: [(from, to)]}: the times after `since` whose calls TokenScope has deleted, or may have: they expired, or the
    ledger was full. Not the time before a record began, nor one of which the daily history shows that nothing went. Whole days,
    as the history has them, but the last ends where calls are still kept."""
    out, now = {}, time.time() if now is None else now
    for name, folder in sources.profile_dirs(Path(home), sorted(profiles)):
        ledger = folder / 'tokenscope' / 'ledger.sqlite3'
        try:
            with core.reader(ledger) as db:
                if db is None:
                    continue
                first = db.execute(f'SELECT min(started_at) FROM requests WHERE {core.dated()}').fetchone()[0]
                files, kept, stored = sdk.file_meta(db), kept_from(db, now), path_of(ledger).is_file()
                if first is not None and max(first, kept) <= since or not (stored or files.get('from') or _pruned(db)):
                    continue
            rec = Record(name, folder, now, meta or {})
        except (OSError, sqlite3.Error):
            continue  # the report itself refuses a ledger that cannot be read
        spans = [(d, d) for d, x in rec.days.items() if d != UNDATED and x['calls'] > x['live']]
        spans += [(g['first'], g['last']) for g in rec.gaps if g['why'] in ('pruned', 'replaced')]
        spans = [(a * DAY, kept if b == day_of(kept) else (b + 1) * DAY) for a, b in spans]
        if files.get('from') and not (stored and files.get('filled')):  # calls that were never stored, and that no history has
            spans.append((0, files['from']))
        if rec.lost:
            spans.append((0, kept))
        if spans := sorted(s for s in spans if s[1] > since):
            out[name] = spans
    return out


def _pruned(db):
    return core._has_table(db, 'observer_health') and db.execute(
        "SELECT 1 FROM observer_health WHERE name = 'pruned' AND count > 0").fetchone() is not None


def expired_before(home, profiles, since, now):
    """Those of `profiles` that recorded calls before `since` and have deleted only such calls: all they recorded after it is
    still there, though their first row is later. A call is kept for its time to the second, so a second is no gap."""
    out = set()
    for name, folder in sources.profile_dirs(Path(home), sorted(profiles)):
        try:
            with core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                gone = db is not None and core.deleted_until(db)
                if gone and not (gone[1] and gone[0] > since + 1):  # else one of the calls after it is known to be deleted
                    out.add(name)
        except (OSError, sqlite3.Error):
            continue
    return out - deleted(home, out, since + 1, now=now).keys() if out else out


def gone_before(spans, profiles, a, b):
    """The time up to which calls of a <= t < b are, or may be, among the `deleted` ones of these profiles; None when none are."""
    return max((min(hi, b) for p in profiles for lo, hi in (spans or {}).get(p, ()) if lo < b and hi > a), default=None)


def within(gaps, profiles, a, b):
    """{(profile, session id): most units} of the gaps that may lie in a <= t < b: when a missing call ran is not known, so a
    session that touches the period counts in full."""
    return {key: most for key, (most, first, last) in (gaps or {}).items() if key[0] in profiles and first < b and last >= a}


def who(gaps):
    """The ledgers and sessions behind these gaps, {(profile, session id): ...}, in words."""
    names, n = sorted({p for p, _ in gaps}), len(gaps)
    return (f"{' and '.join(names)} counted more use in {n:,} session{'s' if n > 1 else ''} than "
            f"{'their' if len(names) > 1 else 'its'} recorded calls hold")
