"""Read-only loaders over every Hermes profile (ledgers + state.db). Fail soft; never emits prompts or replies."""

import contextlib
import functools
import hashlib
import itertools
import json
import os
import re
import shlex
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from .core import dated, deleted_until, read_only, reader, undated
from .measure import answered
from .ttlcache import TTLCache

READ_TOOLS = frozenset({'read_file', 'Read', 'read'})  # whole-file reads (attrib, optimise): the only results whose path is read
EXCLUDE_MARKER = 'exclude'  # an empty <profile>/tokenscope/exclude file leaves that profile out of reports


def sid8(session_id):
    return hashlib.sha256(str(session_id).encode()).hexdigest()[:8]


def hermes_home(arg=None):
    if arg:
        return Path(arg)
    if os.environ.get('TOKENSCOPE_HOME'):
        return Path(os.environ['TOKENSCOPE_HOME'])
    if os.environ.get('HERMES_HOME'):  # inside a profile this is <root>/profiles/<name>: report from the root
        home = Path(os.environ['HERMES_HOME'])
        return home.parent.parent if home.parent.name == 'profiles' else home
    base = os.environ.get('LOCALAPPDATA')
    if base and (Path(base) / 'hermes').is_dir():  # Windows install location
        return Path(base) / 'hermes'
    return Path.home() / '.hermes'  # Linux, macOS, WSL


AGENTS_DIR = ('tokenscope', 'agents')  # <home>/tokenscope/agents/<agent>/ is shaped like a profile dir (docs/sdk.md)
AGENT_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}', re.ASCII)
WINDOWS_RESERVED = frozenset({'con', 'prn', 'aux', 'nul', *(f'{d}{i}' for d in ('com', 'lpt') for i in range(1, 10))})


def valid_agent(name):
    """An SDK agent name: a Hermes-style profile id that is also a safe directory name on Windows."""
    return type(name) is str and AGENT_NAME.fullmatch(name) is not None and name not in WINDOWS_RESERVED


def agent_dir(home, agent):
    return Path(home).joinpath(*AGENTS_DIR, agent)


def shown(name):
    """A directory name as reports use it: what a terminal would act on or cannot print is escaped, and so is a backslash, so
    two directories never share a name."""
    return ''.join('\\\\' if c == '\\' else c if c.isprintable() else c.encode('unicode_escape', 'surrogatepass').decode('ascii') for c in name)


def profile_dirs(home, only=None, agents=True):
    """[(profile name, dir)]: 'default' is the home itself; others live in home/profiles/<name>. With `agents`,
    SDK agents follow as 'agent:<name>' (a colon cannot occur in a Hermes profile name). Hermes-specific callers
    (state.db, config, chat context) pass agents=False."""
    out = [('default', home)] + [(shown(p.name), p) for p in sorted((home / 'profiles').glob('*')) if p.is_dir()]
    if agents:
        out += [(f'agent:{p.name}', p) for p in sorted(home.joinpath(*AGENTS_DIR).glob('*'))
                if p.is_dir() and valid_agent(p.name)]
    if only:  # by the name shown; a directory's own name works too when no other is shown by it
        names = {n for n, _ in out}
        out = [(n, d) for n, d in out if n in only or n == shown(d.name) and d.name in set(only) - names]
    return [(n, d) for n, d in out if not (d / 'tokenscope' / EXCLUDE_MARKER).exists()]


def no_ledger(home, only=None):
    """What to say when a report finds no ledger to read. A mistyped --profile is named as that, not as an empty home."""
    have = [n for n, d in profile_dirs(home) if (d / 'tokenscope' / 'ledger.sqlite3').is_file()] if only else []
    if have:
        return f'no ledger for profile {", ".join(only)} under {home}. Profiles with one: {", ".join(have)}.'
    return (f'no ledger under {home} yet. Run `tokenscope init` (in Hermes: enable the plugin and make one call), '
            'or pass --home <hermes home>.')


OK_ROWS = "outcome = 'success' AND "


def _ro(path):
    return sqlite3.connect(read_only(Path(path).resolve()), uri=True)


def _require_columns(db, name, columns):
    have = {r[1].lower() for r in db.execute('PRAGMA table_info(requests)')}
    if have and not set(columns) <= have:  # no table at all: the caller's query fails and the ledger is skipped
        raise ValueError(f"ledger of profile {name} lacks column(s): {', '.join(sorted(set(columns) - have))}")


def _dicts(cursor, **more):
    """``dict(row, **more)`` of each row. A ``sqlite3.Row`` finds each of its columns by name, one after the other, which was two
    fifths of the time a report took to load its calls."""
    names = [c[0] for c in cursor.description]
    return (dict(zip(names, r), **more) for r in cursor)


def _load_requests(home, only=None, since=None, columns=None, attempts=False):
    """Ledger rows from all profiles, each tagged with 'profile': successful responses only, or with `attempts` every
    attempt (also failed calls and stream handoffs, whose usage is usually unknown). `columns` (a tuple of requests-table column
    names, must include started_at) keeps only those fields per row: a caller that reads a handful of fields
    avoids holding the other ~15 for every call. A column a ledger lacks raises ValueError (it is never read as an
    empty ledger). Default: every column."""
    if columns is not None:
        if (not isinstance(columns, (tuple, list)) or not columns or 'started_at' not in columns
                or not all(isinstance(c, str) and re.fullmatch(r'[a-z_]+', c) for c in columns)):
            raise ValueError('columns must be a non-empty tuple of plain column names including started_at')
    sel = ', '.join(columns) if columns else '*'
    rows = []
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                if columns:
                    _require_columns(db, name, columns)
                # the unary + keeps SQLite from walking the index to read nearly every row
                q = f"SELECT {sel} FROM requests WHERE {'' if attempts else OK_ROWS}{dated('+started_at')}" + (
                    ' AND started_at >= ?' if since is not None else '')
                rows += [*_dicts(db.execute(q, (since,) if since is not None else ()), profile=name)]
        except (OSError, sqlite3.Error):
            continue
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def load_active_calls(home, only, since, columns):
    """The answered main calls that began at or after ``since``, and every earlier one of a session that has such a call: what
    ``load_attempts`` with these ``columns`` and no ``since`` holds of them, in its order. The rest of the history is passed over
    inside SQLite, so what is held grows with the window and not with the ledger."""
    rows, main = [], f"kind = 'main' AND {OK_ROWS}{dated('+started_at')}"
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                _require_columns(db, name, columns)
                rows += [*_dicts(db.execute(
                    f"""SELECT {', '.join(columns)} FROM requests WHERE {main} AND (+started_at >= ?1 OR session_id IN (
                        SELECT session_id FROM requests WHERE kind = 'main' AND {OK_ROWS}{dated()} AND started_at >= ?1
                        AND session_id <> '')) ORDER BY rowid""", (since,)), profile=name)]
        except (OSError, sqlite3.Error):
            continue
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def each_ledger(home, only, read):
    """``[read(profile name, db)]`` of the ledgers that can be read, for a report that counts rows while they are read instead of
    holding them. As in the loaders, one that fails part way adds nothing."""
    out = []
    for name, d in profile_dirs(home, only):
        with contextlib.suppress(OSError, sqlite3.Error), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is not None:
                out.append(read(name, db))
    return out


