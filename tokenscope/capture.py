"""Were all the calls recorded? A question of its own: that every recorded call reports its tokens does not answer it.

A source that keeps a total of its own (OpenCode's sessions, Codex's running total) is compared at ingest with the calls read
from it. Per session the ledger keeps what the total holds and no call accounts for: counts and a hash of the session id. A
comparison takes that amount as the most that is missing. Rules: docs/measurement.md, "Calls that were never recorded".
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import core, sources
from .diagnose import DEFAULT_WEIGHTS
from .history import MAX_DAYS, digest
from .measure import COUNTERS, UNBOUNDED, bounds

# Beside the requests, like core.REQUEST_TIMING, so no schema step: a ledger without it was never compared. No input count means
# that calls are missing and nothing says how large they were; no cache-write count, that the total does not split it off.
TABLE = '''CREATE TABLE IF NOT EXISTS session_capture (
    session TEXT PRIMARY KEY, first_at REAL, last_at REAL, input_tokens INTEGER, output_tokens INTEGER,
    cached_input_tokens INTEGER, cache_write_tokens INTEGER
) WITHOUT ROWID'''
OWN_TOTALS = {'agent:codex': 'codex', 'agent:opencode': 'opencode'}  # profile: what `ingest` calls the source
UNSIZED = dict.fromkeys(COUNTERS)


def shortfall(total, calls):
    """What `total` counts and `calls` (usage dicts) do not, per counter. None when the total cannot vouch for these calls: it
    lacks input or output, or holds less than they do."""
    out = {}
    for k in COUNTERS:
        have = [c.get(k) for c in calls]
        if total.get(k) is None or k == 'cache_write_tokens' and None in have:
            if k in ('input_tokens', 'output_tokens'):
                return None
            out[k] = None
            continue
        out[k] = total[k] - sum(v or 0 for v in have)
        if out[k] < 0:
            return None
    return out


def plus(a, b):
    """Two shortfalls of one session added up; a counter that either does not know stays unknown."""
    return {k: None if a[k] is None or b[k] is None else a[k] + b[k] for k in COUNTERS}


def summary(found):
    """What `ingest` reports: sessions compared, those with a gap, and the tokens missing where that is known."""
    gaps = [f['missing'] for f in found.values() if f['missing'] and _gap(f['missing'])]
    return dict(sessions_compared=sum(f['missing'] is not None for f in found.values()), sessions_with_gap=len(gaps),
                missing_tokens={k: sum(g[k] or 0 for g in gaps) for k in COUNTERS})


def compared(agent, s):
    """The line `ingest` prints about summary()."""
    lost = s['missing_tokens']
    return (f"compared with {agent}'s own totals: {s['sessions_compared']} sessions, {s['sessions_with_gap']} with use that is not in its "
            'recorded calls' + (f" (at least {lost['input_tokens']:,} input and {lost['output_tokens']:,} output tokens)" if s['sessions_with_gap'] else ''))


def save(path, found, replace=True, now=None):
    """Keep `found`, {session id: dict(missing=shortfall() or None, first=, last=)}, in the ledger at `path`. A session whose
    total vouches for nothing loses its entry, so it reads as not checked. `replace` False: other files of these sessions were
    not read this time, so an amount only grows. Kept as long as the history."""
    path, now = Path(path), time.time() if now is None else now
    if not any(f['missing'] and _gap(f['missing']) for f in found.values()) and not path.exists():
        return  # nothing recorded and nothing missing
    columns = ('session', 'first_at', 'last_at', *COUNTERS)
    grow = {'first_at': 'min(first_at, excluded.first_at)', **{k: f'max({k}, excluded.{k})' for k in columns[2:]}}
    limit = core.max_ledger_bytes()
    with closing(core.connect_writer(path, max_bytes=limit)) as db, core.writer_transaction(db):
        db.execute(TABLE)
        db.executemany('DELETE FROM session_capture WHERE session = ?', [(digest(s),) for s, f in found.items() if f['missing'] is None])
        db.executemany(f"INSERT INTO session_capture ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
                       'ON CONFLICT (session) DO UPDATE SET '
                       + ', '.join(f"{k} = {f'excluded.{k}' if replace else grow[k]}" for k in columns[1:]),
                       [(digest(s), f['first'], f['last'], *(f['missing'][k] for k in COUNTERS))
                        for s, f in found.items() if f['missing'] is not None])
        db.execute('DELETE FROM session_capture WHERE last_at < ?', (now - MAX_DAYS * 86400,))
        core.admit(db, path.resolve(), limit)


def _gap(row):
    return row['input_tokens'] is None or any(row[k] for k in COUNTERS)


def _stored(db):
    return [dict(r) for r in db.execute('SELECT * FROM session_capture')] if core._has_table(db, 'session_capture') else []


def check(db, name, since=None):
    """Capture state of one ledger, for the sessions with calls from `since` on and those that may have lost some since:
    known_gap | reconciled (every session was compared and nothing is missing) | not_checked (anything else)."""
    if name not in OWN_TOTALS and not core._has_table(db, 'session_capture'):  # `--db` reads any ledger as `default`
        return dict(state='not_checked', sessions=None, sessions_with_gap=None, sessions_not_checked=None, missing_tokens=None)
    where, args = (' WHERE started_at >= ?', (since,)) if since is not None else ('', ())
    seen = {r[0] and digest(r[0]) for r in db.execute(f'SELECT DISTINCT session_id FROM requests{where}', args)}
    stored = {r['session']: r for r in _stored(db)}
    gaps = {s: r for s, r in stored.items() if _gap(r) and (s in seen or since is None or r['last_at'] is None or r['last_at'] >= since)}
    unchecked = len(seen - stored.keys())
    sized = all(r['input_tokens'] is not None for r in gaps.values())
    return dict(state='known_gap' if gaps else 'reconciled' if seen and not unchecked else 'not_checked',
                sessions=len(seen | gaps.keys()), sessions_with_gap=len(gaps), sessions_not_checked=unchecked,
                missing_tokens={k: sum(r[k] or 0 for r in gaps.values()) for k in COUNTERS} if sized else None)


def reason(name, c):
    """One known gap in words."""
    lost = c['missing_tokens']
    return (f"{name}: its own totals count more than its recorded calls in {c['sessions_with_gap']:,} of {c['sessions']:,} sessions, "
            + ('by an amount that is not known' if lost is None else
               f"by {lost['input_tokens']:,} input and {lost['output_tokens']:,} output tokens"))


def ledgers(home, only, since=None):
    """{ledger name: check()} of the ledgers `only` names. One that cannot be read is left out: the report itself names it."""
    out = {}
    for name, folder in sources.profile_dirs(Path(home), sorted(only)) if only else ():
        try:
            with core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is not None:
                    out[name] = check(db, name, since)
        except (OSError, sqlite3.Error):
            continue
    return out


def beside(home, profiles, since=None):
    """What a verdict about these profiles says of their capture: {'profiles': {name: state}, 'notes': [...]}. A state that is
    not known withholds nothing by itself, so it is stated here."""
    states, notes, silent = ledgers(home, profiles, since), [], []
    for name, c in states.items():
        if c['state'] == 'known_gap':
            notes.append(reason(name, c) + '. Set against the claim')
        if name not in OWN_TOTALS:
            silent.append(name)
        elif c['sessions_not_checked']:
            notes.append(f"{name}: {c['sessions_not_checked']:,} of {c['sessions']:,} sessions were not compared with its own totals, so calls "
                         f'may be missing that this does not show (`tokenscope ingest {OWN_TOTALS[name]}` compares them)')
    if silent:
        hermes = any(not n.startswith('agent:') for n in silent)
        notes.append(f"{', '.join(silent)}: whether every call was recorded is not checked, no total of tokens to compare with"
                     + (" (Hermes' own count of answered main calls is compared)" if hermes else ''))
    return dict(profiles={name: c['state'] for name, c in states.items()}, notes=notes)


def load(home, rows=(), mult=None, hashed=False):
    """{(profile, session id): (most weighted units missing, from, to)} for every session with a known gap; infinite when its
    size is not known. The id is the one `rows` use, or its hash for a session without any (and with `hashed`, the history)."""
    out, factor = {}, max([1.0, *(mult or {}).values()])  # which model made a missing call is not known: the dearest
    for name, folder in sources.profile_dirs(Path(home), list(OWN_TOTALS)):
        try:
            with core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                gaps = [r for r in _stored(db) if _gap(r)] if db else []
        except (OSError, sqlite3.Error):
            continue
        ids = {} if hashed or not gaps else {digest(s): s for s in {r['session_id'] for r in rows if r['profile'] == name} if s}
        for r in gaps:
            size = r['input_tokens']
            if size is not None:  # the counters are compared one by one, so their differences need not fit together
                size = max(size, (r['cached_input_tokens'] or 0) + (r['cache_write_tokens'] or 0))
            most = bounds(dict(r, input_tokens=size), DEFAULT_WEIGHTS, factor)[1]
            out[name, ids.get(r['session'], r['session'])] = (most, -UNBOUNDED if r['first_at'] is None else r['first_at'],
                                                             UNBOUNDED if r['last_at'] is None else r['last_at'])
    return out


def within(gaps, profiles, a, b):
    """{(profile, session id): most units} of the gaps that may lie in a <= t < b: when a missing call ran is not known, so a
    session that touches the period counts in full."""
    return {key: most for key, (most, first, last) in (gaps or {}).items() if key[0] in profiles and first < b and last >= a}
