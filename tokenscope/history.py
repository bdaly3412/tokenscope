"""Daily aggregates that outlive the ledger's rows, and the question they answer: is the agent more efficient than before?
Rules and limits: docs/history.md. What a missing number means is measure.py's; every verdict is experiment.py's.

One SQLite file beside each ledger (`ledger-history.sqlite3`). `roll` copies the ledger's days into it, off every request
path. `tokenscope history` reads it and rolls the newest rows into a copy in memory, so the report itself writes nothing.

A day holds sums per session hash, model, kind, outcome and *which counters were reported*: a missing counter stays NULL in a
group of its own, so measure.bounds of a group is the sum of the bounds of its calls. No prompt, path, task or session id is
stored. How agents were set up is kept as main calls per value of each allowlisted setting. Standard library only; the heavy imports are inside the functions, because the Hermes plugin runs `roll`.
"""

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from . import core, sources
from .core import TOKEN_FIELDS, digest
from .measure import (add, answered, bounds, cache_read_known, cache_read_share, from_transcript, model_of, public, share_text, span_text, total,
                      usage_known)

VERSION, APP_ID = 2, 0x54534831  # "TSH1": a file without it is not ours and is never written
DAY = 86400
MAX_DAYS = 400            # thirteen months: a month can be compared with the same month last year
MAX_BYTES = 32 * 1024**2  # above it old digests go, then the oldest whole days; twice this is a hard stop
MIN_PERIOD, MAX_PERIOD = 7, 180  # days of one period of a comparison
MAX_VALUES = 20           # values kept of one setting in one day, the most used; the calls of the others read as unknown
MINOR = 5                 # percent of the calls of both periods below which a value is not listed as a change
MAX_GROUPS = 5000         # groups in one day; above it the day keeps no session detail
CLOSE_DAYS = 35           # a day this young keeps its event digests even above MAX_BYTES (Claude Code keeps transcripts 30 days)
IMPORTED_DAYS = 28        # a transcript day first read later than this may already have lost files
MAX_AGE = 3600            # an automatic roll is skipped when the last one is younger
HISTORY_LAG = 3600
MAX_CALLS = 300_000       # calls one comparison reads
DIGEST = 8                # bytes of a call's SHA-256: 16 MB for 5,000 calls on each of MAX_DAYS, and a new call is taken for one of
                          # its day's 5,000 with a chance of 3 in 10**16
UNDATED = -1              # calls without a usable start time: kept apart, in no day
LABEL = 'association, not proof; proxy, not billing'
SCHEMA_V1 = (
    'CREATE TABLE meta (name TEXT PRIMARY KEY, value) WITHOUT ROWID',
    '''CREATE TABLE day (day INTEGER PRIMARY KEY, calls INTEGER NOT NULL, live INTEGER NOT NULL, sig TEXT, seen BLOB, gone BLOB,
        compressions INTEGER NOT NULL, rebuilt INTEGER NOT NULL, kept INTEGER NOT NULL, silent INTEGER NOT NULL)''',
    '''CREATE TABLE usage (day INTEGER NOT NULL, session TEXT, model TEXT, kind TEXT NOT NULL, outcome TEXT NOT NULL,
        transcript INTEGER NOT NULL, known INTEGER NOT NULL, calls INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
        cached_input_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER)''',
    'CREATE INDEX usage_day ON usage(day)',
    '''CREATE TABLE session (id TEXT PRIMARY KEY, seen REAL NOT NULL, project TEXT, parent TEXT, started REAL, last REAL,
        calls INTEGER, messages INTEGER) WITHOUT ROWID''',
    'CREATE TABLE gap (first INTEGER, last INTEGER, why TEXT, calls INTEGER, PRIMARY KEY (first, last, why)) WITHOUT ROWID',
    'CREATE TABLE config (day INTEGER, key TEXT, value TEXT, PRIMARY KEY (day, key)) WITHOUT ROWID',
)
# Main calls per value of a setting that the calls themselves reported (core.SETUP_FIELDS). The day's other main calls: unknown.
SCHEMA_V2 = ('CREATE TABLE setup (day INTEGER, key TEXT, value TEXT, calls INTEGER NOT NULL, PRIMARY KEY (day, key, value)) WITHOUT ROWID',)
# usage.model: '' when neither the call nor a state.db named one. NULL: the call did not, and no state.db was asked (there was none,
# it could not be read, or the version did not ask).
UNKNOWN = '?'  # in `config`: from this day on the setting could not be read. No setting is stored as this: they are JSON or a version
STEPS = ((1, SCHEMA_V1), (2, SCHEMA_V2))  # as core.UPGRADE_STEPS: never edit a released step, add one
CONTRADICTORY = 1 << len(TOKEN_FIELDS)
GAPS = {'pruned': 'rows were deleted before they were added to the history', 'replaced': 'the ledger was replaced or lost rows',
        'dropped': 'calls were dropped before they were recorded', 'imported': 'read from transcripts over four weeks later',
        'late': 'rows came after the day was closed'}


class HistoryError(Exception):
    """The history, or the ledger it is made from, cannot be used as it is. The store is then left untouched."""


def path_of(ledger):
    ledger = Path(ledger)
    return ledger.with_name(ledger.stem + '-history.sqlite3')


def day_of(t):
    return int(t // DAY)


def day_text(day):
    return time.strftime('%Y-%m-%d', time.gmtime(day * DAY))


# ---- the store ---------------------------------------------------------------------------------------------------------

def _check(db):
    """Refuse a store that is newer, damaged or not one. Another process may be creating it, so all of it is one read."""
    db.execute('BEGIN')
    try:
        _check_one(db)
    finally:
        with suppress(sqlite3.Error):
            db.execute('ROLLBACK')


def _check_one(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    ours = db.execute('PRAGMA application_id').fetchone()[0] == APP_ID
    if ours and version > VERSION:
        raise HistoryError(f'it was written by a newer tokenscope (format {version}, this one reads {VERSION}): upgrade tokenscope')
    if not ours and (version or db.execute('SELECT 1 FROM sqlite_master').fetchone()):
        raise HistoryError('it is not a tokenscope history')
    if db.execute('PRAGMA quick_check(1)').fetchone()[0] != 'ok':
        raise HistoryError('it is damaged')


def _migrate(db):
    """Inside the caller's transaction: another process may have done it since the file was opened."""
    have = db.execute('PRAGMA user_version').fetchone()[0]
    if have > VERSION:
        _check_one(db)
    for version, statements in STEPS:
        if have < version:
            for statement in statements:
                db.execute(statement)
    if have < VERSION:
        db.execute(f'PRAGMA application_id = {APP_ID}')
        db.execute(f'PRAGMA user_version = {VERSION}')


@contextmanager
def _transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.execute('COMMIT')
    except BaseException:
        with suppress(sqlite3.Error):  # SQLite may have rolled back already (a full disk)
            db.execute('ROLLBACK')
        raise


def _why(error):
    if isinstance(error, HistoryError):
        return str(error)
    code = getattr(error, 'sqlite_errorcode', 0) & 255
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return 'it is damaged'
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return 'another process is writing it: try again'
    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):
        return 'it cannot be opened, or a write to it was interrupted (`tokenscope history update` repairs that)'
    return type(error).__name__


@contextmanager
def _writer(path, timeout=1.0):
    """The store at `path`, created if missing, locked and at this version; everything in the block is one transaction."""
    path = Path(path).resolve()
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(path, timeout=timeout, isolation_level=None)) as db:
        _check(db)  # before anything that could touch a newer file
        db.execute('PRAGMA auto_vacuum = FULL')  # only takes effect on a new file: deleted days then shrink it
        db.execute('PRAGMA synchronous = FULL')
        size = db.execute('PRAGMA page_size').fetchone()[0]
        db.execute(f'PRAGMA max_page_count = {2 * MAX_BYTES // size}')
        with _transaction(db):
            _migrate(db)
            yield db


def _meta(db):
    return dict(db.execute('SELECT name, value FROM meta'))


def _set(db, **values):
    db.executemany('INSERT OR REPLACE INTO meta VALUES (?, ?)', values.items())


def _gap(db, first, last, why, calls):
    db.execute('INSERT INTO gap VALUES (?, ?, ?, ?) ON CONFLICT (first, last, why) DO UPDATE SET calls = calls + excluded.calls',
               (first, max(first, last), why, calls))


# ---- rolling the ledger up ---------------------------------------------------------------------------------------------

_DATED = "typeof(started_at) IN ('integer', 'real') AND started_at >= 0 AND started_at < :limit"
_DAY = f'CASE WHEN {_DATED} THEN CAST(started_at / {DAY} AS INTEGER) ELSE {UNDATED} END'
# Changes whenever a row of the day is added, pruned or completed, so an unchanged day costs only its share of one scan. The
# sums are compared with the last ones, never shown. An emptied ledger numbers its rows from 1 again, so of calls without usage
# only the ids differ; what is stored is a hash.
_SIG = ', '.join(['count(*)', 'min(event_id)', 'max(event_id)', 'total(rowid)', 'count(session_id)', 'count(model)',
                  *(f'{f}({k})' for k in TOKEN_FIELDS for f in ('count', 'total'))])