def session_index(home, only=None):
    """``(sessions, loose)``. sessions: {(profile, session id): dict(calls, undated, first, last)} of every attempt, whatever its
    outcome; first and last are None where no call has a usable start time. loose: {profile: dated calls that name no session}."""
    out, loose, ok = {}, {}, dated()
    for name, d in profile_dirs(home, only):
        with contextlib.suppress(OSError, sqlite3.Error), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is None:
                continue
            found = db.execute(f'''SELECT session_id, total({ok}), count(*), min(CASE WHEN {ok} THEN started_at END),
                                   max(CASE WHEN {ok} THEN started_at END) FROM requests GROUP BY session_id''').fetchall()
            for sid, calls, every, first, last in found:
                if sid:
                    out[name, sid] = dict(calls=int(calls), undated=every - int(calls), first=first, last=last)
                else:
                    loose[name] = loose.get(name, 0) + int(calls)
    return out, loose


def load_session_attempts(home, keys):
    """Every dated attempt of these (profile, session id) keys, in the shape and order of ``load_attempts``."""
    wanted, rows = {}, []
    for profile, sid in keys:
        wanted.setdefault(profile, []).append(sid)
    for name, d in profile_dirs(home, list(wanted) or ['']):
        with contextlib.suppress(OSError, sqlite3.Error), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            for i in range(0, len(wanted.get(name, ())) if db is not None else 0, 500):
                part = wanted[name][i:i + 500]
                rows += [dict(r, profile=name) for r in db.execute(
                    f"SELECT * FROM requests WHERE {dated('+started_at')} AND session_id IN ({', '.join('?' * len(part))})", part)]
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def load_cache_use(home, only=None):
    """One row for each (profile, provider, model) with the most it ever wrote to and read from cache in one call: what
    ``measure.silent_writers`` needs of a whole ledger."""
    rows = []
    for name, d in profile_dirs(home, only):
        with contextlib.suppress(OSError, sqlite3.Error), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is not None:
                rows += [dict(r, profile=name) for r in db.execute(
                    f'''SELECT provider, model, max(cache_write_tokens) AS cache_write_tokens, max(cached_input_tokens) AS cached_input_tokens
                        FROM requests WHERE {dated('+started_at')} GROUP BY provider, model''')]
    return rows


def load_undated(home, only=None):
    """Every attempt without a usable start time, tagged with 'profile'. In no period of a report; a claim that a window stayed
    within a limit has to allow for them, since each may belong to it."""
    rows = []
    for name, d in profile_dirs(home, only):
        with contextlib.suppress(OSError, sqlite3.Error), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is not None:
                rows += [dict(r, profile=name) for r in db.execute(f'SELECT * FROM requests WHERE {undated()}')]
    return rows


def _latency_window(since):
    return dated('+r.started_at') + (' AND r.started_at >= ?' if since is not None else '')


def latency_rows(name, db, since=None):
    """The rows of one ledger for ``load_latency_rows``, one at a time."""
    timed = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'request_timing'").fetchone()
    q = ('SELECT r.*, t.event_id IS NOT NULL AS timed, t.first_chunk_at, t.finish_reason FROM requests r '
         'LEFT JOIN request_timing t ON t.event_id = r.event_id' if timed else
         'SELECT r.*, 0 AS timed, NULL AS first_chunk_at, NULL AS finish_reason FROM requests r')
    return _dicts(db.execute(f"{q} WHERE r.kind = 'main' AND {_latency_window(since)}", (since,) if since is not None else ()), profile=name)