_COLUMNS = ('event_id', 'session_id', 'model', 'kind', 'outcome', 'aux_task', 'started_at', *TOKEN_FIELDS)


def _known(row):
    """Which counters the call reported, as bits, and whether its cache parts exceed its prompt."""
    size = row['input_tokens']
    broken = size is not None and (row['cached_input_tokens'] or 0) + (row['cache_write_tokens'] or 0) > size
    return sum(1 << i for i, k in enumerate(TOKEN_FIELDS) if row[k] is not None) | (CONTRADICTORY if broken else 0)


def _groups(rows):
    """{(session hash, model, kind, outcome, from a transcript, counters reported): [calls, sum or None per counter]}"""
    out = {}
    for r in rows:
        outcome = r['outcome'] if r['outcome'] in ('success', 'failed', 'stream_handoff') else 'unknown'
        key = (digest(r['session_id']) if r['session_id'] else None, r['model'], r['kind'], outcome,
               int(from_transcript(r['event_id'])), _known(r))
        g = out.setdefault(key, [0] + [None if r[k] is None else 0 for k in TOKEN_FIELDS])
        g[0] += 1
        for i, k in enumerate(TOKEN_FIELDS, 1):
            if r[k] is not None:
                g[i] += r[k]
    if len(out) > MAX_GROUPS and any(key[0] for key in out):
        return _groups([dict(r, session_id=None) for r in rows])  # bounded; a comparison then says "session ids missing"
    return out


def _put(db, day, rows):
    db.executemany(f"INSERT INTO usage VALUES ({','.join('?' * (8 + len(TOKEN_FIELDS)))})",
                   [(day, *key, *sums) for key, sums in _groups(rows).items()])
    setups = Counter((k, str(v)) for r in rows if r['kind'] == 'main' and r['setup'] for k, v in json.loads(r['setup']).items()
                     if k in core.SETUP_FIELDS)
    if setups:
        setups.update({(k, v): n for k, v, n in db.execute('SELECT key, value, calls FROM setup WHERE day = ?', (day,))})
        db.execute('DELETE FROM setup WHERE day = ?', (day,))
        kept = Counter()
        for (k, v), n in sorted(setups.items(), key=lambda x: (-x[1], x[0])):
            kept[k] += 1
            if kept[k] <= MAX_VALUES:
                db.execute('INSERT INTO setup VALUES (?, ?, ?, ?)', (day, k, v, n))


def _split(blob):
    return {blob[i:i + DIGEST] for i in range(0, len(blob), DIGEST)}


def _join(digests):
    return b''.join(sorted(digests))


def _session_model(ledger, live=None):
    """A function that gives the model of a session's calls that name none, or '': measure.model_of, as in every other report. False
    in a home without a state.db, None when one cannot be read now. `live` as in _roll_sessions."""
    home, name, agent = _agent_of(ledger)
    if not agent and home.parent.name == 'profiles':
        home, name = home.parent.parent, sources.shown(home.name)
    try:
        if not [db.execute('PRAGMA table_info(sessions)').fetchall() for _, db in sources._each_state(home, strict=True)]:
            return False
    except (OSError, sqlite3.Error):
        if not live:
            return None
    name, meta = live or (name, sources.load_sessions(home, folders=False))
    return lambda sid: model_of(dict(profile=name, session_id=sid), meta) or ''


def _roll_day(db, src, day, old, sig, count, limit, models):
    """Bring one day up to date. Returns (how many counted rows are newly gone from the ledger, the ledger's rows of the day).

    While every counted row is still there the day is written again from the rows, so a counter completed later arrives.
    Once one is gone only rows never seen before are added: nothing counted is lowered, erased or counted twice.
    `count`: the ledger's rows of the day. A closed day has no digests, so any row there may be one it never counted.
    `models`: {session id: _session_model}."""
    if old is not None and old['closed']:
        if count:
            _gap(db, day, day, 'late', 0)
        db.execute('UPDATE day SET live = ?, sig = ? WHERE day = ?', (count, sig, day))
        return max(0, old['live'] - count), []
    where, args = ((f'NOT ({_DATED})', {}) if day == UNDATED else
                   (f'{_DATED} AND started_at >= :a AND started_at < :b', dict(a=day * DAY, b=(day + 1) * DAY)))
    setup = '(SELECT s.setup FROM setups s WHERE s.id = requests.setup_id)' if core._has_table(src, 'setups') else 'NULL'
    rows = [] if sig is None else [dict(r) for r in src.execute(
        f"SELECT {', '.join(_COLUMNS)}, {setup} AS setup FROM requests WHERE {where}", dict(args, limit=limit))]
    for r in rows:
        if r['model'] is None:
            r['model'] = models.get(r['session_id'])
    live = {hashlib.sha256(r['event_id'].encode('utf-8', 'surrogatepass')).digest()[:DIGEST]: r for r in rows}
    if old is None:
        _put(db, day, rows)
        db.execute('INSERT INTO day VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, 0)', (day, len(live), len(live), sig, _join(live), b''))
        return 0, rows
    seen, was_gone = map(_split, db.execute('SELECT seen, gone FROM day WHERE day = ?', (day,)).fetchone())
    was_gone = was_gone if old['live'] else seen  # _trim does not keep the same digests twice
    gone, new = seen - live.keys(), live.keys() - seen
    if not gone:
        db.execute('DELETE FROM usage WHERE day = ?', (day,))
        db.execute('DELETE FROM setup WHERE day = ?', (day,))
        _put(db, day, rows)
    elif new:
        _put(db, day, [live[k] for k in new])
    db.execute('UPDATE day SET calls = ?, live = ?, sig = ?, seen = ?, gone = ? WHERE day = ?',
               (len(seen | new), len(live), sig, _join(seen | new), _join(gone), day))
    late = sum(live[k]['aux_task'] == 'compression' for k in new) if gone else 0  # the calls around them may be among those gone
    if late:
        db.execute('UPDATE day SET compressions = compressions + ?1, silent = silent + ?1 WHERE day = ?2', (late, day))
    return len(gone - was_gone), rows


def _roll_compressions(db, src, limit):
    """What followed each compression, per day. It needs calls in order, so it is worked out while the rows exist; a day keeps
    the answer that saw more."""
    if not src.execute("SELECT 1 FROM requests WHERE aux_task = 'compression' LIMIT 1").fetchone():
        return
    from . import compress
    rows = [dict(r, profile='') for r in src.execute(f"""SELECT {', '.join(_COLUMNS)} FROM requests WHERE {_DATED} AND
        (session_id IS NULL OR session_id IN (SELECT session_id FROM requests WHERE aux_task = 'compression'))""", dict(limit=limit))]
    tally = defaultdict(lambda: [0, 0, 0, 0])
    for e in compress.events(rows):
        t = tally[day_of(e['ts'])]
        for i, yes in enumerate((True, e['rebuild'] is True, e['rebuild'] is False, e['unreported'])):
            t[i] += yes
    db.executemany('''UPDATE day SET compressions = ?1, rebuilt = ?2, kept = ?3, silent = ?4
        WHERE day = ?5 AND ?1 >= compressions AND ?2 + ?3 + ?4 >= rebuilt + kept + silent''', [(*t, d) for d, t in tally.items()])


def _agent_of(ledger):
    """(Hermes-shaped home, profile name in it, whether it is an SDK or ingested agent) of a ledger, from where it lies."""
    folder = Path(ledger).resolve().parent.parent
    if folder.parent.name == 'agents' and folder.parent.parent.name == 'tokenscope':
        return folder.parent.parent.parent, f'agent:{folder.name}', True
    return folder, 'default', False


def _roll_sessions(db, ledger, rows, live):
    """Parent, start and project of the sessions in `rows`, while their own records can still be read. `live`: (profile name,
    sources.load_sessions) when the caller has read them already."""
    last, said = {}, {}
    for r in rows:
        if r['session_id'] and isinstance(r['started_at'], (int, float)):
            last[r['session_id']] = max(r['started_at'], last.get(r['session_id'], 0))
            if r['setup'] and (named := json.loads(r['setup']).get('project')):  # an SDK event may name it; no file does
                said[r['session_id']] = named
    if not last:
        return
    from . import projects
    home, name, agent = _agent_of(ledger)
    stored = dict(db.execute('SELECT id, project FROM session'))  # without a colon: a hash of its name, from before projects.py
    if live:
        name, meta = live
    else:  # an agent's own files are many, and say nothing new about a session already described
        meta = {} if agent and all(d in stored and ':' in (stored[d] or ':') for d in map(digest, last)) else sources.load_sessions(home, [name])
    folders = projects.of(meta)
    for sid, seen in last.items():
        m = meta.get((name, sid)) or meta.get(sid) or {}
        p = folders.named(said[sid]) if sid in said and not (m.get('cwd') or m.get('root')) else folders.project(m or None)
        # a removed worktree is known by its path alone: what was found while it was there stays. And nothing is stored under a
        # key that is not: such an identifier would match none
        keep = p.gone and folders.current(stored.get(digest(sid))) or not (live or folders.stable)
        new = (None if keep else folders.stamp(p), digest(m['parent']) if m.get('parent') else None,
               m.get('started'), m.get('last'), m.get('calls'), m.get('messages'))
        fill = ', '.join(f'{k} = coalesce(excluded.{k}, {k})' for k in ('project', 'parent', 'started', 'last', 'calls', 'messages'))
        db.execute(f'''INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET seen = max(seen, excluded.seen), {fill}''', (digest(sid), seen, *new))


def _roll_config(db, ledger, today):
    """The version of Hermes and its allowlisted settings, stored when one differs from what was last stored. One that cannot be
    read is unknown from then on, not changed. Other agents say their settings with each call (_put)."""
    home, _, agent = _agent_of(ledger)
    if agent:
        return
    from .hermesconfig import ALLOWLIST, Reader
    status, values, invalid = Reader(home).profile('default')
    now = {k: UNKNOWN if status != 'ok' or k in invalid else json.dumps(values[k]) if k in values else None  # None: not set, Hermes'
           for k in ALLOWLIST}                                                                             # default applies
    now['agent_version'] = Reader(home.parent.parent if home.parent.name == 'profiles' else home).version() or UNKNOWN
    looked = day_of(_meta(db).get('rolled_at', today * DAY))
    for key, value in now.items():
        before = db.execute('SELECT value FROM config WHERE key = ? ORDER BY day DESC LIMIT 1', (key,)).fetchone()
        if before[0] != value if before else value != UNKNOWN:
            if before and UNKNOWN not in (value, before[0]) and looked + 1 < today:  # it may have changed on any day since
                db.execute('INSERT OR REPLACE INTO config VALUES (?, ?, ?)', (looked + 1, key, UNKNOWN))
            db.execute('INSERT OR REPLACE INTO config VALUES (?, ?, ?)', (today, key, value))


def _live_keep(src):
    """Seconds that calls recorded as they are made are kept, by the settings and by the rows still there."""
    try:
        keep = core.retention_window(src)
    except ValueError:
        keep = 0
    if core._has_table(src, 'request_receipts'):
        least = src.execute('''SELECT min(a.retain_until - max(r.started_at, coalesce(r.ended_at, 0))) FROM requests r
            JOIN request_receipts a ON a.event_id = r.event_id WHERE typeof(r.started_at) IN ('integer', 'real')''').fetchone()[0]
        keep = min(keep, max(least, 0)) if least is not None else keep
    return keep


def keeps(home, profiles):
    """{profile: (seconds its calls are kept, None for a study; the time before which some are already gone)} of those with a ledger."""
    from . import sdk
    out = {}
    for name, folder in sources.profile_dirs(Path(home), list(profiles)):
        with suppress(OSError, sqlite3.Error), core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as src:
            if src is not None:
                files = sdk.file_meta(src)
                keep, last = files.get('keep') or _live_keep(src), (core.deleted_until(src) or (0,))[0]
                # what went by its age is what `keep` says; only a later call shows that the ledger had a hole there
                gone = max(files.get('gone', 0), last if last > time.time() - keep else 0)
                out[name] = None if core.study_mode(src) else keep, gone
    return out


def kept_from(src, now):
    """The time before which calls may have expired by now. How long a row is kept was decided when it was written, perhaps by a
    process with other settings, so the shortest time that the rows still there show counts too, and up to when some were deleted.
    Calls read from an agent's files are kept for longer, and the ledger notes what else may have been deleted from it (sdk.file_meta)."""
    keep = _live_keep(src)
    from . import sdk
    files, live = sdk.file_meta(src), 0
    gone = max(files.get('gone', 0), (core.deleted_until(src) or (0,))[0])
    if 'keep' not in files:
        return max(now - keep, gone)
    for value, in src.execute('SELECT value FROM ledger_meta WHERE name = ?', (sdk.LIVE_AT,)):
        live = float(value)  # no call of another source came later than this
    return max(now - files['keep'], gone, min(now - keep, live))


def _roll(db, ledger, now, live=None):
    """Add what the ledger holds to `db`, inside the caller's transaction. False when there is no ledger.

    The ledger is read after the store is locked, so of two writers the later one never works from older rows. The ledger
    counts every row it prunes. Pruned rows that were never seen here, and known ones that went without being pruned, are a
    gap over every day they may have belonged to, and a gap is never taken back."""
    today = day_of(now)
    limit = (today + 2) * DAY  # later than tomorrow: a wrong clock, not a day
    with core.reader(ledger) as src:
        if src is None or not core._has_table(src, 'requests'):
            return False
        if core._ledger_version(src) > core.LEDGER_SCHEMA_VERSION:
            raise HistoryError('the ledger was written by a newer tokenscope')
        meta = _meta(db)
        floor = max(meta.get('floor', 0), today - MAX_DAYS)
        sigs, counts, below, silent = {}, {}, 0, False  # below: rows of days that are no longer kept. silent: a call names no model
        try:
            described = 'count(setup_id)' if core._has_table(src, 'setups') else '0'
            for day, *sig, setups in src.execute(f'SELECT {_DAY} AS d, {_SIG}, {described} FROM requests GROUP BY d', dict(limit=limit)):
                silent |= sig[0] > sig[5]  # count(*) and count(model) of _SIG
                sig += [setups] if setups else []  # a day without any looks as it did to earlier versions
                if UNDATED < day < floor:
                    below += sig[0]
                else:
                    sigs[day], counts[day] = digest(json.dumps(sig)), sig[0]
        except sqlite3.DatabaseError as error:
            if core._busy_error(error):
                raise
            raise HistoryError('the ledger is damaged') from error
        unnamed, models = defaultdict(dict), {}
        model = _session_model(ledger, live) if silent else False
        for day, sid in src.execute(f'''SELECT DISTINCT {_DAY}, session_id FROM requests
                WHERE model IS NULL AND session_id IS NOT NULL''', dict(limit=limit)) if model else ():
            unnamed[day][sid] = models[sid] = models[sid] if sid in models else model(sid)
        for day in unnamed.keys() & sigs.keys():  # so a day is written again when a state.db names another model
            sigs[day] += digest(json.dumps(sorted(unnamed[day].items())))
        db.row_factory = sqlite3.Row
        stored = {r['day']: r for r in db.execute('SELECT day, live, sig, seen IS NULL AS closed FROM day')}  # digests are read when needed
        db.row_factory = None
        was_below = meta.get('below', 0) + sum(r['live'] for d, r in stored.items() if UNDATED < d < floor)
        gone, touched = max(0, was_below - below), []
        for day in sorted({*sigs, *(d for d, r in stored.items() if r['live'] and not UNDATED < d < floor)}):
            old, sig = stored.get(day), sigs.get(day)
            if old is not None and (old['sig'] == sig or model is None and sig and (old['sig'] or '').startswith(sig)):
                continue  # the latter: only what the state.db says is not known now
            n, rows = _roll_day(db, src, day, old, sig, counts.get(day, 0), limit, models)
            gone += n
            touched += rows
            if old is None and UNDATED < day < today - IMPORTED_DAYS and any(from_transcript(r['event_id']) for r in rows):
                _gap(db, day, day, 'imported', 0)
        if touched:
            _roll_compressions(db, src, limit)
            _roll_sessions(db, ledger, touched, live)
        health = dict(src.execute('SELECT name, count FROM observer_health')) if core._has_table(src, 'observer_health') else {}
        first = src.execute(f'SELECT min(started_at) FROM requests WHERE {_DATED}', dict(limit=limit)).fetchone()[0]
        pruned, dropped, then = health.get('pruned', 0), health.get('dropped', 0), meta.get('rolled_at')
        began = 0 if then is None else min(day_of(then), today)
        unseen = pruned - meta.get('pruned', 0) - gone
        if unseen > 0:
            # an import may bring rows of any day; rows recorded as calls are made belong to the time since the last roll
            imported = _agent_of(ledger)[1].removeprefix('agent:') in sources.AGENT_READERS
            _gap(db, 0 if then is None or imported else max(began - 1, 0), day_of(kept_from(src, now)), 'pruned', unseen)
        elif unseen < 0:
            _gap(db, began, today, 'replaced', -unseen)
        fresh = dropped - meta.get('dropped', 0)
        if fresh and dropped:  # a counter that fell was started again
            # the observer saves its counters a little after the fact
            _gap(db, 0 if then is None else min(began, day_of(then - HISTORY_LAG)), today, 'dropped', fresh if fresh > 0 else dropped)
    _roll_config(db, ledger, today)
    if first is not None:
        _set(db, start=min(first, meta.get('start', first)))
    _set(db, rolled_at=now, pruned=pruned, dropped=dropped, below=below)
    return True