def load_latency_rows(home, only=None, since=None, left_out=None):
    """Main-call ledger rows (success and failed) since `since`, each tagged with 'profile', 'timed' (a
    `request_timing` row exists), 'first_chunk_at' and 'finish_reason'. A ledger without the 0.6 timing table gives
    timed=False on every row: timing not recorded, never 0. ``left_out``, a Counter, receives how many 'auxiliary' calls of
    the window are in none of the rows."""
    rows = []
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                rows += latency_rows(name, db, since)
                if left_out is not None:
                    window = _latency_window(since)
                    left_out['auxiliary'] += db.execute(f"SELECT count(*) FROM requests r WHERE r.kind IS NOT 'main' AND {window}",
                                                        (since,) if since is not None else ()).fetchone()[0]
        except (OSError, sqlite3.Error):
            continue
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def unreadable(home, only=None, since=None):
    """Profiles whose ledger exists but cannot be read (corrupt, locked, no table). The loaders skip such a ledger, so a
    total over the rest is a lower bound: whoever reports one must say so."""
    out = []
    for name, d in profile_dirs(Path(home), only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is not None:  # touches every row the loaders would, so damage further in is found too
                    db.execute('SELECT total(input_tokens) FROM requests' + (' WHERE started_at >= ?' if since is not None else ''),
                               (since,) if since is not None else ()).fetchone()
        except (OSError, sqlite3.Error):
            out.append(name)
    return out


def require_readable(home, only=None):
    """Raise sqlite3.DatabaseError naming the ledgers that cannot be read: for conclusions that need every call."""
    lost = unreadable(home, only)
    if lost:
        raise sqlite3.DatabaseError(f"the ledger of {', '.join(lost)} could not be read, so its calls would be missing")


def profile_starts(home, only=None):
    """{profile: the epoch from which its record is whole}: before it its use is unknown, not 0 (docs/measurement.md, "Coverage is
    per profile"). That is its first ledger row (any outcome), or where the last deleted call began if that is later: rows from
    before that are still loaded. No readable row, no entry."""
    starts = {}
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                v = db.execute(f'SELECT MIN(started_at) FROM requests WHERE {dated()}').fetchone()[0]
                if v is not None:
                    starts[name] = max(v, (deleted_until(db) or (v,))[0])
        except (OSError, sqlite3.Error):
            continue
    return starts


def ledger_start(home, only=None):
    """Epoch of the earliest row across the profiles, or None. For "when does the record begin"; whether a period is
    covered is decided per profile (`unrecorded`), never from this."""
    return min(profile_starts(home, only).values(), default=None)


def unrecorded(starts, profiles, since):
    """The `profiles` (those with calls) whose record does not reach back to `since`."""
    return sorted(p for p in set(profiles) if not (p in starts and starts[p] <= since))


def change_coverage(starts, earlier, later, since):
    """The one rule for a figure that compares two periods; `since` is where the earlier one begins, `earlier` / `later`
    the profiles with calls in each. -> (uncovered, silent): with any `uncovered` profile there is no change figure;
    `silent` ones (calls before, none now) are named beside it."""
    return unrecorded(starts, later, since), sorted(set(earlier) - set(later))


def split_answered(rows):
    """(answered rows, failed attempts, other unanswered attempts): a report about answers uses the first and names how
    many of the others it leaves out."""
    kept, failed, other = [], 0, 0
    for r in rows:
        if answered(r):
            kept.append(r)
        elif r.get('outcome') == 'failed':
            failed += 1
        else:
            other += 1
    return kept, failed, other


def left_out_text(failed, other):
    """What a report about answers says it leaves out."""
    return (f'answered calls only: {failed:,} failed attempts left out'
            + (f', {other:,} other attempts without an answer' if other else ''))


NO_SIZE = 'the latest main call reported no prompt size'
SDK_CONTEXT = 'SDK and OTLP events do not say which context of a session a call belongs to'


def latest_contexts(home, only=None, agents=True):
    """[(row, why)]: of each ledger, the latest successful call of a main chat, tagged with 'profile'. `why` is None, or the
    reason no call can be named as a main chat's (row is then only the latest call, for its time). A subagent's call is
    passed over. input_tokens is None when the call reported none: the size is then unknown, never an older call's."""
    out = []
    for name, d in profile_dirs(home, only, agents):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                main_chat, newest = _main_chat(name, d), None
                named = '' if name.startswith('agent:') else 'AND session_id IS NOT NULL '  # an agent without one is named as unread
                for r in db.execute(f"SELECT * FROM requests WHERE outcome = 'success' AND kind = 'main' {named}"
                                    f"AND {dated()} ORDER BY started_at DESC"):
                    row = dict(r, profile=name)
                    newest = newest or row
                    is_main, why = main_chat(row)
                    if is_main:
                        out.append((row, None))
                        break
                    if is_main is None:
                        out.append((newest, why))
                        break
        except (OSError, sqlite3.Error):
            continue
    return out


def _main_chat(name, directory):
    """row -> (True: a main chat's call, False: a subagent's, None: cannot be told; why not)."""
    agent = name.removeprefix('agent:')
    if name == agent:  # Hermes: a delegated child has its own session, marked in state.db. Unmarked, it is a chat.
        children = functools.cache(lambda sid: _hermes_child(directory / 'state.db', sid))
        return lambda row: (not children(row['session_id']), None)
    if agent not in AGENT_READERS:
        return lambda row: (None, SDK_CONTEXT)
    mod = _adapter(agent)

    @functools.cache
    def known(sid):
        try:
            return mod.main_calls(mod.default_dir(), sid)
        except (OSError, sqlite3.Error, ValueError):
            return None

    def check(row):
        if row['session_id'] is None:
            return None, SDK_CONTEXT
        calls = known(row['session_id'])
        if calls is None:
            return None, "session record not found: a subagent's call cannot be told from the chat's"
        if agent != 'claude-code':  # a subagent is a session of its own
            return calls, None
        if not calls:  # a subagent is started by a call of the chat, so a transcript without one cannot say whose this is
            return None, "no call could be read from the session's transcript: a subagent's call cannot be told from the chat's"
        # Its subagents share the session id: only a call in the session's own transcript is the chat's.
        rid = row['request_id'] or ''
        if row['event_id'] in calls or rid in calls or mod.sdk.request_hash(rid) in calls:
            return True, None
        return (False, None) if row['event_id'].startswith('cc-') else (None, SDK_CONTEXT)

    return check


def _hermes_child(state_db, sid):
    """Whether Hermes recorded this session as a delegated child. A compression continuation of a chat is not one."""
    try:
        with closing(_ro(state_db)) as db:
            there = {r[1] for r in db.execute('PRAGMA table_info(sessions)')}
            cols = [c if c in there else 'NULL' for c in ('source', 'model_config')]
            found = db.execute(f"SELECT {', '.join(cols)} FROM sessions WHERE id = ?", (sid,)).fetchone()
    except (OSError, sqlite3.Error):
        return False
    if not found:
        return False
    try:
        config = json.loads(found[1] or '{}')
    except (ValueError, TypeError, RecursionError):
        config = None
    return found[0] == 'subagent' or type(config) is dict and bool(config.get('_delegate_from'))


def latest_main_by_profile(home, only=None):
    """[row]: each Hermes profile's latest main chat call (``latest_contexts``)."""
    return [row for row, why in latest_contexts(home, only, agents=False) if why is None]


def latest_main(home, only=None):
    """Most recent main-call row across profiles (or only those named), or None."""
    return max(latest_main_by_profile(home, only), key=lambda r: r['started_at'], default=None)


def _each_state(home, only=None, *, strict=False):
    for name, d in profile_dirs(home, only, agents=False):
        p = d / 'state.db'
        try:
            # A missing history is normal. In strict evidence capture, an
            # existing path we cannot inspect or open is not an empty history.
            p.stat()
        except FileNotFoundError:
            continue
        except OSError:
            if strict:
                raise
            continue
        try:
            with closing(_ro(p)) as db:
                yield name, db
        except (OSError, sqlite3.Error):
            if strict:
                raise
            continue


def load_sessions(home, only=None, dirs=None, *, strict=False, rows=None, folders=True, among=None):
    """session_id -> dict(profile, model, cwd, root, parent, started) merged over state.db files. Default: all profiles,
    unfiltered (delegation trees cross profiles). With `only` (profile names), just those profiles' state.db files are
    opened: the dashboard uses it so one profile's page never shows another's model or project metadata. `started` is
    the session's start time (epoch seconds), `last` when Hermes last saw it active, `calls` how many answered main calls
    Hermes itself counted in it and `messages` how many messages it holds; None when the state.db has no such column or value.
    Sessions of ingested agents get an entry from the agent's own files (``dirs``: {agent: directory}, else its default):
    cwd, the parent it names, and ``parent_known`` (the files could say whether there is one). Held in memory only.
    A session whose SDK events named a project, and whose folder is not known, has that name in ``project``.
    ``projects.of(result)`` tells the project of each.
    A report that uses the metadata of its own calls only passes them as ``rows``, and one that needs no folder or parent,
    only the model, passes ``folders=False``: then an agent's files are not opened for sessions that could not matter. ``among``:
    look for no other sessions than these in an agent's files.
    Strict exposure capture reads Hermes state.db metadata only (the source of its tool rows), propagating read failures."""
    from .projects import Sessions  # it reads a key through cachebust, which imports this module

    meta = Sessions(home)

    def add(name, sid, new):
        old = meta.setdefault(sid, new)
        if old != new:  # one id, two profiles: a field they disagree on is unknown, not the first one read
            if old['profile'] is not None:  # None: the entry already merged from two profiles
                meta.setdefault((old['profile'], sid), old)  # each owner's own entry: measure.session_meta
            meta[name, sid] = new
            meta[sid] = {k: v if v == new.get(k) else None for k, v in old.items()}

    for name, db in _each_state(home, only, strict=strict):
        try:
            there = {r[1] for r in db.execute('PRAGMA table_info(sessions)')}  # older Hermes versions lack some of these
            if not there:  # readable history with no session metadata table
                continue
            extra = ', '.join(c if c in there else 'NULL' for c in ('started_at', 'last_activity_at', 'api_call_count', 'message_count'))
            for sid, model, cwd, root, parent, started, last, calls, messages in db.execute(
                    f'SELECT id, model, cwd, git_repo_root, parent_session_id, {extra} FROM sessions'):
                new = dict(profile=name, model=model, cwd=cwd, root=root, parent=parent,
                           started=started if isinstance(started, (int, float)) else None,
                           last=last if isinstance(last, (int, float)) else None,
                           calls=calls if isinstance(calls, int) else None,
                           messages=messages if isinstance(messages, int) else None)
                add(name, sid, new)
        except sqlite3.Error:
            if strict:
                raise
            continue
    if strict:
        return meta
    seen = None if rows is None else {r['session_id'] for r in rows}
    said, recorded_ids = _named_projects(home, only), agent_sessions(home, only)
    for agent in {**recorded_ids, **said}:
        wanted, named, found = recorded_ids.get(agent, set()), said.get(agent, {}), {}
        if not folders:  # an agent's files name no model, but an id Hermes also has stops being known by either
            wanted, named = {s for s in wanted if s in meta}, {s: p for s, p in named.items() if s in meta}
        elif seen is not None and agent == 'claude-code':  # one file a session, and none names a parent to follow
            wanted = wanted & seen
        if among is not None:
            wanted = wanted & among
        if wanted:
            with contextlib.suppress(OSError, sqlite3.Error, ValueError):
                mod = _adapter(agent)
                found = mod.session_meta(mod.default_dir((dirs or {}).get(agent)), wanted)
        name = f'agent:{agent}'
        for sid in {**found, **named}:
            m = found.get(sid) or dict(cwd=None, parent=None, parent_known=False)
            add(name, sid, dict(profile=name, model=None, cwd=m['cwd'], root=None, parent=m['parent'], started=None,
                                last=None, calls=None, messages=None, parent_known=m['parent_known'],
                                **({'project': named[sid]} if sid in named and not m['cwd'] else {})))
    return meta


def _named_projects(home, only=None):
    """{agent: {session id: the project its SDK events named last}}, as the ledger holds it: the name as it was sent (docs/sdk.md)."""
    out = {}
    for name, d in profile_dirs(Path(home), only):
        if not name.startswith('agent:'):
            continue
        with contextlib.suppress(OSError, sqlite3.Error, ValueError), reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
            # few ledgers name any: ask the short table first. One from before it has no such table, which is an error here
            named = "instr(setup, '\"project\":')"
            if db is None or not db.execute(f'SELECT 1 FROM setups WHERE {named} LIMIT 1').fetchone():
                continue
            rows = db.execute(f'''SELECT session_id, setup, max(started_at) FROM requests JOIN setups ON setups.id = setup_id
                WHERE {named} AND session_id IS NOT NULL AND {dated()} GROUP BY session_id''')
            out[name.removeprefix('agent:')] = {sid: p for sid, setup, _ in rows if (p := json.loads(setup).get('project'))}
    return out


# ---- ingested agents: what their own files say, read at report time, never stored ----------------------------------

# The most each source can reach; `optimise.capabilities` says what one window reached. The README table is written from
# this (scripts/readme_sync.py, checked by tests/test_readme.py). `results`: where tool output is read at report time.
SUPPORT = {
    'claude-code': dict(name='Claude Code', doc='docs/claude-code.md', arrives='`init`, or the plugin',
                        results='transcripts', note='Transcripts hold no request timing or failed calls'),
    'codex': dict(name='Codex', doc='docs/codex.md', arrives='`init`, or the plugin', results='session files',
                  note='Some builds do not report cache writes. No repeated-read finding'),
    'opencode': dict(name='OpenCode', doc='docs/opencode.md', arrives='`init`, or `ingest opencode`', results='session files',
                     note='OpenCode v2. Usage is a lower bound'),
    'hermes': dict(name='Hermes Agent', doc='#hermes-agent', arrives='Recorded live by the plugin', results='state.db',
                   note='Adds a context alert and cache-bust diagnosis'),
    'otlp': dict(name='OpenTelemetry GenAI', doc='docs/otel.md', arrives='`ingest otlp`, or a loopback receiver', results=None,
                 note='OTLP/JSON only'),
    'sdk': dict(name='Your own agent', doc='docs/sdk.md', arrives='Python SDK, or `tokenscope record`', results=None,
                note='Usage events, no content'),
}
AGENT_READERS = ('claude-code', 'codex', 'opencode')
# Claude Code transcripts keep their own loader (claudecode.load_tool_results)
RESULT_AGENTS = tuple(k for k, v in SUPPORT.items() if v['results'] == 'session files')


def _adapter(agent):
    from . import claudecode, codex, opencode  # they import this module

    return {'claude-code': claudecode, 'codex': codex, 'opencode': opencode}[agent]


def agent_sessions(home, only=None, agents=AGENT_READERS):
    """{agent: session ids in its ledger}. An agent's files are read only for these: a separate home (``demo``, a test)
    never picks up sessions it did not ingest."""
    out = {}
    for name, d in profile_dirs(Path(home), only):
        agent = name.removeprefix('agent:')
        if name == agent or agent not in agents:
            continue
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                ids = {r[0] for r in db.execute('SELECT DISTINCT session_id FROM requests') if isinstance(r[0], str)}
        except (OSError, sqlite3.Error):
            continue
        if ids:
            out[agent] = ids
    return out


def load_agent_tool_results(home, only=None, since=None, big_tokens=20_000, dirs=None, covered=None, sessions=None):
    """Codex and OpenCode tool results in the ``load_tool_results`` shape, for the sessions their ledgers hold.
    ``covered``, a dict, receives per agent ``dict(read=session ids whose records were read, unreadable=results whose
    size could not be told)``. ``sessions``: only these of them."""
    out = []
    for agent, wanted in agent_sessions(home, only, RESULT_AGENTS).items():
        wanted = wanted if sessions is None else wanted & sessions
        stats, read = Counter(), set()
        try:
            mod = _adapter(agent)
            rows, read = mod.load_tool_results(mod.default_dir((dirs or {}).get(agent)), wanted, since, big_tokens, stats)
        except (OSError, sqlite3.Error, ValueError):
            rows = []
        out += [dict(r, profile=f'agent:{agent}') for r in rows]
        if covered is not None:
            covered[agent] = dict(read=read, unreadable=stats['unreadable_result'])
    return out


def recorded(home):
    """The profiles and agents of this home that have a ledger and are not excluded from reports."""
    return {name for name, d in profile_dirs(Path(home)) if (d / 'tokenscope' / 'ledger.sqlite3').is_file()}


def reads_claude(home, only=None, source='all', claude_dir=None):
    """Whether a report may read Claude Code's transcripts. --home does not move them, so 'all' reads them only for a home
    that records Claude Code (or for a folder that was named): a demo or other separate home would otherwise report this
    person's own work, and tool results without their calls have the wrong input to be a share of."""
    if only and 'agent:claude-code' not in only:
        return source == 'claude-code'
    return source == 'claude-code' or source == 'all' and bool(claude_dir or 'agent:claude-code' in recorded(home))


def load_outputs(home, only=None, since=None, big_tokens=20_000, source='all', claude_dir=None, dirs=None):
    """Every tool result a report about this home may use, and what was read to get them: ``(results, read)``.
    Hermes results come first (``read['hermes_results']`` of them), from state.db; then Claude Code transcripts; then
    Codex and OpenCode files. ``read`` also holds ``hermes`` (profiles whose state.db was read), ``claude`` (session ids
    seen in transcripts) and ``agents`` (``load_agent_tool_results``' coverage). Shared like ``load_tool_results``."""
    def load(floor):
        read = dict(hermes=set(), claude=set(), agents={}, hermes_results=0)
        out = []
        if source in ('hermes', 'all'):
            out = list(load_tool_results(home, only, floor, big_tokens, read=read['hermes']))
            read['hermes_results'] = len(out)
        if reads_claude(home, only, source, claude_dir):
            from . import claudecode
            out += claudecode.load_tool_results(claudecode.default_dir(claude_dir), floor, big_tokens, read=read['claude'])
        if source == 'all':
            out += load_agent_tool_results(home, only, floor, big_tokens, dirs=dirs, covered=read['agents'])
        return out, read

    if SCAN_TTL <= 0 or since is None:
        return load(since)
    floor = since - since % 60  # as _memo: concurrent callers share one scan and each takes its own window of it
    _scans.ttl = SCAN_TTL
    rows, read = _scans.get_or_compute(('outputs', str(Path(home)), tuple(only) if only is not None else None, floor,
                                        big_tokens, source, str(claude_dir or None), str(dirs or None)), lambda: load(floor))
    keep = [(i < read['hermes_results'], dict(r)) for i, r in enumerate(rows) if (r.get('ts') or 0) >= since]
    return [r for _, r in keep], dict(read, hermes_results=sum(h for h, _ in keep))


def output_coverage(rows, read):
    """Whether the tool output behind these ledger calls was read: ``status`` 'checked', 'partial', 'not_checked' or
    'no_calls', and ``not_checked``, the profiles and agents with a session whose output was not. Where it was not,
    "no finding about tool results" means nothing."""
    sessions = {}
    for r in rows:
        sessions.setdefault(r['profile'], set()).add(r['session_id'])
    missing, some = [], False
    for profile, wanted in sorted(sessions.items()):
        kind = profile.removeprefix('agent:')
        unreadable = 0
        if kind == profile:  # Hermes: one state.db holds every session of the profile
            seen = wanted if profile in read['hermes'] else set()
        elif kind == 'claude-code':
            seen = read['claude']
        else:  # an agent with no reader (SDK, OTLP) has no entry
            got = read['agents'].get(kind) or {}
            seen, unreadable = got.get('read') or set(), got.get('unreadable') or 0
        if wanted - seen or unreadable:
            missing.append(profile)
        some = some or bool(wanted & seen)
    return dict(status='no_calls' if not sessions else 'checked' if not missing else 'partial' if some else 'not_checked',
                not_checked=missing)


def not_checked_text(cov):
    """One sentence for a report whose tool findings may be missing, or ''."""
    if not cov['not_checked']:
        return ''
    how = 'partly checked' if cov['status'] == 'partial' else 'not checked'
    return (f"Tool output {how} ({', '.join(p.removeprefix('agent:') for p in cov['not_checked'])}): repeated reads and large "
            'results may be missing.')


def tool_name(v):
    """A tool name as recorded, or 'unknown' when it is not a plain identifier (file values are untrusted)."""
    return v if type(v) is str and _PLAIN_ID.fullmatch(v) else 'unknown'


class ToolContext:
    """One context window of one session, in file order: its tool results, the model calls after each and compaction
    boundaries. Result text is measured and compared here and never kept."""

    def __init__(self, big_tokens):
        self.big, self.epoch, self.calls, self._rows, self._pending = big_tokens, 0, Counter(), [], []

    def result(self, session, tool, text, ts, path=None, family=None, keep=True):
        """The row (None unless ``keep``), so a caller can set ``skip``: calls counted later that did not follow it."""
        if not keep:
            return None
        row = dict(session=session, tool=tool, chars=len(text), ts=ts, later_calls=0, bounded=False, path=path)
        if family is not None:
            row['family'] = family
        if len(text) // 4 >= self.big:
            ids = set(distinctive(text))
            row['unreferenced'] = None
            if len(ids) >= 3:
                self._pending.append([row, ids, False])
        self._rows.append((row, self.epoch, self.calls[self.epoch]))
        return row

    def later_text(self, text):
        """Assistant text or tool input that came after the results already seen."""
        if not self._pending:
            return
        words = _words(text.replace('\\\\', '/').replace('\\', '/').lower())
        for item in list(self._pending):
            item[2] = True
            if item[1] & words:
                item[0]['unreferenced'] = False
                self._pending.remove(item)

    def call(self):
        self.calls[self.epoch] += 1

    def compact(self):
        self.epoch += 1

    def close(self):
        for row, _, seen in self._pending:
            row['unreferenced'] = True if seen else None
        out = []
        for row, epoch, at in self._rows:
            row['later_calls'] = max(self.calls[epoch] - at - row.pop('skip', 0), 0)
            row['bounded'] = self.epoch > epoch
            out.append(row)
        return out


_ENV = re.compile(r'[A-Za-z_]\w*=\S*$')
_PUNCT = set('();<>|&')
_LOOPS = {'for', 'while', 'until', 'case', 'select', '[', '[['}  # head names a list/condition, not a command: skip to the next separator
_KEYWORDS = {'if', 'then', 'else', 'elif', 'do', 'done', 'fi', 'esac', 'in', '!', '{', '}', 'function'}
_WRAPPERS = {'sudo', 'env', 'nohup', 'command', 'exec', 'time', 'nice'}
_WRAP_VALUE = {'sudo': {'-u', '-g', '-h', '-p', '-C', '-D', '-R', '-T', '-U', '-r', '-t'}, 'env': {'-u', '-C', '-S'}, 'nice': {'-n'}, 'time': {'-f', '-o'}}  # flags that take a separate value
_SHELLS = {'bash', 'sh', 'zsh', 'dash'}
_POWERSHELL = {'powershell', 'pwsh'}
# Only these names are ever reported; any other first word (including a pasted secret) is 'other'.
FAMILIES = frozenset("""
    cce git gh python python3 py pip pip3 uv pytest ruff mypy node npm npx pnpm yarn bun deno tsc cargo rustc go make cmake
    cat ls dir type head tail wc sort uniq tee echo printf pwd mkdir rm cp mv touch chmod rg grep find sed awk jq diff
    curl wget ssh scp rsync tar unzip docker kubectl hermes tokenscope playwright sqlite3 code sleep test xargs which where
    ps kill tasklist taskkill get-content get-childitem select-string set-content powershell pwsh bash sh zsh cmd winget
""".split()) | {'shell loop'}


_CMD_RUN = re.compile(r'/[ck]$', re.I)  # cmd switches: stop scanning at anything else (a separator, a word, a secret)
_CMD_SWITCH = re.compile(r'/(?:[qdsaux]|[ev](?::\w+)?|t:\w+|f:\w+)$', re.I)


def _base(tok):
    name = tok.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


def _is_sep(tok):
    return all(c in _PUNCT for c in tok)


class _Toks:
    """A command's tokens, lexed on demand. `_family` decides from the first few tokens of a command that is often
    hundreds of tokens long (scripts, heredocs), so lexing all of it was most of a tool-result scan."""
    __slots__ = ('_it', '_buf', '_done')

    def __init__(self, tokens):
        self._it, self._buf, self._done = iter(tokens), [], False

    def has(self, i):
        buf = self._buf
        while len(buf) <= i and not self._done:
            t = next(self._it, None)  # a posix shlex yields '' for an empty quoted word and stops at None
            if t is None:
                self._done = True
            else:
                buf.append(t)
        return i < len(buf)

    def __getitem__(self, i):
        if not self.has(i):
            raise IndexError(i)
        return self._buf[i]

    def after(self, i):
        return itertools.takewhile(self.has, itertools.count(i + 1))


def _family(toks, depth, i=0):
    if not isinstance(toks, _Toks):
        toks = _Toks(toks)
    kw = False
    while toks.has(i):
        t = toks[i]
        name = _base(t)
        if _is_sep(t) or _ENV.match(t):
            i += 1
        elif name in ('cd', 'pushd', 'popd') or name in _LOOPS:
            kw = kw or name in _LOOPS
            while toks.has(i) and not _is_sep(toks[i]):
                i += 1
        elif name in _KEYWORDS:
            kw, i = True, i + 1
        elif name in _WRAPPERS:
            i += 1
            while toks.has(i) and (toks[i].startswith('-') or _ENV.match(toks[i])):
                i += 2 if toks[i] in _WRAP_VALUE.get(name, ()) else 1
        elif name == 'cmd' and depth < 2:
            run = next((j for j in toks.after(i) if _CMD_RUN.match(toks[j]) or not _CMD_SWITCH.match(toks[j])), None)
            if run is None or not _CMD_RUN.match(toks[run]):  # no /c or /k before a separator or a non-switch: plain cmd
                return 'cmd'
            if not toks.has(run + 1):
                return 'cmd'
            return command_family(toks[run + 1], depth + 1) if not toks.has(run + 2) else _family(toks, depth + 1, run + 1)
        elif name in _SHELLS | _POWERSHELL and depth < 2:
            flag = ('-command', '-c') if name in _POWERSHELL else None
            run = next((j for j in toks.after(i) if toks[j].lower() in flag) if flag else
                       (j for j in toks.after(i) if toks[j][:1] == '-' and toks[j][1:2] != '-' and 'c' in toks[j]), None)
            if run is not None and toks.has(run + 1):
                return command_family(toks[run + 1], depth + 1)
            return name if name in FAMILIES else 'other'
        else:
            return name if name in FAMILIES else 'other'
    return 'shell loop' if kw else 'other'


def command_family(command, depth=0):
    """Family of a shell command from a fixed allow-list (FAMILIES); every other first word is 'other', so a secret
    pasted as a command can never become a label. Skips separators (&& || ; |), `cd X`, VAR=val, shell keywords and
    sudo/env/nohup wrappers, unwraps `bash -c '...'` / `powershell -Command '...'`; a loop with no command is
    'shell loop'. Only the family is ever returned or stored; the raw text of up to 2,048 recent commands (each at most
    4,000 characters) sits in an in-process LRU for the life of the process, so do not call this from a long-running
    server without `_family_of.cache_clear()`."""
    if not isinstance(command, str):
        return 'other'
    return _family_of(command, depth) if len(command) <= _MEMO_MAX_LEN else _lex_family(command, depth)


_MEMO_MAX_LEN = 4000  # longer commands are rare and one-off; caching them would only pin memory
_PLAIN_ID = re.compile(r'[A-Za-z0-9_.:-]{1,200}')  # tool-call ids as providers issue them (call_..., toolu_...)


def _sqlite_order(v):
    """Sort key matching SQLite's ORDER BY across storage classes: NULL < numbers < text < blobs."""
    if v is None:
        return (0,)
    if isinstance(v, (int, float)):
        return (1, v)
    if isinstance(v, str):
        return (2, v.encode('utf-8', 'surrogatepass'))  # BINARY collation compares UTF-8 bytes
    return (3, bytes(v))


# With escape='' the lexer below can fail in one way only: input ending inside a quote ("No closing quotation").
# Outside quotes '#' always comments out the rest of its line (shlex checks commenters before every other class, in
# every unquoted state) and a quote always opens a quoted run that ends at the same quote character. So this scan
# predicts the error exactly, and the tokens can then be produced lazily instead of all up front.
_QUOTING = re.compile(r"""#[^\n]*|'[^']*'|"[^"]*"|(['"])""")


def _unclosed_quote(command):
    return any(m.group(1) for m in _QUOTING.finditer(command))


def _lex_family(command, depth):
    if _unclosed_quote(command):  # shlex would raise ValueError somewhere in the command: never a family
        return 'other'
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.escape = ''  # keep Windows backslashes
    lex.wordchars += r':\$%@,+'  # drive letters, paths, $VARs
    try:
        return _family(_Toks(lex), depth)
    except ValueError:  # not expected after the check above; kept so a lexer surprise is 'other', never a crash
        return 'other'


# the same command text recurs (agents re-run `git status`, `pytest`...); a result is a pure function of (text, depth)
_family_of = functools.lru_cache(maxsize=2048)(_lex_family)


_PATHISH = re.compile(r'\b[\w-]{1,60}\.[A-Za-z]{1,6}\b')   # file-name-like tokens (basenames only)
_IDISH = re.compile(r'\b(?=[\w-]{0,80}\d)[\w-]{10,80}\b')  # id-like: long, has a digit (bounded: no backtracking blowup)


def distinctive(text, cap=5000):
    """Up to `cap` lower-cased file names / id-like tokens in text (used in-process only, never output)."""
    # Neither pattern can match across a newline, so scanning each distinct line once finds exactly the same tokens;
    # repeated lines (logs, listings, retried output) are then scanned once instead of every time.
    lines = set(text[:400_000].split('\n'))
    found = {t.lower() for rx in (_PATHISH, _IDISH) for line in lines for t in rx.findall(line) if len(t) >= 6}
    return sorted(found, key=lambda t: (-len(t), t))[:cap]  # ties by name: the same tokens survive the cap every run


_WORD = re.compile(r'[\w-]+(?:\.[\w-]+)*')


def _words(text):
    return set(_WORD.findall(text))


def _unreferenced(content, later_words):
    """True/False/None. None = no distinctive identifiers, so no judgement (conservative). Whole-token match:
    'a.py' does not match 'data.py'."""
    ids = distinctive(content or '')
    if len(ids) < 3:
        return None
    return not any(i in later_words for i in ids)


def _session_ts_index(db):
    """True when messages has a full (not partial) index led by (session_id, timestamp): Hermes creates
    idx_messages_session on it. Read from the schema, never created: a Hermes database is never modified."""
    for name, partial in db.execute("SELECT name, partial FROM pragma_index_list('messages')"):
        if not partial and [r[0] for r in db.execute(
                'SELECT name FROM pragma_index_info(?) ORDER BY seqno', (name,))][:2] == ['session_id', 'timestamp']:
            return True
    return False


# Distinct session ids in index order by skip-scan (one index seek per session, not a pass over every message), each
# kept when it has a message at or after ?1. The NULL session (legacy rows) is checked separately and comes first,
# as it does in `ORDER BY session_id`.
_SESSIONS_SINCE = """
WITH RECURSIVE s(id) AS (
    SELECT (SELECT min(session_id) FROM messages)
    UNION ALL
    SELECT (SELECT min(session_id) FROM messages WHERE session_id > s.id) FROM s WHERE s.id IS NOT NULL)
SELECT id FROM s WHERE id IS NOT NULL AND EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id AND m.timestamp >= ?1)
"""


def _sessions_since(db, since):
    """Session ids with at least one message at or after `since`, in `ORDER BY session_id` order. Cost: one index
    seek per session in the database plus one per session kept (needs `_session_ts_index`)."""
    null = db.execute('SELECT 1 FROM messages WHERE session_id IS NULL AND timestamp >= ? LIMIT 1', (since,)).fetchone()
    return ([None] if null else []) + [r[0] for r in db.execute(_SESSIONS_SINCE, (since,))]


def _load_tool_results(home, only=None, since=None, big_tokens=20_000, read=None, *, strict=False, sessions=None):
    """One dict per tool result: session, tool, chars, ts, later_calls (assistant turns after it, stopping at a
    detected compression summary), bounded (such a boundary exists), path (read_file basename), unreferenced
    (heuristic, results >= big_tokens only: no later assistant text/tool args shares a distinctive identifier).
    Content is measured/compared in-process, never returned. `read`, a set, receives the profiles whose state.db was read
    in full: a missing or damaged one is skipped, and its results are then unknown, not none. `sessions`: only these."""
    out, among = [], [] if sessions is None else sorted(sessions)
    mine = '' if sessions is None else f" AND session_id IN ({', '.join('?' * len(among))})"
    for profile, db in _each_state(home, only, strict=strict):
        try:
            cols = {r[1] for r in db.execute('PRAGMA table_info(messages)')}
            flag = '_compressed_summary' if '_compressed_summary' in cols else '0'
            act = 'active = 1' if 'active' in cols else '1 = 1'  # older schemas have no active column
            # length() reads a row's overflow pages: only results need it (assistant/boundary sizes are unused)
            pick = (f"role, tool_name, tool_call_id, CASE WHEN role = 'tool' THEN length(content) END, timestamp, id, {flag} "
                    f"FROM messages WHERE {act} AND (role IN ('tool','assistant') OR {flag} = 1)")
            # Scoped (Hermes's idx_messages_session present, a window given): only sessions with a message inside the
            # window are read, and only their rows inside it. A result outside the window is never reported and every
            # row a reported result needs (the assistant turns and compression boundaries AFTER it) is at or after its
            # own timestamp, so the rows before `since` cannot change any output: v0.8 read and sorted all of history
            # here, which made every page load cost O(state.db size) whatever the date range (199 s at 1M calls).
            # since > 0: a NULL timestamp counts as 0 below, so it is inside a window only when since <= 0, and SQL's
            # `timestamp >= ?` would drop it. For since > 0 NULL rows sort first in a session and are never "after".
            scoped = since is not None and since > 0 and _session_ts_index(db)
            seq = {}
            if scoped:
                one = f'SELECT {pick} AND session_id IS ? AND timestamp >= ? ORDER BY timestamp, id'
                for sid in _sessions_since(db, since) if sessions is None else among:
                    items = [('boundary' if summ else role, name, cid, n or 0, ts, mid)
                             for role, name, cid, n, ts, mid, summ in db.execute(one, (sid, since))]
                    if items:
                        seq[sid] = items
            else:
                for sid, role, name, cid, n, ts, mid, summ in db.execute(
                        f'SELECT session_id, {pick}{mine} ORDER BY session_id, timestamp, id', among):
                    seq.setdefault(sid, []).append(('boundary' if summ else role, name, cid, n or 0, ts, mid))
            big = {sid for sid, items in seq.items() if any(r == 'tool' and n // 4 >= big_tokens for r, _, _, n, *_ in items)}
            # Only sessions with a result inside the window produce rows, so only their assistant rows are fetched
            # (v0.8.1 fetched every assistant row in history: ~1 s per state.db whatever the window).
            live = set(seq) if since is None else {
                sid for sid, items in seq.items() if any(r == 'tool' and name and (ts or 0) >= since for r, name, _, _, ts, _ in items)}
            # Without Hermes's session index (older state.db): ONE ordered walk over the assistant rows, since a query
            # per session would rescan the whole table each time. With it, `scoped` queries each live session instead. The sorter only carries (session_id, id, active); each row's text is then
            # fetched by primary key, and `content` only for sessions that have a big result, so no message text sits in
            # SQLite's sort buffer or temp files and only ONE session's word sets are held in memory.
            args, fams = {}, {}  # (session, tool_call id) -> path (read_file) / command family (terminal)
            # Same, by call id alone: fallback when a result's call sits in another session. Values are
            # (session, row id, value): the LAST definition in (session_id, id) order wins, whichever pass found it.
            args_any, fams_any = {}, {}
            fix = []  # (row, tool_call_id): path/family are filled once every session was read
            built = {}  # session -> its result rows; emitted in session order after all DB work succeeded

            def build(sid, items, atext):
                # One backward pass per session (was a slice + scan per tool result, quadratic): assistant turns after
                # each result up to the next compression boundary, and the 'unreferenced' words accumulated newest first.
                rows, later_n, cut, later, seen = [], 0, False, set(), False
                for k in range(len(items) - 1, -1, -1):
                    role, name, cid, n, ts, mid = items[k]
                    if role == 'boundary':
                        later_n, cut = 0, True
                    elif role == 'assistant':
                        later_n += 1
                        later |= atext.get(mid, set())
                        seen = True
                    elif role == 'tool' and name and not (since is not None and (ts or 0) < since):
                        row = dict(session=sid, profile=profile, tool=tool_name(name), chars=n, ts=ts, later_calls=later_n, bounded=cut, path=None)
                        if name == 'terminal':
                            row['family'] = 'other'
                        fix.append((row, cid))
                        if n // 4 >= big_tokens:
                            content = db.execute('SELECT content FROM messages WHERE id=?', (mid,)).fetchone()[0]
                            row['unreferenced'] = _unreferenced(content, later) if seen else None
                        rows.append(row)
                rows.reverse()
                built[sid] = rows

            def last(m, key, at, value):  # keep the definition v0.8.1's `ORDER BY session_id, id` walk saw last
                if key not in m or m[key][0] <= at:
                    m[key] = (at, value)

            def calls(sid, mid, tc, live_session=True):
                at = (_sqlite_order(sid), _sqlite_order(mid))
                try:
                    for call in json.loads(tc):
                        fn = call.get('function') or {}
                        keys = list(filter(None, (call.get('id'), call.get('call_id'))))
                        if fn.get('name') == 'terminal':
                            a = fn.get('arguments')
                            a = json.loads(a or '{}') if isinstance(a, str) else a
                            fam = (a or {}).get('command') if isinstance(a, dict) else None  # classified lazily below
                            for key in keys:
                                if live_session:
                                    fams[sid, key] = fam
                                last(fams_any, key, at, fam)
                        if fn.get('name') == 'read_file':
                            path = (json.loads(fn.get('arguments') or '{}') or {}).get('path')
                            if isinstance(path, str):
                                for key in keys:
                                    if live_session:
                                        args[sid, key] = path.replace('\\', '/')
                                    last(args_any, key, at, path.replace('\\', '/'))
                except (ValueError, TypeError, AttributeError, RecursionError):  # a model may nest its arguments as deep as it likes
                    return

            def assistant_groups():
                """(session, [(id, active, in window, content or None, tool_calls)]) for every live session, in
                session order. `content` is read only for sessions with a big result and, when scoped, only for rows
                inside the window (the only ones that can follow a reported result)."""
                if scoped:
                    for sid in seq:
                        if sid in live:
                            text = 'CASE WHEN timestamp >= ?2 THEN content END' if sid in big else 'NULL'
                            yield sid, db.execute(  # a session_id index: no other session read (ORDER BY id is a sort
                                # of this session's rows unless idx_messages_session_id(session_id, id) also exists)
                                f"SELECT id, {act}, timestamp >= ?2, {text}, tool_calls FROM messages "
                                "WHERE session_id IS ?1 AND role = 'assistant' ORDER BY id", (sid, since)).fetchall()
                    return
                fetch_all = 'SELECT content, tool_calls FROM messages WHERE id=?'
                fetch_calls = 'SELECT NULL, tool_calls FROM messages WHERE id=?'
                for sid, group in itertools.groupby(
                        db.execute(f"SELECT session_id, id, {act} FROM messages WHERE role='assistant'{mine} ORDER BY session_id, id", among),
                        key=lambda r: r[0]):
                    if sid in live:
                        yield sid, ((mid, active, True, *db.execute(fetch_all if sid in big else fetch_calls, (mid,)).fetchone())
                                    for _, mid, active in group)

            for sid, group in assistant_groups():
                atext = {}
                for mid, active, inwin, c, tc in group:
                    if sid in big and active and inwin:  # an inactive row's text never counts as "later"; its calls still resolve results
                        atext[mid] = _words(((c or '') + ' ' + (tc or '')).replace('\\\\', '/').replace('\\', '/').lower())
                    if tc is not None:
                        calls(sid, mid, tc)
                if sid in seq:
                    build(sid, seq[sid], atext)
            for sid in live:  # live sessions with no assistant row (tool-only): nothing to look up
                if sid not in built:
                    build(sid, seq[sid], {})
            # A result whose own session does not define its call resolves by call id across ALL sessions. The sessions
            # the window skipped are read once (tool_calls only, streamed, unsorted) and only for such call ids.
            # Only fields a report reads count: `path` of read-tool results (attrib, optimise) and `family` of terminal
            # results. Other rows keep v0.8.1's own-session-then-any lookup over whatever this scan saw.
            orphans = {cid for row, cid in fix if cid and (
                (row['tool'] in READ_TOOLS and (row['session'], cid) not in args)
                or ('family' in row and (row['session'], cid) not in fams))}
            if orphans:
                # Plain ids (the provider alphabet) appear verbatim in the JSON text, so a regex skips the json.loads of
                # rows that cannot match. Any other id (escaped, non-str) disables the shortcut: every row is parsed.
                plain = len(orphans) <= 512 and all(isinstance(o, str) and _PLAIN_ID.fullmatch(o) for o in orphans)
                needle = re.compile('|'.join(map(re.escape, sorted(orphans)))).search if plain else None
                for sid, mid, tc in db.execute("SELECT session_id, id, tool_calls FROM messages "
                                               "WHERE role='assistant' AND tool_calls IS NOT NULL"):
                    if sid in live or (needle is not None and isinstance(tc, str) and not needle(tc)):
                        continue
                    calls(sid, mid, tc, live_session=False)
            # Only commands a reported result points at are classified (shlex was ~70% of this scan when every terminal
            # call in history was); the memo lives for this scan only, so no command text outlives it.
            memo = {}

            def family(cmd):
                if cmd not in memo:
                    memo[cmd] = command_family(cmd) if not isinstance(cmd, str) or len(cmd) > _MEMO_MAX_LEN else _lex_family(cmd, 0)
                return memo[cmd]
            for row, cid in fix:
                key = row['session'], cid
                row['path'] = args[key] if key in args else (args_any[cid][1] if cid in args_any else None)
                if 'family' in row:
                    row['family'] = family(fams[key]) if key in fams else (family(fams_any[cid][1]) if cid in fams_any else 'other')
            for sid in seq:
                out.extend(built.get(sid, ()))
            if read is not None:
                read.add(profile)
        except sqlite3.Error:
            if strict:
                raise
            continue
    return out


# ---- short-lived scan cache (opt-in) -------------------------------------------------------------------------
# The dashboard fires several routes at once and each used to re-read the same ledgers and state.db (about 3 s per
# tool-result scan, and the scans fight for the GIL, so seven routes took 26 s instead of 4). With SCAN_TTL > 0 an
# identical scan within the TTL is shared, and a second caller waits for the first instead of repeating it.
# A CLI process runs once, so the default (0) caches nothing. Callers get copies, never the cached rows.
# Bounded twice: at most SCAN_MAX_ENTRIES scans and SCAN_MAX_CELLS row x column cells in total (about 68 bytes per
# cell measured on CPython 3.14, so ~136 MB at worst); a scan bigger than the whole budget is used once, never kept.
# The dashboard drops every scan 5 s after its last route finishes (scan_cache_clear), so an idle page holds none.
SCAN_TTL = 0
SCAN_MAX_ENTRIES = 8
SCAN_MAX_CELLS = 2_000_000
_scans = TTLCache(ttl=0, max_entries=SCAN_MAX_ENTRIES, max_weight=SCAN_MAX_CELLS,
                  weigh=lambda v: sum(len(r) for r in (v[0] if type(v) is tuple else v)), name='scans')  # tuple: load_outputs
# Under those scans, what one transcript said, kept by its size and time of writing: routes with other windows, and the
# next range that is chosen, do not read it again, and a file that changed is. Same lifetime; 200,000 tool results at most
# (about 100 MB), a result of one file that is heavier is used once.
_files = TTLCache(ttl=0, max_entries=50_000, max_weight=200_000, weigh=lambda v: len(v[0]) + 1 if type(v) is tuple else 1,
                  name='files')


def scan_cache_clear():
    """Drop every shared scan (a running one finishes for those who wait for it and is not kept)."""
    _scans.clear()
    _files.clear()


def scan_cache_stats():
    """Counters only (no keys, no rows); ``weight`` is in row x column cells."""
    return _scans.stats()


def file_cache():
    """The per-file cache while scans are shared (SCAN_TTL), else None: a command that runs once keeps nothing."""
    if SCAN_TTL <= 0:
        return None
    _files.ttl = SCAN_TTL
    return _files


def file_state(path):
    """What tells that a file is as it was: taken before reading it, so a write during the read is seen next time."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return str(path), st.st_size, st.st_mtime_ns, st.st_ino


def _memo(kind, home, only, since, extra, load, ts_key):
    """Rows of ``load(home, only, floor)`` shared for SCAN_TTL seconds. ``floor`` is ``since`` rounded down to the
    minute so concurrent callers (whose ``since`` differ by milliseconds) share one scan; each caller then gets
    exactly its own window by filtering on ``ts_key``."""
    if SCAN_TTL <= 0 or since is None:
        return load(home, only, since)
    floor = since - since % 60
    key = (kind, str(Path(home)), tuple(only) if only is not None else None, floor, extra)
    _scans.ttl = SCAN_TTL
    rows = _scans.get_or_compute(key, lambda: load(home, only, floor))
    return [dict(r) for r in rows if (r.get(ts_key) or 0) >= since]


def load_requests(home, only=None, since=None, columns=None, attempts=False):
    """Successful responses only: for reports about answers (latency, prompt sizes, cache behaviour). Anything that totals
    what was consumed must use ``load_attempts``. Shared across concurrent callers when SCAN_TTL > 0."""
    if columns is not None and not (isinstance(columns, (tuple, list)) and columns):
        return _load_requests(home, only, since, columns, attempts)  # malformed: let the loader reject it, uncached
    return _memo('attempts' if attempts else 'requests', home, only, since, tuple(columns) if columns else None,
                 lambda h, o, f: _load_requests(h, o, f, columns, attempts), 'started_at')


def load_attempts(home, only=None, since=None, columns=None):
    """Every request attempt whatever its outcome: a failed or handed-off call may have consumed tokens, so a total that
    leaves it out is not a total. Its usage is usually unknown (None), never 0."""
    return load_requests(home, only, since, columns, attempts=True)


def load_tool_results(home, only=None, since=None, big_tokens=20_000, read=None, *, strict=False, sessions=None):
    """See ``_load_tool_results``; shared across concurrent callers when SCAN_TTL > 0, unless `read` or some `sessions` are asked for.
    Strict evidence capture bypasses cached fail-soft scans and propagates read failures."""
    if read is not None or strict or sessions is not None:
        return _load_tool_results(home, only, since, big_tokens, read, strict=strict, sessions=sessions)
    return _memo('results', home, only, since, big_tokens, lambda h, o, f: _load_tool_results(h, o, f, big_tokens), 'ts')


def load_config(home):
    """Optional read-only <home>/tokenscope/limits.json: {"routes": {route: {"5h": n, "week": n}},
    "multipliers": {model-substring: x}}. Missing/invalid => {} (limits stay 'unknown', never guessed)."""
    try:
        cfg = json.loads((Path(home) / 'tokenscope' / 'limits.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(cfg, dict):
        return {}
    # wrongly typed entries are dropped, so their limit stays 'unknown'
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
    mult, routes = cfg.get('multipliers'), cfg.get('routes')
    return {'multipliers': {k: v for k, v in mult.items() if num(v)} if isinstance(mult, dict) else {},
            'routes': ({r: {k: v for k, v in lim.items() if num(v) and v != float('inf')} for r, lim in routes.items() if isinstance(lim, dict)}
                       if isinstance(routes, dict) else {})}