def _trim(db, now, max_bytes=None):
    """Keep the store within its limits and say from where on it is kept. Above its size, the digests of days over CLOSE_DAYS
    old go first, oldest first: such a day keeps its sums, but is closed, so a row that comes later marks it. Then whole days."""
    today, max_bytes = day_of(now), MAX_BYTES if max_bytes is None else max_bytes
    db.execute("UPDATE day SET gone = x'' WHERE live = 0 AND length(gone) > 0")  # all of `seen` is gone: once is enough
    size = db.execute('PRAGMA page_size').fetchone()[0]
    pages = lambda name: db.execute(f'PRAGMA {name}').fetchone()[0]  # noqa: E731
    over = lambda: (pages('page_count') - pages('freelist_count')) * size > max_bytes  # noqa: E731
    floor = max(_meta(db).get('floor', 0), today - MAX_DAYS)
    while True:
        for table in ('usage', 'setup', 'day'):
            db.execute(f'DELETE FROM {table} WHERE day BETWEEN 0 AND ?', (floor - 1,))
        db.execute('DELETE FROM gap WHERE last < ?', (floor,))
        db.execute('DELETE FROM session WHERE seen < ?', (floor * DAY,))
        db.execute('DELETE FROM config WHERE day < (SELECT max(c.day) FROM config c WHERE c.key = config.key AND c.day <= ?)', (floor,))
        for old in db.execute('SELECT day FROM day WHERE live = 0 AND seen IS NOT NULL AND day BETWEEN 0 AND ? ORDER BY day',
                              (today - CLOSE_DAYS - 1,)).fetchall() if over() else ():
            db.execute('UPDATE day SET seen = NULL, gone = NULL WHERE day = ?', old)
            if not over():
                break
        days = db.execute('SELECT day, live FROM day WHERE day >= 0 ORDER BY day LIMIT 2').fetchall()
        if len(days) < 2 or not over():
            break
        floor = days[1][0]
        _set(db, below=_meta(db).get('below', 0) + days[0][1])  # its rows still in the ledger will be pruned one day
    _set(db, floor=floor)


def roll(ledger, *, max_age=0, now=None, timeout=1.0):
    """Bring the history beside `ledger` up to date. False when there is nothing to do: no ledger, or a roll younger than
    `max_age` seconds, or automatic updates (`max_age` above 0) switched off with TOKENSCOPE_HISTORY=0. Raises HistoryError, sqlite3.Error or OSError; the store is then as it was. Not for a request path."""
    ledger = Path(ledger).resolve()
    if not ledger.is_file():
        return False
    from .projects import make_key
    make_key(_agent_of(ledger)[0])
    if max_age and os.environ.get('TOKENSCOPE_HISTORY') == '0':  # the user keeps none; asking for an update by hand still works
        return False
    now = time.time() if now is None else now
    with _writer(path_of(ledger), timeout) as db:
        if 0 <= now - _meta(db).get('rolled_at', -math.inf) < max_age:
            return False
        done = _roll(db, ledger, now)
        _trim(db, now)
        return done


def update(home, only=None, *, max_age=0, now=None, timeout=1.0):
    """roll() for every ledger under `home`: [(profile, 'updated' | 'fresh' | why it was not)]. Never raises for one store."""
    out = []
    for name, d in sources.profile_dirs(Path(home), only):
        ledger = d / 'tokenscope' / 'ledger.sqlite3'
        if not ledger.is_file():
            continue
        try:
            out.append((name, 'updated' if roll(ledger, max_age=max_age, now=now, timeout=timeout) else 'fresh'))
        except (HistoryError, OSError, sqlite3.Error) as error:
            why = _why(error)
            if 'tokenscope history update' in why:  # that is what just failed
                why = 'it cannot be opened or written: check the permissions of its folder'
            out.append((name, f'not updated: {why}'))
    return out


def failed(results):
    return [(name, what) for name, what in results if what.startswith('not updated')]


@contextmanager
def kept(home):
    """While the block runs, a background thread rolls up the ledgers under `home` every hour (the OTLP receiver)."""
    stop = threading.Event()

    def work():
        while not stop.is_set():
            with suppress(Exception):  # the history must never stop the receiver
                update(home, max_age=MAX_AGE)
            stop.wait(MAX_AGE)
    threading.Thread(target=work, name='tokenscope-history', daemon=True).start()
    try:
        yield
    finally:
        stop.set()


# ---- reading it back ---------------------------------------------------------------------------------------------------

class Record:
    """One profile's history, with the ledger's newest rows added in memory. `lost`: why part of it could not be read."""

    def __init__(self, name, folder, now, live):
        self.name, self.lost, self.bytes = name, None, None
        ledger = Path(folder) / 'tokenscope' / 'ledger.sqlite3'
        store = path_of(ledger)
        self.stored, self.exists = store.is_file(), store.is_file() or ledger.is_file()
        with closing(sqlite3.connect(':memory:', isolation_level=None)) as db:
            try:
                if self.stored:
                    self.bytes = store.stat().st_size
                    with closing(sqlite3.connect(store.resolve().as_uri() + '?mode=ro', uri=True, timeout=5, isolation_level=None)) as src:
                        _check(src)
                        src.backup(db)
            except (HistoryError, OSError, sqlite3.Error) as error:
                self.lost = f'the history of {name} cannot be used: {_why(error)}'
                with closing(sqlite3.connect(':memory:')) as empty:  # the copy may have stopped half way
                    empty.backup(db)
            with _transaction(db):
                _migrate(db)
            try:
                with _transaction(db):
                    if ledger.is_file():
                        _roll(db, ledger, now, (name, live))
                    _trim(db, now)
            except (HistoryError, OSError, sqlite3.Error) as error:
                self.lost = self.lost or f'the newest calls of {name} cannot be read: {_why(error)}'
            db.row_factory = sqlite3.Row
            read = lambda sql: [dict(r) for r in db.execute(sql)]  # noqa: E731
            self.usage = [dict(r, profile=name) for r in read('SELECT * FROM usage')]
            self.days = {r['day']: r for r in read('SELECT day, calls, live, compressions, rebuilt, kept, silent FROM day')}
            self.sessions = {r['id']: r for r in read('SELECT * FROM session')}
            self.gaps, self.config = read('SELECT * FROM gap ORDER BY first, last'), read('SELECT * FROM config ORDER BY day')
            self.setup = read('SELECT * FROM setup ORDER BY day')
            db.row_factory = None
            meta = _meta(db)
        self._doubt_models(ledger, live)
        self.start = max(meta['start'], meta.get('floor', 0) * DAY) if 'start' in meta else None
        self.rolled_at = meta.get('rolled_at')

    def _doubt_models(self, ledger, live):
        """Give a group `maybe`, the model its calls may have used, when none is stored and a state.db names it now, or None for any
        model when no state.db was asked and the session is no longer listed (one of Hermes: other agents' sessions are never in it).
        Stored '' becomes None, as in a ledger row."""
        unnamed = [g for g in self.usage if not g['model'] and g['session']]
        model = _session_model(ledger, (self.name, live)) if unnamed else False
        now = {digest(sid): model(sid) for sid in {k[1] if isinstance(k, tuple) else k for k in live}} if model else {}
        for g in unnamed:
            if now.get(g['session']) or (model and g['model'] is None and g['session'] not in now and not self.name.startswith('agent:')):
                g['maybe'] = now.get(g['session'])
            g['model'] = None

    def partial(self, day):
        """Why this day is not wholly recorded; [] when it is. 'not recorded' alone: outside the record."""
        if self.start is None or day < day_of(self.start) or self.rolled_at is None or day > day_of(self.rolled_at):
            return ['not recorded']
        out = ['the record starts during this day'] if self.start > day * DAY else []
        if self.rolled_at < (day + 1) * DAY:
            out.append('it had not ended when it was last recorded')
        return out + sorted({GAPS[g['why']] for g in self.gaps if g['first'] <= day <= g['last']})


def unrecorded(home, profiles, first, last, meta=None, now=None):
    """Why the daily sums cannot stand for every day first <= day < last of these profiles; None when they can."""
    now = time.time() if now is None else now
    records = [Record(name, d, now, meta or {}) for name, d in sources.profile_dirs(Path(home), list(profiles))]
    if lost := next((r.lost for r in records if r.lost), None):
        return lost
    bad, _ = _coverage(records, first, last)
    return next((f'{name}: {why} ({_span(days)})' for name, whys in bad.items() for why, days in whys.items()), None if records else 'nothing is recorded')


def _calls(group, prefix, at):
    """The calls of one group as ledger rows whose counters add up to the group's: what experiment.py works on. The parts of
    the prompt are shared out one by one, so every row fits together exactly when the calls did."""
    n, broken = group['calls'], group['known'] & CONTRADICTORY
    size, read, write = (group[k] for k in ('input_tokens', 'cached_input_tokens', 'cache_write_tokens'))
    rest = None if size is None else size - (read or 0) - (write or 0)
    share = lambda v, i: None if v is None else v // n + (i < v % n)  # noqa: E731
    for i in range(n):
        r, w = share(read, i), share(write, i)
        prompt = None if rest is None else share(rest, i) + (r or 0) + (w or 0)
        if broken:  # it says only that nothing can be said: measure.bounds gives [0, inf)
            prompt, r, w = 0, 1, None
        yield dict(event_id=f"{'cc-' if group['transcript'] else 'day-'}{prefix}-{i}", profile=group['profile'], session_id=group['session'],
                   model=group['model'], kind=group['kind'], outcome=group['outcome'], aux_task=None, started_at=at, ended_at=at,
                   input_tokens=prompt, output_tokens=share(group['output_tokens'], i), cached_input_tokens=r, cache_write_tokens=w,
                   reasoning_tokens=share(group['reasoning_tokens'], i))


def past_days(home, only, rows, starts, first, now, meta=None, mult=None, *, gaps=False):
    """What a report that sums by UTC day needs of the days whose calls have expired, back to day `first`:
    dict(rows, starts, days={profile: [first day, last day]}, ends={profile: why it goes back no further}, gaps).

    `rows` and `starts` (sources.profile_starts) are the ledger's. A day on which some calls may have expired is replaced as a whole,
    and only by a day that is wholly recorded; the walk back stops at the first that is not, so a profile's start still means that
    every later day is known. The rows are _calls: right in a day's sums, not one by one.

    With `gaps` the walk goes on to where the record begins, and result `gaps` is {profile: {day: (why, the least units its answered calls
    used)}}: every day from `first` to yesterday, its calls expired or not, that the history marks as not wholly recorded. The
    caller has to leave out the rows of such a day."""
    out, begin, days, ends, holes, found = rows, dict(starts), {}, {}, {}, []
    today = day_of(now)
    for name, folder in sources.profile_dirs(Path(home), only):
        last = min(day_of(starts[name]) if name in starts else today, today - 1)
        store = path_of(Path(folder) / 'tokenscope' / 'ledger.sqlite3')
        if not store.is_file():
            continue
        if more := last >= first:
            with suppress(OSError, sqlite3.Error), closing(sqlite3.connect(store.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
                more = _meta(db).get('start', 0) < last * DAY  # else it began with the ledger: nothing to gain from reading it
        found.append((name, folder, last, more))
    for name, folder, last, more in found:
        if not (more or gaps and any(m for *_, m in found)):
            continue
        rec = Record(name, folder, now, meta or {})
        if rec.lost:
            ends[name] = rec.lost
            continue
        by = defaultdict(list)
        for g in rec.usage:
            by[g['day']].append(g)
        day, left, why = last, MAX_CALLS, None
        bad = holes[name] = {d: rec.partial(d) for d in range(max(first, last + 1), today) if rec.start is not None and rec.start <= d * DAY} if gaps else {}
        while day >= first:
            left -= sum(g['calls'] for g in by[day])
            why = (rec.partial(day) or ['the model of some calls was not stored'] * any('maybe' in g and len({*_price(g, mult or {})}) > 1 for g in by[day])
                   or [f'more than {MAX_CALLS:,} calls'] * (left < 0))
            if why and not (gaps and left >= 0 and rec.start is not None and rec.start <= day * DAY):
                break
            bad[day], why = why, None
            day -= 1
        holes[name] = {d: (w[0], _use([g for g in by[d] if answered(g)], mult or {})['weighted_bounds'][0]) for d, w in bad.items() if w}
        if why and rec.start is not None and rec.start < day * DAY:  # not just the start of the record, which every report shows
            ends[name] = f'{day_text(day)}: {why[0]}'
        if day == last:
            continue
        out = [r for r in out if r['profile'] != name or r['started_at'] is None or not day < day_of(r['started_at']) <= last]
        for d in range(day + 1, last + 1):
            for k, g in enumerate(by[d]):
                out += _calls(g, f'{name}-{d}-{k}', (d + 0.5) * DAY)
        begin[name], days[name] = (day + 1) * DAY - 1, [day_text(day + 1), day_text(last)]
    return dict(rows=out, starts=begin, days=days, ends=ends, gaps=holes)


def _hashed(live, records):
    """Session metadata as sources.load_sessions gives it, under hashed ids: what Hermes and the agents' files say now, and
    for a session they no longer list what was stored when it ran."""
    name = lambda key: (key[0], digest(key[1])) if isinstance(key, tuple) else digest(key)  # noqa: E731
    out = {name(k): dict(m, parent=digest(m['parent']) if m.get('parent') else None) for k, m in live.items()}
    known = set(out)
    for rec in records:
        for sid, s in rec.sessions.items():
            if sid in known:
                continue
            new = dict({k: s[k] for k in ('parent', 'started', 'last', 'calls', 'messages')}, profile=rec.name, model=None, cwd=None, root=None)
            old = out.setdefault(sid, new)
            if old is not new:  # one id, two profiles: as sources.load_sessions merges them
                if old['profile'] is not None:
                    out[old['profile'], sid] = old
                out[rec.name, sid] = new
                out[sid] = {k: v if v == new.get(k) else None for k, v in old.items()}
    return out


def _start(rec):
    """outcomes.py takes a profile's first row for the start of its record, so there has to be one. It is in neither period."""
    seen = [g['transcript'] for g in rec.usage if g['day'] == day_of(rec.start)]
    group = dict(dict.fromkeys(('session', 'model', *TOKEN_FIELDS)), profile=rec.name, calls=1, known=0, kind='auxiliary', outcome='unknown',
                 transcript=bool(seen) and all(seen))
    return next(_calls(group, f'start-{rec.name}', rec.start))


def _price(group, mult):
    """(least, most) the multiplier of a group's calls can be. They differ only when its model was not stored and it matters."""
    from .diagnose import _multiplier
    can = {_multiplier(group['model'], mult)}
    if 'maybe' in group:
        can |= {_multiplier(group['maybe'], mult)} if group['maybe'] else {*mult.values()}
    return min(can), max(can)


def _rows(records, meta, tasks, first, last, wanted, mult):
    """(rows, meta, doubtful) for the days first <= day < last: every call in them, and the other calls of the sessions and delegation
    trees seen there, or a session would seem to have lost them. A session left out leaves `meta` too, for the same reason.
    doubtful: the groups that count for the `wanted` profiles and whose price is not known."""
    from .outcomes import Kin
    kin = Kin(meta)
    inside = {g['session'] for rec in records for g in rec.usage if first <= g['day'] < last} | {t['session_id'] for t in tasks or ()}
    trees = {kin.top(s) for s in inside if s}
    took, left, groups = set(), set(), []
    for rec in records:
        for g in rec.usage:
            sid = g['session']
            if g['day'] != UNDATED and (first <= g['day'] < last or (kin.top(sid) in trees if sid else g['kind'] == 'main')):
                groups.append((rec, g))
                took.add(sid)
            elif sid:
                left.add(sid)
    if sum(g['calls'] for _, g in groups) > MAX_CALLS:
        return None, meta, []
    ours = {kin.top(g['session']) for rec, g in groups if rec.name in wanted and g['session']}
    doubtful = [g for rec, g in groups if 'maybe' in g and (rec.name in wanted or kin.top(g['session']) in ours) and len({*_price(g, mult)}) > 1]
    rows = []
    for k, (rec, g) in enumerate(groups):
        seen = (rec.sessions.get(g['session']) or {}).get('seen')
        rows += _calls(g, k, seen if seen is not None and day_of(seen) == g['day'] else (g['day'] + 0.5) * DAY)
    rows += [_start(rec) for rec in records if rec.start is not None and rec.start < first * DAY]
    rows.sort(key=lambda r: r['started_at'])
    left -= took
    return rows, {k: m for k, m in meta.items() if (k[1] if isinstance(k, tuple) else k) not in left}, doubtful


def _tasks(tasks):
    """The outcome store's tasks under hashed session ids. One tied by time only is not joined: a day holds no times, and such a
    link supports no claim anyway."""
    return [dict(t, session_id=digest(t['session_id'])) if t['session_id'] else
            dict(t, start=None, end=None, recorded_at=t['end'] if t.get('recorded_at') is None else t['recorded_at']) for t in tasks]


def _use(groups, mult):
    """Totals of some usage groups. Each group is one pseudo-row, so the rules for a missing counter are measure.py's."""
    from .diagnose import DEFAULT_WEIGHTS
    calls = lambda test: sum(g['calls'] for g in groups if test(g))  # noqa: E731
    ends = [(g, (bounds(g, DEFAULT_WEIGHTS, least)[0], bounds(g, DEFAULT_WEIGHTS, most)[1])) for g in groups for least, most in [_price(g, mult)]]
    known = total(lo if usage_known(g) else None for g, (lo, _) in ends)
    return dict(calls=calls(lambda g: True), answered_calls=calls(answered), failed_calls=calls(lambda g: g['outcome'] == 'failed'),
                auxiliary_calls=calls(lambda g: g['kind'] == 'auxiliary'), weighted=None if known is None else round(known),
                weighted_bounds=public(add(b for _, b in ends)), unknown_usage_calls=calls(lambda g: not usage_known(g)),
                tokens={k: dict(reported=total(g[k] for g in groups), calls_reporting=calls(lambda g, k=k: g[k] is not None),
                                calls_not_reporting=calls(lambda g, k=k: g[k] is None)) for k in TOKEN_FIELDS},
                cache_read_share=cache_read_share(groups), cache_read_share_calls=calls(cache_read_known))


def _projects(rows, projects, a, b):
    """{project hash, or '' when not recorded: percent of the main calls in a <= t < b}: experiment.project_mix over hashes."""
    n = Counter(projects.get((r['profile'], r['session_id'])) or '' for r in rows if r['kind'] == 'main' and a <= r['started_at'] < b)
    return {k: 100 * v / sum(n.values()) for k, v in n.items()}


def _main_calls(rec, first, last):
    """{day: main calls} of the days that have any."""
    out = Counter()
    for g in rec.usage:
        if g['kind'] == 'main' and first <= g['day'] < last:
            out[g['day']] += g['calls']
    return out


def _settings(rec, calls):
    """{setting: {day: {value: main calls}}}. Calls whose setting is not known are missing from their day. Hermes settings are read
    once an hour, so a whole day counts under the last value seen on it. The default model is left out: calls name their own."""
    out = defaultdict(dict)
    for r in rec.setup:
        if r['day'] in calls:
            out[r['key']].setdefault(r['day'], {})[r['value']] = r['calls']
    for key in {c['key'] for c in rec.config} - {'model.default'}:
        log = [c for c in rec.config if c['key'] == key]
        for day, n in calls.items():
            value = next((c['value'] for c in reversed(log) if c['day'] <= day), UNKNOWN)
            if value != UNKNOWN:
                out[key][day] = {'not set' if value is None else value: n}
    return out


def _mix(by_day, calls, a, b):
    """({value: percent of the main calls in a <= day < b}, percent of them whose value is not known)."""
    n, seen = sum(c for d, c in calls.items() if a <= d < b), Counter()
    for day, values in by_day.items():
        if a <= day < b:
            seen.update(values)
    return ({v: 100 * c / n for v, c in seen.items()}, 100 * (n - sum(seen.values())) / n) if n else ({}, 100.0)


def _moved(before, after):
    """Whether the mix of values shifted by more than experiment.MIX_FLAG points; None when the calls of unknown value decide it."""
    from .experiment import MIX_FLAG
    (b, no_b), (a, no_a) = before, after
    pairs = [(b.get(v, 0), a.get(v, 0)) for v in {*b, *a, None}]  # None: a value that no call reported
    if max(max(y - x - no_b, x - y - no_a) for x, y in pairs) > MIX_FLAG:
        return True
    return None if max(max(y + no_a - x, x + no_b - y) for x, y in pairs) > MIX_FLAG else False


def _when(old, new, middle):
    """Where a change falls, from the last day with calls before it and the first with calls after it (None: there is none)."""
    return 'later' if old is not None and old >= middle else 'earlier' if new is not None and new < middle else 'between'


def _switches(by_day, worth):
    """[(last day of the old value, first day of the new one, old, new)] among the values in `worth`, over the days on which the setting
    is known. None for old or new: the value was first or last seen while others went on."""
    days, seen = sorted(by_day), {}
    for day in days:
        for v in by_day[day].keys() & worth:
            seen[v] = (seen.get(v, (day,))[0], day)
    after = dict(zip(days, days[1:]))
    ended, out = {v for v, (_, last) in seen.items() if last < days[-1]}, []
    for v, (began, _) in sorted(seen.items(), key=lambda x: (x[1], x[0])):
        if began > days[0]:
            old = next((o for o in sorted(ended - {v}) if began in (seen[o][1], after[seen[o][1]])), None)
            ended.discard(old)
            out.append((seen[old][1] if old else max(d for d in days if d < began), began, old, v))
    return out + [(seen[v][1], after[seen[v][1]], v, None) for v in sorted(ended)]


def _changes(records, first, middle, last):
    """What is known to have changed on the way: settings, versions, models, profiles, and in which period. A day is when a change was
    first seen, or when a value or model was last seen."""
    out = []
    for rec in records:
        calls, now = _main_calls(rec, first, last), {}
        what = lambda key: 'version' if key == 'agent_version' else 'setting'  # noqa: E731
        for c in rec.config:
            if c['value'] == UNKNOWN:
                continue
            if c['key'] in now and now[c['key']] != c['value'] and first <= c['day'] < last:
                old, new = max((d for d in calls if d < c['day']), default=None), min((d for d in calls if d >= c['day']), default=None)
                out.append(dict(day=day_text(c['day']), profile=rec.name, what=what(c['key']), name=c['key'],
                                before=now[c['key']], after=c['value'], period=_when(old, new, middle)))
            now[c['key']] = c['value']
        if not rec.config:
            for key, by_day in _settings(rec, calls).items():
                worth = {v for a, b in ((first, middle), (middle, last)) for v, n in _mix(by_day, calls, a, b)[0].items() if n >= MINOR}
                for old, new, was, value in _switches(by_day, worth):
                    name = key
                    if was is None or value is None:  # as a model that came or went
                        name, was, value = f'{key} {was or value}', was and 'in use', value and 'in use'
                    out.append(dict(day=day_text(old if value is None else new), profile=rec.name, what=what(key), name=name,
                                    before=was, after=value, period=_when(old, new, middle)))
        used = [defaultdict(set), defaultdict(set)]
        for g in rec.usage:
            if first <= g['day'] < last:
                used[g['day'] >= middle][g['model'] or 'not recorded'].add(g['day'])
        if used[0] and used[1]:
            out += [dict(day=day_text(min(used[1][m])), profile=rec.name, what='model', name=m, before=None, after='in use',
                         period='between' if min(used[1][m]) == min(map(min, used[1].values())) else 'later')
                    for m in used[1].keys() - used[0].keys()]
            out += [dict(day=day_text(max(used[0][m])), profile=rec.name, what='model', name=m, before='in use', after=None,
                         period='between' if max(used[0][m]) == max(map(max, used[0].values())) else 'earlier')
                    for m in used[0].keys() - used[1].keys()]
        elif used[0] or used[1]:
            days = set().union(*(used[0] or used[1]).values())
            out.append(dict(day=day_text(max(days) if used[0] else min(days)), profile=rec.name, what='profile', name=rec.name,
                            before='in use' if used[0] else None, after=None if used[0] else 'in use', period='between'))
    return sorted(out, key=lambda c: (c['day'], c['profile'], c['what'], c['name']))


def _configuration(rec, answer, reasons, first, middle, last):
    """Whether the answer for this profile may be tied to its configuration: only when a recorded setting changed, and neither the
    version of the agent nor (already in `reasons`) its models or projects did."""
    calls = _main_calls(rec, first, last)
    settings = {}
    for key, by_day in {'agent_version': {}, **_settings(rec, calls)}.items():
        mixes = [_mix(by_day, calls, a, b) for a, b in ((first, middle), (middle, last))]
        settings[key] = dict(changed=_moved(*mixes), **{side: dict(percent={v: round(n, 1) for v, n in sorted(m.items(), key=lambda x: (-x[1], x[0]))},
                                                                   not_recorded=round(no, 1)) for side, (m, no) in zip(('before', 'after'), mixes)})
    named = lambda state: sorted(k for k, s in settings.items() if s['changed'] is state and k != 'agent_version')  # noqa: E731
    changed, unsure, version = named(True), named(None), settings['agent_version']['changed']
    why = [] if answer != 'cannot_tell' else [*reasons]
    if not changed:
        why.append('no recorded setting changed enough to tell the periods apart' if settings.keys() - {'agent_version'} else 'its settings are not recorded')
        if unsure:
            why.append(f"not recorded for many calls: {', '.join(unsure)}")
    if version is not False:
        why.append('the version of the agent changed too' if version else 'the version of the agent is not recorded for many calls')
    return dict(profile=rec.name, answer='cannot_tell' if why else answer, reasons=why, changed=changed, not_known=unsure,
                settings=dict(sorted(settings.items())))


def _coverage(records, first, last):
    """({profile: {reason: [days]}} for the days not wholly recorded, how many days every one of `records` has whole)."""
    bad, whole = {}, 0
    for day in range(first, last):
        ok = bool(records)
        for rec in records:
            for why in rec.partial(day):
                bad.setdefault(rec.name, {}).setdefault(why, []).append(day)
                ok = False
        whole += ok
    return bad, whole


def _span(days):
    return day_text(days[0]) if len(days) == 1 else f'{len(days)} days, {day_text(days[0])} to {day_text(days[-1])}'


def _compare(home, records, wanted, live, mult, first, middle, last, now, short):
    """experiment.report's comparison, over the two periods: same thresholds, same tests. (cost, quality, verdict, doubts, why the units
    of some calls are not known: then no change figure holds)"""
    from . import experiment as ex, modelcaps, outcomes, projects
    tasks, why = ex.load_outcomes(home, window_start=first * DAY)
    tasks = tasks and _tasks(tasks)
    known, folders = _hashed(live, records), projects.of(live)
    rows, meta, unpriced = _rows(records, known, tasks, first, last, wanted, mult)
    if rows is None:
        return None, None, None, [f'there are more than {MAX_CALLS:,} calls to compare: use a smaller --days, or --profile'], None
    unpriced = unpriced and (f"{sum(g['calls'] for g in unpriced):,} calls were stored without their model, and your multipliers make "
                             f"it matter ({_span(sorted({g['day'] for g in unpriced}))})")
    windows = first * DAY, middle * DAY, last * DAY
    events = [dict(profile=rec.name, session=None, ts=(day + 0.5) * DAY, before=None, after=None, cw_after=None, rebuild=rebuild, unreported=silent)
              for rec in records if rec.name in wanted for day, d in rec.days.items() if day != UNDATED
              for n, rebuild, silent in ((d['rebuilt'], True, False), (d['kept'], False, False), (d['silent'], None, True),
                                         (d['compressions'] - d['rebuilt'] - d['kept'] - d['silent'], None, False)) for _ in range(n)]
    held = outcomes.kept_from(home, now)
    lost, vague = ex._missed(rows, meta, now, wanted, held)
    absent = {**outcomes.may_have_run(outcomes.without_rows(rows, meta, now=now, named=wanted, kept=held), rows, meta), **lost}
    before, after, _ = ex._compare_profiles(rows, meta, mult, wanted, windows, modelcaps.load(home), lost, events, short, vague=vague)
    cost = ex.compare(before, after)
    quality = ex.quality(tasks, rows, meta, mult, wanted, windows, why or (None if tasks else 'no outcomes recorded'), absent, short)
    # what was stored, if it was under the key of now; else what the session's own record still says
    of = {(rec.name, sid): s['project'] if folders.current(s['project']) else
          folders.stamp(folders.project(known.get((rec.name, sid)) or known.get(sid))) or s['project']
          for rec in records for sid, s in rec.sessions.items()}
    mix = [_projects([r for r in rows if r['profile'] in wanted], of, a, b) for a, b in (windows[:2], windows[1:])]
    doubts = []
    if ex.mix_shift(before, after) > ex.MIX_FLAG:
        doubts.append('the model mix shifted')
    if work := ex.work_doubt(mix[:1], mix[1], folders):
        doubts.append(work)
    for m, side in ((before, 'before'), (after, 'after')):
        cost[side] = dict(main_calls=m['calls'], sessions=m['sessions'], weighted_per_main_call=m['wu_per_call'],
                          all_use_per_answered_call_at_least=m['consumed_per_answered_call_at_least'], model_mix=m['model_mix'],
                          calls_not_in_ledger=m['calls_not_in_ledger'], capture_gap_sessions=m['capture_gap_sessions'],
                          capture_gap_at_most=m['capture_gap_at_most'])
    return cost, quality, ex.gated(cost['verdict'], quality), doubts, unpriced


def _outcomes(home, first, last):
    """{kind: accepted and rejected results recorded in the period}. The outcome store is never pruned, so it is not copied."""
    from . import outcomes
    try:
        tasks = outcomes.load_store(Path(home))[0]
    except outcomes.InputError:
        return None
    out = defaultdict(lambda: dict(accepted=0, rejected=0))
    for t in tasks:
        if t['recorded_at'] is not None and first * DAY <= t['recorded_at'] < last * DAY:
            out[t['kind'] or 'unspecified']['accepted' if t['passed'] else 'rejected'] += 1
    return dict(sorted(out.items()))


def _experiments(home, store, names, since):
    """(results of the experiments of this home stopped since then, why they cannot be read). `experiment stop` keeps them with
    the experiment, worked out while the ledger still held its calls."""
    from . import experiment as ex
    from .findings import _period_state
    try:
        found = [(e, e['result']) for e in ex.load(store) if isinstance(e.get('result'), dict)] if Path(store).exists() else []
        return [dict({k: e[k] for k in ('name', 'lever', 'profiles', 'started_at', 'stopped_at')},
                     state=_period_state(r['verdict']), **{k: r[k] for k in ex.RESULT}) for e, r in found
                if r['home'] == ex.home_id(home) and e['stopped_at'] >= since and names & set(e['profiles'])], None
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        return [], f'the recorded experiments cannot be read: {type(error).__name__}'


def build(home, only=None, days=28, now=None, store=None, _read=None, behind=()):
    """The report as a dict (schemas/history.json). Reads only. `_read`: (live, mult, records) that the caller has read already.
    `behind`: refresh.behind, the agents whose newest usage is not in the ledger yet."""
    from . import capture  # it needs this module
    from .experiment import STORE
    home, now = Path(home), time.time() if now is None else now
    last = day_of(now)  # today is not finished, so it is in neither period
    first, middle = last - 2 * days, last - days
    if _read is None:
        live = sources.load_sessions(home)
        _read = (live, sources.load_config(home).get('multipliers') or {},
                 [r for r in (Record(name, d, now, live) for name, d in sources.profile_dirs(home)) if r.exists])
    live, mult, records = _read
    names = {n for n, _ in sources.profile_dirs(home, only)}
    chosen = [r for r in records if r.name in names]
    use = {r.name: [any(a <= g['day'] < b for g in r.usage) for a, b in ((first, middle), (middle, last))] for r in chosen}
    earlier, later = ([n for n, u in use.items() if u[i]] for i in (0, 1))
    wanted = sorted({*earlier, *later})
    active = [r for r in chosen if r.name in wanted]
    starts = {r.name: r.start for r in chosen if r.start is not None}
    uncovered, silent = sources.change_coverage(starts, earlier, later, first * DAY)
    short = capture.load(home, mult=mult, hashed=True)  # {(profile, session hash): (most units its source counted beyond its calls, from, to)}
    beside = capture.beside(home, wanted, first * DAY, summed=True)
    reasons, notes = [r.lost for r in records if r.lost], []  # any profile's: a session may have delegated to it
    if not earlier or not later:
        reasons.append('no calls are recorded in ' + ('either period' if not wanted else 'the earlier period' if later else 'the later period'))
    reasons += [f'{p} is recorded only from {day_text(day_of(starts[p]))}, after the earlier period began' for p in uncovered]
    reasons += [f'{p}: {why} ({_span(ds)})' for p, whys in _coverage(active, first, last)[0].items() for why, ds in whys.items()
                if not (p in uncovered and why in ('not recorded', 'the record starts during this day'))]
    from .refresh import missing
    reasons += filter(None, [missing([e for e in behind if e['agent'] in names])])
    withheld, answer = 'part of a period is not recorded' if reasons else None, 'cannot_tell'
    cost, quality, verdict, doubts, unpriced = (_compare(home, records, wanted, live, mult, first, middle, last, now, short)
                                                if earlier and later else (None, None, None, [], None))
    if unpriced:
        reasons.append(unpriced)
        withheld = withheld or 'the model of some calls was not stored'
    if withheld and cost:  # no change figure over a period that was only partly recorded, or of which the units are not known
        cost.update(verdict='withheld', diff=None, rel=None, interval_rel=None, break_even_per_failed_call=None, note=withheld)
        verdict = None
    if verdict is not None:
        if not doubts:
            answer = 'yes' if verdict == 'improved' else 'no' if verdict.startswith(('worse', 'rejected')) else answer
        reasons.append(verdict + (f": {cost['note']}" if cost['note'] else ''))
        task = quality['cost_per_accepted'] or {}
        if quality['status'] != 'held':
            reasons.append(f"quality {quality['status']}: {quality['reason']}")
        if task.get('result') == 'unclear' and task['reason']:
            reasons.append(f"cost per accepted task unclear: {task['reason']}")
    reasons += doubts
    if silent:
        notes.append(f"no calls of {', '.join(silent)} in the later period: it stopped working or stopped recording")
    # each profile is judged by itself, exactly as --profile does: pooled use cannot be tied to the settings of one
    configuration = [_configuration(r, answer, reasons, first, middle, last) for r in active] if len(wanted) == 1 else [
        c for name in wanted for c in build(home, [name], days, now, store, _read, behind)['configuration']]
    if undated := sum(r.days[UNDATED]['calls'] for r in chosen if UNDATED in r.days):
        notes.append(f'{undated:,} calls without a usable start time are in no day')

    notes += [f'capture: {x}' for x in beside['notes']]

    def beyond(a, b):
        return sum(capture.within(short, [r.name for r in chosen], a * DAY, b * DAY).values())

    results, why = _experiments(home, store or STORE, names, first * DAY)
    notes += [why] if why else []
    if answer in ('yes', 'no'):
        notes.append('this is one look at two periods that move every day. Run daily, it finds a change by chance several times as often: for a verdict on a change you '
                     'made, `tokenscope experiment start` fixes one date in advance')

    def period(a, b, side):
        gaps, whole = _coverage(active, a, b)
        use = _use([g for r in chosen for g in r.usage if a <= g['day'] < b], mult)
        if not use['calls'] and (gaps or not active):  # nothing recorded is not nothing used
            use = dict.fromkeys(use)
        elif gaps or (more := beyond(a, b)) == math.inf:
            use['weighted_bounds'][1] = None
        elif more and use['weighted_bounds'][1] is not None:
            use['weighted_bounds'][1] += math.ceil(more)
        gone = lambda why: sum(g['calls'] for r in active for g in r.gaps if g['why'] == why and g['first'] < b and g['last'] >= a)  # noqa: E731
        return dict(first_day=day_text(a), last_day=day_text(b - 1), days=b - a, days_wholly_recorded=whole,
                    profiles=earlier if side == 'before' else later, **use,
                    may_be_missing_calls={why: gone(why) for why in ('pruned', 'replaced', 'dropped')},
                    partly_recorded={p: {why: [day_text(d) for d in ds] for why, ds in whys.items()} for p, whys in gaps.items()},
                    comparison=cost.pop(side) if cost else None, outcomes=_outcomes(home, a, b), tasks=quality and quality[side])

    def daily(day):
        groups = [g for r in chosen for g in r.usage if g['day'] == day]
        gaps = {r.name: why for r in active if (why := r.partial(day))}
        if not groups and (gaps or not active):
            return dict(day=day_text(day), calls=None, weighted=None, weighted_bounds=None, unknown_usage_calls=None, partly_recorded=gaps)
        u, more = _use(groups, mult), beyond(day, day + 1)
        lo, hi = u['weighted_bounds']
        return dict(day=day_text(day), calls=u['calls'], weighted=u['weighted'],
                    weighted_bounds=[lo, None if gaps or hi is None or more == math.inf else hi + math.ceil(more)],
                    unknown_usage_calls=u['unknown_usage_calls'], partly_recorded=gaps)
    return dict(
        schema='tokenscope.history.v1', label=LABEL, question=f'more efficient than in the {days} days before?', answer=answer,
        reasons=reasons, verdict=verdict, days=days, day_basis='UTC; today is not finished and is left out', profiles=wanted,
        periods=dict(before=period(first, middle, 'before'), after=period(middle, last, 'after')), cost=cost,
        quality=quality and {k: quality[k] for k in ('status', 'reason', 'diff', 'interval', 'cost_per_accepted', 'skipped')},
        configuration=configuration, changes=_changes(chosen, first, middle, last),
        experiments=results,
        capture=beside['profiles'], notes=notes, daily=[daily(d) for d in range(first, last)],
        store=dict(max_days=MAX_DAYS, max_bytes=MAX_BYTES, profiles=[
            dict(profile=r.name, stored=r.stored, bytes=r.bytes, first_day=None if r.start is None else day_text(day_of(r.start)),
                 days=sum(d != UNDATED for d in r.days), usable=r.lost is None) for r in chosen]))


# ---- the command -------------------------------------------------------------------------------------------------------

ANSWERS = {'yes': 'YES', 'no': 'NO', 'cannot_tell': 'CANNOT TELL'}


def _changed(x):
    if 'in use' in (x['before'], x['after']):
        return f"{'calls' if x['what'] == 'profile' else x['name']} {'first' if x['after'] else 'last'} seen"
    return f"{x['name']} {x['before'] or 'not set'} -> {x['after'] or 'not set'}"


def _shares(side):
    return ', '.join([f'{v} {n:.0f}%' for v, n in side['percent'].items()][:4] + (['...'] if len(side['percent']) > 4 else [])
                     + ([f"not recorded {side['not_recorded']:.0f}%"] if side['not_recorded'] else []))


def _units(ends):
    """measure.span_text, short enough for a column. The ends are rounded outwards, so a known total is up to one unit wide."""
    lo, hi = ends
    return f'{hi:,}' if hi is not None and hi - lo <= 1 else span_text(ends) if hi is None else f'{lo:,}..{hi:,}'


def _day_line(x):
    if x['calls'] is None:
        return f"{x['day']:<12}{'not recorded':>12}"
    why = sorted({w for ws in x['partly_recorded'].values() for w in ws})
    return f"{x['day']:<12}{x['calls']:>12,}  {_units(x['weighted_bounds'])}" + (f"  PARTLY RECORDED: {'; '.join(why)}" if why else '')


def render(d, daily=False):
    b, a = d['periods']['before'], d['periods']['after']
    L = ['TOKENSCOPE / HISTORY', f"Are your agents {d['question']} {ANSWERS[d['answer']]}", *(f'  - {r}' for r in d['reasons'])]
    c = d['cost']
    if c and c['rel'] is not None:
        L.append(f"  units per answered main call that reported: {100 * c['rel']:+z.1f}% "
                 f"(90% interval {100 * c['interval_rel'][0]:+.1f}..{100 * c['interval_rel'][1]:+z.1f}%)")
    L += [f"  {d['label']}. Days are UTC, today is left out", '', f"{'':<32}{'before':>26}{'after':>26}"]
    num = lambda v: 'unknown' if v is None else f'{v:,}'  # noqa: E731
    cmp_, tasks = (lambda p: p['comparison'] or {}), (lambda p: p['tasks'] or {})
    share = lambda v: share_text(v, 1)  # noqa: E731
    for name, f in (
            ('period', lambda p: f"{p['first_day']}..{p['last_day'][5:]}"),
            ('days wholly recorded', lambda p: f"{p['days_wholly_recorded']} of {p['days']}"),
            ('calls recorded', lambda p: num(p['calls'])),
            ('  failed', lambda p: num(p['failed_calls'])),
            ('  usage not fully reported', lambda p: num(p['unknown_usage_calls'])),
            ('calls that may be missing', lambda p: num(sum(p['may_be_missing_calls'].values()))),
            ('weighted units', lambda p: 'unknown' if p['weighted_bounds'] is None else _units(p['weighted_bounds'])),
            ('  per main call that reported', lambda p: num(cmp_(p).get('weighted_per_main_call'))),
            ('  all use per answered, at least', lambda p: num(cmp_(p).get('all_use_per_answered_call_at_least'))),
            ('input read from cache', lambda p: share(p['cache_read_share'])),
            ('accepted tasks with calls', lambda p: f"{tasks(p).get('passed', 0)} of {tasks(p).get('outcomes', 0)}"),
            ('  units per accepted task', lambda p: ('at least ' if tasks(p).get('partially_unknown') else '')
             + num(tasks(p).get('weighted_per_success')))):
        L.append(f'{name:<32}{f(b):>26}{f(a):>26}')
    for name, p in (('before', b), ('after', a)):
        if p['outcomes']:
            L.append(f'results recorded {name}: ' + ', '.join(f"{k} {n['accepted']} accepted {n['rejected']} rejected" for k, n in p['outcomes'].items()))
    if d['configuration']:
        L += ['', 'Is the configuration more efficient? Each agent by itself, by its recorded settings']
    for c in d['configuration']:
        L += [f"  {c['profile']}: {ANSWERS[c['answer']]}", *(f'    - {r}' for r in c['reasons'] if r not in d['reasons'])]
        if any(r in d['reasons'] for r in c['reasons']):
            L.append('    - see the reasons above')
        L += [f"    {k}: {_shares(s['before'])} -> {_shares(s['after'])}" for k, s in c['settings'].items() if s['changed'] is not False]
    if d['changes']:
        L += ['', 'What changed (between the periods, or inside the earlier or the later one)',
              *(f"  {x['day']}  {x['period']:<7}  {x['profile']}: {_changed(x)}" for x in d['changes'])]
    if d['experiments']:
        L += ['', 'Experiment results', *(f"  {e['name']} ({e['lever']} on {', '.join(e['profiles'])}): {e['verdict']}"
                                          + ('' if e['rel'] is None else f", {100 * e['rel']:+z.1f}% per call") for e in d['experiments'])]
    if daily:
        L += ['', f"{'day (UTC)':<12}{'calls':>12}  weighted units", *map(_day_line, d['daily'])]
    L += ['', *(f'note: {n}' for n in d['notes'])] if d['notes'] else []
    began = [f"{p['profile']} from {p['first_day']}" for p in d['store']['profiles'] if p['first_day']]
    L += ['', f"Recorded: {', '.join(began)}." if began else 'Nothing is recorded yet: no ledger with calls was found.']
    if not all(p['stored'] for p in d['store']['profiles']):
        L.append('Not every profile has a history file yet. It is made by the Hermes plugin, an ingest, or `tokenscope history update`.')
    return '\n'.join(L)


def stamped(home, only, days, store=None, show=None, behind=()):
    """(build() with `data_trust`, show() of it with the warning line): what the command and `sdk.history` give."""
    from . import health

    data = build(home, only, days, store=store, behind=behind)
    return health.stamp(data, show and show(data), home, only, time.time() - 2 * days * 86400,  # both periods it compares
                        window=time.time())  # its daily totals outlive the rows, so no `stored_from`


def run(args):
    home = sources.hermes_home(args.home)
    if args.action == 'update':
        results = update(home, args.profile, timeout=10)
        print(json.dumps({'updated': dict(results)}, indent=2) if args.json else
              '\n'.join(f'{name}: {what}' for name, what in results) or f'no ledger under {home}')
        return 2 if failed(results) else 0
    from .refresh import behind

    data, text = stamped(home, args.profile, args.days, args.store, None if args.json else lambda d: render(d, args.daily),
                         behind(args, day_of(time.time()) * DAY))  # today is in neither period
    print(json.dumps(data, indent=2) if args.json else text)
    return 0
