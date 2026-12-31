"""`tokenscope outcomes`: join pass/fail results from an existing runner to weighted cost. Association, not proof;
weighted units are a proxy, not money."""

import contextlib
import datetime
import json
import math
import os
import random
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from operator import itemgetter
from pathlib import Path
from xml.parsers import expat
from collections import Counter, defaultdict

from . import attrib, claims, core, export, sources
from .core import identifier
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .measure import UNBOUNDED, answered, figure, from_transcript, model_of, public, span_text, usage_known

Z95 = 1.959963984540054
UNDEFINED = 'undefined: 0 joined successes'
MIN_RELIABLE_N = 30  # rule of thumb for "enough joined tasks", not a statistical test
MIXED_SHARE = 0.8  # a task belongs to a model/profile only if it carries at least this share of its weighted units
MAYBE = 'maybe'  # 'covered' of a task that may have begun before its profile's first row
RESUMED_S = 30 * 86400  # how long a session of unrecorded start may have been silent before its first call in the ledger; fixed too
EARLY_S = 3600  # how close to that row a session of unrecorded start must appear for that; fixed, never read from the data
DAMAGED = 'the outcome store is damaged'
UNDECIDED = 'unknown usage'  # which model/profile that is depends on calls that did not report their usage
KINDS = ('test', 'exit', 'review', 'user', 'eval')
MAX_LABELS = 16
MAX_LISTED = 10  # tasks without a known cost named in the text output
MAX_BYTES = 64 * 1024 * 1024  # larger store / result files are refused
CLOCK_SLACK = 300  # seconds a recorded_at may lie in the future before --since refuses it
LOCK_WAIT = 10.0
IGNORABLE = ('score', 'kind', 'labels', 'recorded_at')
STORE = ('tokenscope', 'outcomes.jsonl')
_DTD = re.compile(r'<!\s*(DOCTYPE|ENTITY)', re.I)
_ENCODING = re.compile(r'^\s*<\?xml[^>]*?encoding\s*=\s*["\']([^"\']+)', re.I)


# Hermes' approval bypass. Commands TokenScope runs for the user (`outcome run`, `eval run`, `compress-experiment
# run`) must not inherit YOLO mode from an agent that launched TokenScope, so a Hermes they start still asks for
# approval (catalog rule 12). Session markers (cron, gateway, interactive) are kept: removing them could make a
# child Hermes wait for a person who is not there.
NO_INHERIT = frozenset({'HERMES_YOLO_MODE'})


def child_env():
    """os.environ for a command TokenScope starts, without the approval-bypass variables in NO_INHERIT."""
    return {k: v for k, v in os.environ.items() if k.upper() not in NO_INHERIT}


BAD_PROFILE = 'profile must be an identifier: default, a Hermes profile or agent:NAME, as reports name it'


class InputError(ValueError):
    pass


class NoOutcomes(InputError):
    """No outcome store, or no outcomes in the window: nothing recorded yet, not a malformed input. `damaged`: see load_store."""
    damaged = None


class StoreError(OSError):
    """The store directory or lock cannot be used (exit 3, never 'id already recorded')."""


def _is_windows():
    return os.name == 'nt'


def _ts(v):
    """Epoch seconds from a number, numeric string or ISO-8601 (naive = local time, like `experiment`)."""
    if isinstance(v, bool) or v is None:
        raise ValueError('bad time')
    if isinstance(v, (int, float)):
        t = float(v)
    else:
        try:
            t = float(v)
        except (TypeError, ValueError):
            try:
                t = datetime.datetime.fromisoformat(str(v).strip().replace('Z', '+00:00')).timestamp()
            except (OSError, OverflowError):  # before 1970 or past year 9999 on Windows
                raise ValueError('bad time') from None
    if not math.isfinite(t):
        raise ValueError('bad time')
    return t


def _score(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1:
        raise ValueError('score must be a finite number in [0, 1]')
    return float(v)


def _kind(v):
    if v not in KINDS:
        raise ValueError('kind must be one of ' + '|'.join(KINDS))
    return v


def _labelset(v):
    if not isinstance(v, dict) or len(v) > MAX_LABELS:
        raise ValueError(f'labels must be an object of at most {MAX_LABELS} string pairs')
    if any(not identifier(k) or not identifier(x) for k, x in v.items()):
        raise ValueError('label keys and values must be identifiers (letters, digits, _.:/@+-; no free text)')
    return dict(v)


_FIELDS = dict(score=_score, kind=_kind, labels=_labelset, recorded_at=_ts)


def _extras(score=None, kind=None, labels=None):
    """Validated (score, kind, labels) for the store; ValueError says why not."""
    return tuple(None if v is None else _FIELDS[n](v) for n, v in (('score', score), ('kind', kind), ('labels', labels)))


def _task(id_, passed, sid=None, start=None, end=None, score=None, kind=None, labels=None, profile=None):
    sid = sid if isinstance(sid, str) and sid else None
    # any `profile` beside a session id limits the join, also one that cannot be a name: that finds nothing, never another's calls
    t = dict(id=id_, passed=passed, session_id=sid, profile=None if sid is None or profile is None else str(profile), start=None, end=None,
             score=score, kind=kind, labels=labels, score_out_of_range=False, ignored=[])
    if start is not None and end is not None:
        try:
            t['start'], t['end'] = _ts(start), _ts(end)
        except ValueError:
            t['start'] = t['end'] = None
        if t['start'] is not None and t['end'] < t['start']:
            t['start'] = t['end'] = None
    return t


def _loads(text):
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError('JSON nested too deeply') from None


def parse_jsonl(text, strict=False):
    """strict (the store): an invalid score/kind/labels/recorded_at is an error. Otherwise (a runner's --results file)
    it is left unset and counted in the task's `ignored`."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            o = _loads(line)
        except ValueError:
            raise InputError(f'line {n}: invalid JSON') from None
        if not isinstance(o, dict) or not isinstance(o.get('id'), str) or not isinstance(o.get('passed'), bool):
            raise InputError(f'line {n}: need {{"id": str, "passed": bool}}')
        if ('started_at' in o) != ('ended_at' in o):
            raise InputError(f'line {n}: started_at and ended_at go together')
        try:
            t = _task(o['id'], o['passed'], o.get('session_id'), o.get('started_at'), o.get('ended_at'), profile=o.get('profile'))
            if 'started_at' in o and t['start'] is None:
                raise ValueError
        except ValueError:
            raise InputError(f'line {n}: bad started_at/ended_at') from None
        if strict and o.get('profile') is not None and not identifier(o['profile']):
            raise InputError(f'line {n}: {BAD_PROFILE}')
        t['recorded_at'] = None
        for name, check in _FIELDS.items():
            if name not in o or (o[name] is None and name != 'recorded_at'):
                continue
            try:
                t[name] = check(o[name])
            except ValueError as e:
                if strict:
                    raise InputError(f'line {n}: {e}') from None
                t['ignored'].append(name)
        out.append(t)
    return out


def parse_junit(text):
    if _DTD.search(text):
        raise InputError('XML with a DOCTYPE or ENTITY declaration is rejected')
    enc = _ENCODING.match(text)
    if enc and enc.group(1).lower().replace('_', '-') not in ('utf-8', 'utf8', 'us-ascii', 'ascii'):
        raise InputError(f'XML encoding {enc.group(1)!r} is rejected (use UTF-8)')  # expat honours it; the DTD guard must see the bytes

    def refuse(*_):
        raise InputError('XML with a DOCTYPE or ENTITY declaration is rejected')

    data = text.encode('utf-8')
    guard = expat.ParserCreate()  # expat-level guard: sees the same bytes, with the same encoding handling, as ET
    guard.StartDoctypeDeclHandler = guard.EntityDeclHandler = refuse
    try:
        guard.Parse(data, True)
        root = ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError) as e:
        raise InputError(f'invalid XML: {e}') from None
    out = []
    for tc in root.iter('testcase'):
        kids = {c.tag for c in tc}
        if 'skipped' in kids:
            continue
        sid, profile = (next((p.get('value') for p in tc.iterfind('properties/property') if p.get('name') == name), None)
                        for name in ('hermes_session_id', 'hermes_profile'))
        start = end = None
        try:
            if tc.get('timestamp') and tc.get('time'):
                start = _ts(tc.get('timestamp'))
                end = start + float(tc.get('time'))
        except ValueError:
            start = end = None
        name = tc.get('name') or ''
        out.append(_task(f"{tc.get('classname')}.{name}" if tc.get('classname') else name, not kids & {'failure', 'error'}, sid, start, end,
                         profile=profile))
    return out


def parse_promptfoo(data):
    res = data.get('results') if isinstance(data, dict) else None
    items = res.get('results') if isinstance(res, dict) else res
    if not isinstance(items, list):
        raise InputError('promptfoo JSON: expected results.results[]')
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not isinstance(it.get('success'), bool):
            raise InputError(f'promptfoo result {i}: missing boolean "success"')
        tc = it.get('testCase') if isinstance(it.get('testCase'), dict) else {}
        said = [d for d in (it.get('metadata'), tc.get('metadata'), it.get('vars'), tc.get('vars')) if isinstance(d, dict)]
        sid = next((d['hermes_session_id'] for d in said if isinstance(d.get('hermes_session_id'), str)), None)
        profile = next((d['hermes_profile'] for d in said if d.get('hermes_profile') is not None), None)
        id_ = it.get('id') or it.get('description') or tc.get('description') or f'test-{it.get("testIdx", i)}'
        t = _task(str(id_), it['success'], sid, profile=profile)
        sc = it.get('score')
        if isinstance(sc, (int, float)) and not isinstance(sc, bool):  # promptfoo scores can exceed 1: not clamped
            try:
                t['score'] = _score(sc)
            except ValueError:
                t['score_out_of_range'] = True
        out.append(t)
    return out


def _read_text(path, encoding):
    with open(path, 'rb') as f:  # cap bytes, not characters
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise InputError(f'{path}: larger than {MAX_BYTES >> 20} MiB')
    return data.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')  # as text-mode open() did


def parse_file(path, fmt='auto', strict=False):
    try:
        text = _read_text(path, 'utf-8-sig')
    except InputError:
        raise
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f'{path}: unreadable ({type(e).__name__})') from None
    try:
        if fmt == 'auto':
            head = text.lstrip()[:1]
            data = None
            if head == '<':
                fmt = 'junit'
            else:
                try:
                    data = _loads(text)
                except ValueError:
                    pass
                fmt = 'promptfoo' if isinstance(data, dict) and 'results' in data else 'jsonl'
        if fmt == 'junit':
            return parse_junit(text)
        if fmt == 'promptfoo':
            try:
                return parse_promptfoo(_loads(text))
            except ValueError as e:
                if isinstance(e, InputError):
                    raise
                raise InputError('invalid JSON') from None
        return parse_jsonl(text, strict)
    except RecursionError:
        raise InputError('nested too deeply') from None
    except InputError as e:
        raise InputError(f'{path}: {e}') from None


def load_tasks(paths, fmt='auto'):
    tasks, seen = [], set()
    for p in paths:
        for t in parse_file(p, fmt):
            if t['id'] in seen:
                raise InputError(f'duplicate task id {t["id"]!r}: ids must be unique within a result set')
            seen.add(t['id'])
            tasks.append(t)
    if not tasks:
        raise InputError('no tasks found in ' + ', '.join(map(str, paths)))
    return tasks


def store_path(home):
    return home.joinpath(*STORE)


def _damage(lines, kept, parsed, cut, now):
    """Why the store cannot support a claim, or None. A torn line, or a result without recorded_at, could be any task, an
    expensive rejected one included; so could a result dated in the future that a window leaves out. The store is
    append-only, so a torn line before a result recorded before the window (`cut`) is older than the window."""
    results, torn, undated, future = iter(parsed), 0, 0, 0
    for line, keep in zip(lines, kept):
        if line != keep:
            torn += 1
        elif keep.strip():
            at = next(results)['recorded_at']
            if at is None:
                undated += 1
            elif cut is not None:
                if at < cut:
                    torn = 0
                future += now is not None and at > now + CLOCK_SLACK  # only a --since window drops it
    what = [f'{n} {text}' for n, text in ((torn, 'unreadable (torn) lines'), (undated, 'results without recorded_at'),
                                         (future, 'results recorded in the future')) if n]
    return f"{DAMAGED} ({', '.join(what)}): each could be any task, so no claim is made from it" if what else None


def load_store(home, since_days=None, now=None, window_start=None):
    """(tasks, stats). Duplicate ids (a crash or an older tool) keep the LAST line and are counted. stats['damaged'] (also on
    NoOutcomes) says why no claim may be made from the store; the window it is judged for starts at `window_start`, else
    `since_days` ago."""
    path = store_path(home)
    if not path.is_file():
        raise NoOutcomes(f'no outcome store at {path}; record outcomes with `tokenscope outcome record|run` or pass --results')
    try:
        lines = _read_text(path, 'utf-8-sig').split('\n')  # not splitlines(): U+2028 etc. are not line ends
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f'cannot read {path} ({type(e).__name__})') from None
    # A line that is not JSON at all is a torn write (a crash mid-append): skip and count it, keeping line numbers, so
    # one crash cannot make the store unreadable. A line that parses but breaks the schema is still an error.
    kept = [x if not x.strip() or _is_json(x) else '' for x in lines]
    parsed = parse_jsonl('\n'.join(kept), strict=True)
    tasks = list({t['id']: t for t in parsed}.values())
    stats = dict(duplicates_ignored=len(parsed) - len(tasks), unreadable_lines=sum(1 for a, b in zip(lines, kept) if a != b))
    now = time.time() if now is None else now
    cut = None if since_days is None else now - since_days * 86400
    damaged = _damage(lines, kept, parsed, cut if window_start is None else window_start, None if since_days is None else now)
    if damaged:
        stats['damaged'] = damaged
    if since_days is not None:
        stats['future_recorded_at'] = sum(t['recorded_at'] is not None and t['recorded_at'] > now + CLOCK_SLACK for t in tasks)
        tasks = [t for t in tasks if t['recorded_at'] is not None and cut <= t['recorded_at'] <= now + CLOCK_SLACK]
    if not tasks:
        e = NoOutcomes(f'no outcomes in {path}' + (f' recorded in the last {since_days:g} days' if since_days is not None else '')
                       + (f'; {damaged}' if damaged else ''))
        e.damaged = damaged
        raise e
    return tasks, stats


def _key(r):
    return (r['profile'], r['event_id'])


def shared_ids(rows):
    """Session ids that more than one profile uses. Outcomes and delegation name a session by its bare id, so work under
    such an id cannot be tied to one profile."""
    owners = defaultdict(set)
    for r in rows:
        if r['session_id']:
            owners[r['session_id']].add(r['profile'])
    return {sid for sid, p in owners.items() if len(p) > 1}


def _listed(meta):
    """session id -> {profile: its state.db entry}, for the entries that say which profile they are."""
    out = defaultdict(dict)
    for key, m in meta.items():
        profile, sid = key if isinstance(key, tuple) else (m.get('profile'), key)
        if profile is not None:
            out[sid][profile] = m
    return out


def _parents(sid, profile, meta, listed, owners):
    """The parents `sid` may have, None for none. More than one: the record conflicts. `profile` names the ledger of a call
    under `sid`: its own state.db entry decides. Without one, the entries of the profiles whose ledgers hold calls of `sid`,
    else every entry (a delegated child may be recorded in its parent's state.db only)."""
    entries = listed.get(sid)
    if not entries:
        return {(meta.get(sid) or {}).get('parent')}
    names = [profile] if profile in entries else [p for p in entries if p in owners.get(sid, ())] or entries
    return {entries[p].get('parent') for p in names}


class Kin:
    """Which sessions may belong together, by every parent that any profile's state.db names. It assigns no cost (_tree does):
    it says which outcomes cannot be called independent, so it never drops a parent because calls are missing."""

    def __init__(self, meta):
        self.ups, self.group = defaultdict(set), {}
        for key, m in meta.items():
            if m.get('parent'):
                sid = key[1] if isinstance(key, tuple) else key
                self.ups[sid].add(m['parent'])
                self.tie(sid, m['parent'])

    def top(self, sid):
        """One name for all sessions that may be in one delegation tree with `sid`."""
        while (up := self.group.get(sid, sid)) != sid:
            self.group[sid] = self.group.get(up, up)
            sid = up
        return sid

    def tie(self, a, b):
        self.group[self.top(a)] = self.top(b)

    def above(self, sid):
        """`sid` and every session that may have delegated it, directly or not."""
        seen, todo = set(), [sid]
        while todo:
            sid = todo.pop()
            if sid not in seen:
                seen.add(sid)
                todo += self.ups.get(sid, ())
        return seen


def _unused(m):
    """Was this session opened and never used? Hermes does not count failed calls, so a count of 0 alone does not show it."""
    return m.get('calls') == 0 and m.get('messages') == 0


def _tree(rows, meta, multipliers=None, elsewhere=None, wanted=None):
    """(session -> [(row key, weighted units or None when usage is unknown)] of that session plus every delegated
    descendant, the sessions the ledger may cover only in part). The first follows the parents as attrib.tree_ids does, inverted: only sessions
    with at least one ledger row below them appear, and rows under an id that several ledgers use have an unknown weight, as
    they may belong to someone else's work. The second: recorded sessions without a ledger row (unless
    they were never used), those that may be a parent of calls whose parent is in conflict, and every session above one. A
    session that nobody delegated logs in its own profile, so another profile's calls under its id are not its calls. With
    `wanted`, only those sessions are in the first: a store names a few, and weighing every call of a ledger for them takes long."""
    own, owners = defaultdict(list), defaultdict(set)
    for r in rows:
        if r['session_id']:
            own[r['profile'], r['session_id']].append(r)
            owners[r['session_id']].add(r['profile'])
    for sid, names in (elsewhere or {}).items():  # profiles whose calls under the id were deleted
        owners[sid] |= names
    listed, tree, doubt = _listed(meta), defaultdict(list), set()
    for (profile, sid), calls in own.items():
        shared, seen = len(owners[sid]) > 1, set()
        while sid is not None and sid not in seen:
            seen.add(sid)
            up = _parents(sid, profile, meta, listed, owners)
            sid, profile = next(iter(up)) if len(up) == 1 else None, None
            if len(up) > 1:  # not added to any of them: each may or may not have used this
                doubt |= up - {None}
        if seen := seen if wanted is None else seen & wanted:
            items = [(_key(r), None if shared else attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in calls]
            for sid in seen:
                tree[sid] += items
    todo = [(sid, None) for sid in doubt]
    for sid, m in meta.items():
        if not isinstance(sid, tuple):
            names, have = listed.get(sid) or {}, owners.get(sid, ())
            if len(names) > 1:  # each profile's own session needs calls in its own ledger
                todo += [(sid, p) for p, x in names.items() if p not in have and not _unused(x)]
            elif not _unused(m) and (not have or any(p not in have and not x.get('parent') for p, x in names.items())):
                todo.append((sid, None))
    missing, seen = set(), set()
    while todo:
        sid, profile = todo.pop()
        if (sid, profile) not in seen:
            seen.add((sid, profile))
            missing.add(sid)
            todo += [(up, None) for up in _parents(sid, profile, meta, listed, owners) if up is not None]
    return tree, missing


class _Named:
    """The delegation trees by (profile, session id), for outcomes that say whose session they mean. `tree` and `missing` are those of
    _tree, with sessions kept apart that share an id. A parent is the session of the state.db that names it, or, when that has no
    such session, of the only profile that does. A child that one state.db lists and another ledger holds is one session."""

    def __init__(self, rows, meta, multipliers, deleted):
        self.listed, own, owners = _listed(meta), defaultdict(list), defaultdict(set)
        for r in rows:
            if r['session_id']:
                own[r['profile'], r['session_id']].append(r)
                owners[r['session_id']].add(r['profile'])
        self.owners, self.deleted, self.alias = owners, deleted, {}
        for sid, entries in self.listed.items():
            holders = [p for p in owners.get(sid, ()) if p not in entries]
            children = [p for p, m in entries.items() if m.get('parent') and p not in owners.get(sid, ())]
            if len(holders) == len(children) == 1:
                self.alias[holders[0], sid] = children[0], sid
        self.tree, doubt, self.held = defaultdict(list), set(), {self.name(k) for k in own}
        for key, calls in own.items():
            items, seen, key = [(_key(r), attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in calls], set(), self.name(key)
            while key is not None and key not in seen:
                seen.add(key)
                self.tree[key] += items
                ups = self.parents(key)
                key = next(iter(ups)) if len(ups) == 1 else None
                if len(ups) > 1:
                    doubt |= ups
        todo = [*doubt, *((p, sid) for sid, entries in self.listed.items() for p, m in entries.items()
                          if (p, sid) not in self.held and not _unused(m))]
        self.missing = set()
        while todo:
            key = todo.pop()
            if key not in self.missing:
                self.missing.add(key)
                todo += self.parents(key)

    def name(self, key):
        return self.alias.get(key, key)

    def parents(self, key):
        """The sessions that may have delegated this one: none, one, or several when it cannot be told."""
        profile, sid = key
        up = (self.listed.get(sid, {}).get(profile) or {}).get('parent')
        if not up:
            return set()
        have = {*self.owners.get(up, ()), *self.listed.get(up, ()), *self.deleted.owners(up)}
        return {self.name((p, up)) for p in ({profile} if profile in have or not have else have)}


def _attach(t, items):
    """Cost of a task from its rows: unknown rows are never 0. No known row -> no cost ('usage not reported'), but the task
    keeps its link and stays in every report."""
    known = {k: w for k, w in items if w is not None}
    if not known:
        t['unjoined'] = 'usage not reported'
        t['usage_unknown'] = True
        return
    t.update(cost=sum(known.values()), rowweights=known, unknown_rows=len(items) - len(known))


def _recorded(meta, key, field):
    """A field of the session (profile, id) as that profile recorded it, else None: never another profile's."""
    m = meta.get(key) or meta.get(key[1]) or {}
    return m.get(field) if m.get('profile', key[0]) == key[0] else None


def _started(meta, key):
    return _recorded(meta, key, 'started')


def count_main(rows):
    """(profile, session id) -> its answered main calls in the ledger: what Hermes counts in `calls`."""
    return Counter((r['profile'], r['session_id']) for r in rows
                   if r['session_id'] and r.get('kind') != 'auxiliary' and r.get('outcome', 'success') == 'success')


def calls_missing(meta, key, have):
    """Does the ledger lack main calls of the session (profile, id), of which it has `have`? None when Hermes did not count
    them. 0 is the column's default, so it says nothing either."""
    n = _recorded(meta, key, 'calls')
    return have < n if n else None


def kept_from(home, now):
    """{profile: the time before which its rows may have been pruned}, for lost_calls. Each ledger stores how long it keeps them,
    and whether a study keeps them all."""
    from . import history

    out = {}
    for name, folder in sources.profile_dirs(Path(home)):
        with contextlib.suppress(OSError, sqlite3.Error), core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is not None:
                out[name] = float('-inf') if core.study_mode(db) else history.kept_from(db, now)
    return out


class Deleted:
    """Which sessions lost calls that TokenScope deleted, or could not keep, from what the ledgers noted (core.note_deleted)."""

    def __init__(self, ledgers=None):
        self.ledgers = ledgers or {}  # {profile: ({session hash: (first, last, how)}, the time up to which others went without a note)}
        self._hash = {}

    @classmethod
    def load(cls, home):
        out = {}
        for name, folder in sources.profile_dirs(Path(home)):
            with contextlib.suppress(OSError, sqlite3.Error), core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is not None:
                    found = core.deleted_sessions(db)
                    if found[0] or found[1]:
                        out[name] = found
        return cls(out)

    def of(self, profile, sid):
        """(first, last start time of the deleted calls of that session, how they were recorded), None without a note."""
        noted = self.ledgers.get(profile, ((), 0))[0]
        if not noted:
            return None
        if sid not in self._hash:
            self._hash[sid] = core.digest(sid)
        return noted.get(self._hash[sid])

    def owners(self, sid):
        return {p for p in self.ledgers if self.of(p, sid)}

    def maybe(self, profile, start, seen):
        """May calls have gone without a note from a session that began at `start` (None: not recorded) and has its first call at
        `seen`? Without a start only if that is within RESUMED_S of the last of them: a longer silence is taken for a new session."""
        until = self.ledgers.get(profile, ((), 0))[1]
        return bool(until) and (start <= until if start is not None else seen - until <= RESUMED_S)

    def nameless(self):
        """When the last deleted call that named no session was made, in any ledger."""
        return max((noted[''][1] for noted, _ in self.ledgers.values() if '' in noted), default=-UNBOUNDED)


def lost_calls(rows, meta, profiles=None, now=None, named=None, kept=None):
    """{(profile, id): how many main calls that Hermes counted are nowhere in `rows` (every profile's)}. Not those of a session
    without any row that began before its profile's first row: the record had not begun. With `now`, nor those of a session that
    began before that row and longer ago than rows are kept (`kept`: kept_from(); a profile
    that is not in it goes by the settings of this process): they were pruned. `profiles`: only sessions that may be theirs.
    A profile without any row may never have been recorded (not_recorded), so its sessions count only when a claim is about
    it: `named` (default: `profiles`). Only a delegated child may have been logged by another profile than the one that lists
    it; calls under the id of any other session are not that session's. So a child without a call in any ledger counts always,
    from the first row on that a hook wrote in any profile: imported transcripts keep their old dates."""
    named = set(named or profiles or ())
    made, starts, elsewhere, pruned = count_main(rows), {}, defaultdict(list), float('-inf')
    if now is not None and not core.study_mode():
        try:
            pruned = now - core.retention_window()
        except ValueError:  # an invalid setting: how long rows are kept is unknown
            kept = None
    else:
        kept = None
    for r in rows:
        starts[r['profile']] = min(starts.get(r['profile'], float('inf')), r['started_at'] or 0)
    for (p, sid), n in made.items():
        if _recorded(meta, (p, sid), 'profile') is None:  # logged by a profile that did not record the session
            elsewhere[sid].append((p, n))
    lost, begun = {}, min((r['started_at'] or 0 for r in rows if not from_transcript(r.get('event_id'))), default=None)
    for key, m in meta.items():
        p, sid = key if isinstance(key, tuple) else (m.get('profile'), key)
        if p is None or not m.get('calls'):
            continue
        others = elsewhere[sid] if m.get('parent') and not made[p, sid] else []
        have, began = made[p, sid] + sum(n for _, n in others), m.get('started')
        names = {p, *(x for x, _ in others)}
        first = min((starts[x] for x in names if x in starts), default=None)
        if m.get('parent') and not have and begun is not None:
            first = begun
        if have >= m['calls'] or first is None and p not in named:
            continue
        if profiles and not names & set(profiles) and (have or not m.get('parent')):
            continue
        gone = min((kept or {}).get(x, pruned) for x in names)
        if began is not None and began < (gone if first is None else min(first, gone) if have else first):
            continue
        lost[p, sid] = m['calls'] - have
    return lost


def without_rows(rows, meta, now=None, named=None, kept=None):
    """The sessions, as in lost_calls, that were used, have no count of their calls and are missing some: they have no row, or
    state.db saw them active more than EARLY_S after their last one. How many are gone is unknown (1 stands for some). Only
    for a delegated child do the rows of another profile under its id stand in."""
    last, anywhere = {}, {}
    for r in rows:
        at = r['started_at'] or 0
        last[r['profile'], r['session_id']] = max(at, last.get((r['profile'], r['session_id']), at))
        anywhere[r['session_id']] = max(at, anywhere.get(r['session_id'], at))
    short = {}
    for key, m in meta.items():
        p, sid = key if isinstance(key, tuple) else (m.get('profile'), key)
        seen = last.get((p, sid), anywhere.get(sid) if m.get('parent') else None)
        if not m.get('calls') and not _unused(m) and (seen is None or (m.get('last') or 0) > seen + EARLY_S):
            short[key] = dict(m, calls=len(rows) + 1)  # more than the ledger can hold, so lost_calls reads it as short
    return dict.fromkeys(lost_calls(rows, short, now=now, named=named, kept=kept), 1)


def spans(pairs):
    """(from, to) pairs as sorted ones that do not overlap."""
    out = []
    for lo, hi in sorted(pairs):
        if out and lo <= out[-1][1]:
            out[-1] = out[-1][0], max(hi, out[-1][1])
        else:
            out.append((lo, hi))
    return out


def within(merged, lo, hi):
    """Does lo..hi touch one of the `merged` spans?"""
    i = bisect_right(merged, hi, key=itemgetter(0))
    return bool(i) and merged[i - 1][1] >= lo


def not_recorded(rows, meta, profiles=None):
    """Profiles in which Hermes counted calls and whose ledger has no row. Whether TokenScope never recorded there or lost
    every row cannot be told, so a report about all profiles is about the others and names these."""
    have = {r['profile'] for r in rows}
    return sorted({m['profile'] for m in meta.values() if m.get('profile') and m.get('calls') and m['profile'] not in have
                   and (not profiles or m['profile'] in profiles)})


def may_have_run(lost, rows, meta):
    """Where the calls in `lost` (lost_calls) could have run: {(profile, id): (how many, from, to, profile)}. Only what Hermes
    recorded says so, never the calls that survive: from the session's start to EARLY_S after it was last active (its last
    call is logged a little later), without an end when that is not recorded or lies before the start. A call in the ledger
    can only move the end later. profile None: any, for a delegated child without a call in the ledger of the profile that lists it."""
    own, last = {(r['profile'], r['session_id']) for r in rows}, {}
    for r in rows:
        if r['session_id'] and r['started_at'] is not None:
            last[r['session_id']] = max(r['started_at'], last.get(r['session_id'], r['started_at']))
    out = {}
    for key, n in lost.items():
        m = meta.get(key) or meta.get(key[1]) or {}
        began, seen = m.get('started'), m.get('last') or None  # 0 is no time
        if None not in (began, seen) and seen < began:
            seen = None
        out[key] = (n, -UNBOUNDED if began is None else began,
                    UNBOUNDED if seen is None else max(seen, last.get(key[1], seen)) + EARLY_S,
                    None if m.get('parent') and key not in own else key[0])
    return out


def _covered(sessions, meta, first):
    """Did all these sessions, {(profile, session id): first call seen}, start after their profile's first row? None when a start
    is not recorded, MAYBE when one of those was first seen within EARLY_S of that row: it may have begun before."""
    out = True
    for key, seen in sessions.items():
        start = _started(meta, key)
        if start is None:
            out = MAYBE if out == MAYBE or seen - first[key[0]] <= EARLY_S else None
        elif start < first[key[0]]:
            return False
    return out


def _open(t):
    """The ledger covers the task only in part, or may do so: what it used has no upper end."""
    return t.get('covered') in (False, MAYBE) or bool(t.get('stray'))


def sessionless(r):
    """A call that may belong to any session-named task (see _stray)."""
    return not r['session_id'] and r.get('kind') != 'auxiliary' and r['started_at'] is not None


def _stray(tasks, rows, meta, deleted):
    """A call without a session id can be anyone's. When one other than an auxiliary call was made after these tasks began,
    mark every task named by session 'stray': each may have made it, as a session can go on at any later time. Auxiliary
    calls (titles, compression) routinely have no id, so they are not counted. The period starts EARLY_S before the first
    task, so that a lost first call is inside it. Such a call that was deleted counts too."""
    named = [t for t in tasks if t['session_id']]
    if not named:
        return
    calls = {_key(r): r for r in rows}
    starts = []
    for t in named:
        mine = [calls[k] for k in t['rowbounds']]
        starts += [r['started_at'] for r in mine]
        starts += [x for x in (_started(meta, (r['profile'], r['session_id'])) for r in mine) if x is not None]
        starts += [t['deleted'][0]] if t.get('deleted') and t['deleted'][0] is not None else []
    if not starts:  # no task has a call: none has an upper end anyway
        return
    lo = min(starts) - EARLY_S
    if deleted.nameless() >= lo or any(sessionless(r) and r['started_at'] >= lo for r in rows):
        for t in named:
            t['stray'] = True


SHARED_ID = 'session id used by more than one profile'
CALLS_DELETED = 'the calls of its session were deleted'
GONE = 'were, or may have been, deleted or left out by `ingest --since`'
LOST = f'calls of their sessions {GONE}'  # in every report that counts such tasks


def _deleted_from(sessions, meta, deleted):
    """What `deleted` knows of the calls of these sessions, {(profile, session id): first call seen, None without any}: None, or (when
    the first of them was made, None if that was not noted; how they were recorded, as in core.note_deleted; when the last was, at most)."""
    noted = [n for n in (deleted.of(*key) for key in sessions) if n]
    if noted:
        how = 0
        for n in noted:
            how |= n[2]
        return min(n[0] for n in noted), how, max(n[1] for n in noted)
    last = [deleted.ledgers[key[0]][1] for key, seen in sessions.items() if seen is not None and deleted.maybe(key[0], _started(meta, key), seen)]
    return (None, 0, max(last)) if last else None


def join(tasks, rows, meta, multipliers=None, window_profiles=None, gaps=None, deleted=None):
    """Copy of tasks with 'cost' (weighted units) or None plus 'unjoined' reason. Never assigns a cost it cannot tie.
    Session joins follow delegation across every profile; `window_profiles` only limits time-window joins.

    'link' says how the calls were tied: 'session' (recorded id, delegated children included), 'window' (ran at the same
    time: inferred) or None. 'rowbounds' has every tied call, reported or not: {row key: attrib.task_bounds}; 'rowmeta' has
    (model, profile, answered) of each, except calls under an id several profiles use: those may be someone else's.
    'covered' is False when part of the task ran before its profile's first row, or in a recorded session without rows, and
    None (or MAYBE, see _covered) when the start of a session is not recorded. 'stray': see _stray. 'after_result': its calls made after the result was recorded.
    'began' is the recorded start of a task tied by session (None when not recorded), 'lost_session' whether one of its recorded
    sessions has no calls, or fewer than Hermes counted: the calls that survive do not say when a task ran. A count that agrees
    does not say it either: Hermes does not count failed calls, so an earlier one may be lost. 'silent': one of its recorded
    sessions has no calls at all; they may have been logged by any profile, not only the one that lists the session.
    A task that names a `profile` beside its session id is joined to that profile's session only (_Named). Without one, an id that
    several profiles use is unjoined, and 'profiles' says which they are.
    `deleted` (Deleted.load): the sessions whose calls TokenScope deleted. A task with one is covered only in part, whatever is left of
    it, and MAYBE when calls went without a note and it may have begun before. 'deleted' is then _deleted_from(), else None. A caller
    that draws a conclusion must pass it: the calls that are left do not show that others are gone.
    `gaps` (capture.load): use of a session that its source counted and stored no call for. 'gap' has that of a task's sessions,
    {(profile, session id): most units}."""
    made, short, deleted = count_main(rows), set(lost_calls(rows, meta)), deleted or Deleted()
    short_ids = {sid for _, sid in short}
    by_key, first, owners = {}, {}, defaultdict(set)
    for r in rows:
        by_key[_key(r)], at = r, r['started_at']
        if at is not None and at < first.get(r['profile'], UNBOUNDED):
            first[r['profile']] = at
        if r['session_id']:
            owners[r['session_id']].add(r['profile'])
    elsewhere = {sid: p for sid in {*owners, *(t['session_id'] for t in tasks if t['session_id'])} if (p := deleted.owners(sid))} if deleted.ledgers else {}
    shared = {sid for sid in {*owners, *elsewhere} if len(owners.get(sid, set()) | elsewhere.get(sid, set())) > 1}  # calls under these may be someone else's
    listed = _listed(meta)
    tree = missing = timed = named = None  # built when the first task needs them
    out = []
    for t in tasks:
        t, tied = dict(t, cost=None, unjoined=None, usage_unknown=False, link=None, covered=True, began=None, lost_session=False,
                       silent=False, deleted=None), ()
        if t['session_id']:
            sid, profile, sessions = t['session_id'], t.get('profile'), {}
            if profile is None:
                if tree is None:
                    tree, missing = _tree(rows, meta, multipliers, elsewhere, {t['session_id'] for t in tasks})
                key, calls, here, part = sid, tree.get(sid), sid in owners, sid in missing
                sessions.update(dict.fromkeys((p, sid) for p in elsewhere.get(sid, ())))
            else:
                if named is None:
                    named = _Named(rows, meta, multipliers, deleted)
                key = named.name((profile, sid))
                calls, here, part = named.tree.get(key), key in named.held, key in named.missing
                sessions[profile, sid] = None
            # two state.db files that list the id are evidence enough, also when one profile's calls are gone
            if profile is None and (sid in shared or len(listed.get(sid, ())) > 1):
                t['unjoined'], t['profiles'] = SHARED_ID, sorted({*owners.get(sid, ()), *listed.get(sid, ()), *elsewhere.get(sid, ())})
            elif calls:
                tied, t['link'] = calls, 'session'
                seen = {}
                for k, _ in tied:
                    of, at = (k[0], by_key[k]['session_id']), by_key[k]['started_at']
                    seen[of] = min(at, seen.get(of, at))
                sessions.update(seen)
                t['covered'] = here and not part and _covered(seen, meta, first)
                t['silent'] = t['lost_session'] = not here or part
                if profile is None:
                    home = next(iter(owners.get(sid, ())), None)
                    began = _started(meta, (home, sid)) if home else (meta.get(sid) or {}).get('started')
                else:
                    began = _started(meta, key)
                if began is not None:  # a delegated session begins later than the one that delegated it
                    t['began'] = min([began, *(x for x in (_started(meta, k) for k in seen) if x is not None)])
                t['gap'] = {k: gaps[k][0] for k in seen if k in (gaps or {})}
                if any((k[1] in short_ids if profile is None else k in short or named.name(k) in short) or calls_missing(meta, k, made[k]) for k in seen):
                    t['covered'], t['lost_session'] = False, True
                _attach(t, tied)
            elif profile is None or key[0] in listed.get(sid, ()):
                t['unjoined'] = 'session has no ledger rows'
            else:
                t['unjoined'] = ('the profile it names has no calls of this session id' if profile in first
                                 else 'the profile it names has no calls in the ledger')
                t['profiles'] = sorted({*owners.get(sid, ()), *listed.get(sid, ())})
            t['deleted'] = _deleted_from(sessions, meta, deleted)
            if t['deleted']:
                if not calls and t['unjoined'] != SHARED_ID:
                    t['unjoined'] = CALLS_DELETED
                t['covered'] = MAYBE if t['deleted'][0] is None and t['covered'] is not False else False
        elif t['start'] is not None:
            if timed is None:
                timed = sorted(((r['started_at'], k) for k, r in by_key.items() if not window_profiles or k[0] in window_profiles),
                               key=itemgetter(0))
            hit = timed[bisect_left(timed, t['start'], key=itemgetter(0)):bisect_right(timed, t['end'], key=itemgetter(0))]
            if hit:
                tied = [(k, attrib.weighted_or_none(by_key[k], DEFAULT_WEIGHTS, multipliers, meta)) for _, k in hit]
                t['link'], t['covered'] = 'window', all(first[k[0]] <= t['start'] for k, _ in tied)
                _attach(t, tied)
            else:
                t['unjoined'] = 'no ledger calls in the time window'
        else:
            t['unjoined'] = 'no session id or time window'
        unsure = {k for k, _ in tied if t['link'] == 'session' and t.get('profile') is None and by_key[k]['session_id'] in shared}
        t['rowmeta'] = {k: (model_of(by_key[k], meta) or 'unknown', k[0], answered(by_key[k])) for k, _ in tied if k not in unsure}
        t['rowbounds'] = {k: (0.0, UNBOUNDED, UNBOUNDED) if k in unsure
                          else attrib.task_bounds(by_key[k], DEFAULT_WEIGHTS, multipliers, meta) for k, _ in tied}
        done = t.get('recorded_at')
        t['after_result'] = [k for k, _ in tied if done is not None and t['link'] == 'session' and by_key[k]['started_at'] > done]
        out.append(t)
    _stray(out, rows, meta, deleted)
    return out


def _calls(own, t):
    """Add the calls of a task to `own`. One that a task without a profile may own, and another with one surely does, counts as sure."""
    for k, b in t['rowbounds'].items():
        if k not in own or (b[2], -b[0]) < (own[k][2], -own[k][0]):
            own[k] = b


def claim_units(tasks):
    """The joined `tasks` as units for claims.worst_case: [(least cost, most cost, accepted tasks)].

    Tasks that share calls are not independent, so they become one unit in which each call counts once. A task with no
    calls in the ledger, or tied to them only by time, costs anything from 0 up: it stays in, because leaving it out would
    let a lost link look like a saving. A task the ledger covers only in part has no upper end either."""
    group = list(range(len(tasks)))

    def find(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i
    first = {}
    for i, t in enumerate(tasks):
        for k in t['rowbounds']:
            group[find(i)] = find(first.setdefault(k, i))
    units = {}
    for i, t in enumerate(tasks):
        u = units.setdefault(find(i), dict(rows={}, gaps={}, open=False, accepted=0))
        u['accepted'] += bool(t['passed'])
        if t['link'] == 'session':
            _calls(u['rows'], t)
            u['gaps'].update(t.get('gap') or {})
        if t['link'] != 'session' or _open(t):
            u['open'] = True
    return [(sum(b[0] for b in u['rows'].values()), UNBOUNDED if u['open'] else sum(b[2] for b in u['rows'].values()) + sum(u['gaps'].values()),
             u['accepted'])
            for u in units.values()]


def cheaper(dear, cheap):
    """True only if the joined tasks `cheap` cost less per accepted task than `dear` whatever the missing numbers were
    (claims.cheaper), and all were recorded the same way: a source that never shows failed calls looks cheaper than it is."""
    ways = {from_transcript(k[1]) for t in (*dear, *cheap) for k in t['rowbounds']}
    for t in (*dear, *cheap):  # of deleted calls it is noted
        ways |= {way for bit, way in ((1, False), (2, True)) if t.get('deleted') and t['deleted'][1] & bit}
    if not all(t['rowbounds'] for t in (*dear, *cheap)):
        ways.add(None)  # a task without calls: how they would have been recorded is not known
    return len(ways) == 1 and claims.cheaper(claim_units(dear), claim_units(cheap))


def wilson(k, n):
    if n == 0:
        return None
    p, z2 = k / n, Z95 ** 2
    d = 1 + z2 / n
    c, h = (p + z2 / (2 * n)) / d, Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / d
    return [max(0.0, c - h), min(1.0, c + h)]


def _ratio(tasks):
    s = sum(t['passed'] for t in tasks)
    return sum(t['cost'] for t in tasks) / s if s else None


def _qratio(tasks):
    s = sum(t['score'] for t in tasks)
    return sum(t['cost'] for t in tasks) / s if s > 0 else None


def _percentile(xs, q):
    xs = sorted(xs)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (pos - lo)


def _interval(stat, tasks, seed, resamples):
    """95% percentile bootstrap of stat(sample) over tasks; resamples where stat is undefined are skipped."""
    if len(tasks) < 2:
        return None, 0
    rng, vals = random.Random(seed), []
    for _ in range(resamples):
        v = stat([tasks[rng.randrange(len(tasks))] for _ in tasks])
        if v is not None:
            vals.append(v)
    return ([_percentile(vals, 0.025), _percentile(vals, 0.975)] if vals else None), resamples - len(vals)


def _whole(t):
    """A task given as a bare cost, not through join(), is one call of that size tied by session."""
    if 'rowbounds' in t:
        return t
    known = t.get('rowweights') or {('', t['id']): t['cost']}
    return dict(t, link='session', covered=True, rowweights=known, rowbounds={k: (w, w, w) for k, w in known.items()},
                rowmeta={k: ('unknown', k[0], True) for k in known})


def _used(tasks):
    """What the tasks used, each call once: (units of the calls that could be weighed or None, least, most). A task without
    calls, tied only by time, or covered in part has no known upper end; a link by time adds nothing to the least."""
    known, own, gaps = {}, {}, {}
    for t in tasks:
        gaps.update(t.get('gap') or {})
        known.update(t.get('rowweights') or {})
        if t['link'] == 'session':
            _calls(own, t)
    whole = all(t['link'] == 'session' and not _open(t) for t in tasks)
    return (sum(known.values()) if known or not any(t['rowbounds'] for t in tasks) else None,
            sum(b[0] for b in own.values()), sum(b[1] for b in own.values()) + sum(gaps.values()) if whole else UNBOUNDED)


def _basis(n, links, silent, partly, stray, short=0):
    """What a reader must know beside a cost: which tasks it does not cover, or covers only in part."""
    return ([f"{n - links['none']} of {n} tasks; {links['none']} have no calls in the ledger"] if links['none'] else []) + [
        f'{k} {what}' for k, what in ((links['time'], 'tied by time only'), (silent, 'with unreported usage'), (partly, 'only partly recorded'),
                                (stray, 'may own calls that lack a session id'), (short, 'with use that their source counted and stored no call for')) if k]


def _ratio_text(value, lower, basis=()):
    if value is None:
        return 'unknown: no call reported its full usage'
    return f"{'at least ' if lower else ''}{value:,.1f}" + (f" ({'; '.join(basis)})" if basis else '')


def report(tasks, seed=0, resamples=2000, also=()):
    """tasks: output of join(). A single number describes the tasks that have calls in the ledger; its `_bounds` describe
    all of them. `also`: tasks that may belong to this group but could not be placed; they only widen the intervals."""
    tasks = [_whole(t) for t in tasks]
    n, joined, tied = len(tasks), [t for t in tasks if t['cost'] is not None], [t for t in tasks if t['link']]
    links = dict(session=sum(t['link'] == 'session' for t in tasks), time=sum(t['link'] == 'window' for t in tasks), none=n - len(tied))
    passed, accepted, maybe = (sum(t['passed'] for t in ts) for ts in (tasks, tied, also))
    known = {k: w for t in joined for k, w in t['rowweights'].items()}  # each ledger row counts once, however many tasks cover it
    calls = {k: m for t in tasks for k, m in t['rowmeta'].items()}
    answers = sum(m[2] for m in calls.values())
    total, lo, hi = _used(tasks)
    partial, unknown = sum(bool(t.get('unknown_rows')) for t in joined), sum(bool(t.get('usage_unknown')) for t in tasks)
    partly, early, overlap = sum(t['covered'] is False for t in tied), sum(t['covered'] == MAYBE for t in tied), _overlap(joined)
    stray, short, cut = (sum(bool(t.get(k)) for t in tasks) for k in ('stray', 'gap', 'deleted'))
    lower = bool(partial or unknown or partly or also or short or hi == UNBOUNDED)  # more than the calls that reported
    own = {k for t in tasks if t['link'] == 'session' for k in t['rowbounds']}
    timed = bool(known.keys() - own)  # the single figures hold calls tied by time only, which may be another agent's
    minimum = lower and not timed  # so only without those are they minimums
    basis = _basis(n, links, partial + unknown, partly, stray, short)
    whole = not (short or links['none'] or links['time'] or partly or early or stray or also or  # every call of every task is known to be in the ledger
                 any(len(t['rowmeta']) < len(t['rowbounds']) for t in tasks))
    # The bootstrap resamples tasks with their own costs. It is withheld when a cost is not known (it would describe only the
    # tasks that reported) and when tasks share calls (their costs double count, so it need not contain the point estimate).
    ci, skipped = _interval(_ratio, joined, seed, resamples) if accepted and whole and not lower and not overlap else (None, 0)
    scored = [t for t in tied if t.get('score') is not None]
    points = [sum(t['score'] for t in ts if t.get('score') is not None) for ts in (tied, [*tasks, *also])]
    qtotal, qlo, qhi = _used([t for t in tasks if t.get('score') is not None])
    qpp = qtotal / points[0] if points[0] > 0 and qtotal is not None else None
    qci = _interval(_qratio, scored, seed, resamples)[0] if qpp is not None and whole and not lower and not _overlap(scored) else None
    later = {k for t in tasks for k in t.get('after_result') or ()}

    def per(count):
        return round(total / count, 2) if count and total is not None else None

    def span(count, lo=lo, hi=hi):
        return public((lo / count, UNBOUNDED if also else hi / count)) if count else None
    return dict(label=LABEL, note='weighted proxy units, not money; association, not proof of cause',
                tasks=n, passed=passed, failed=n - passed, unjoined=n - len(joined), unknown_usage=unknown,
                links=links, partly_recorded_tasks=partly, start_not_recorded_tasks=sum(t['covered'] in (None, MAYBE) for t in tied),
                maybe_started_before_record_tasks=early, tasks_beside_sessionless_calls=stray, tasks_with_capture_gap=short,
                tasks_with_deleted_calls=cut,
                ignored_fields={f: sum(f in t.get('ignored', ()) for t in tasks) for f in IGNORABLE},
                unjoined_tasks=[dict(id=t['id'], reason=t['unjoined'], **({'profiles': t['profiles']} if t.get('profiles') else {}))
                                for t in tasks if t['cost'] is None],
                joined=len(joined), joined_successes=sum(t['passed'] for t in joined), accepted_with_calls=accepted,
                partially_unknown=partial, overlapping_tasks=overlap, lower_bound=minimum,
                # From here in the order of docs/measurement.md: the whole, per accepted task, per attempted task, per call.
                total_weighted=None if total is None else round(total, 2), total_weighted_bounds=span(1),
                weighted_per_success=per(accepted),
                weighted_per_success_text=_ratio_text(per(accepted), minimum, basis) if accepted else UNDEFINED,
                weighted_per_success_bounds=span(passed + maybe),
                weighted_per_success_ci95=None if ci is None else [round(x, 2) for x in ci],
                bootstrap=dict(method='percentile', seed=seed, resamples=resamples, undefined_resamples=skipped),
                # every passed task, joined or not, against the use seen under their session ids: true whatever went unreported
                weighted_per_passed_at_least=round(sum(w for k, w in known.items() if k in own) / passed, 2) if passed else None,
                weighted_per_attempted_task=per(len(tied)), weighted_per_attempted_task_bounds=span(n + len(also)),
                mean_weighted_per_task=round(sum(t['cost'] for t in joined) / len(tied), 2) if joined else None,
                pass_rate=round(passed / n, 4) if n else None,
                pass_rate_wilson95=[round(wilson(passed, n + len(also) - maybe)[0], 4), round(wilson(passed + maybe, n + maybe)[1], 4)] if n else None,
                # a task without calls made an unknown number of them, so per-call intervals need every call of every task
                answered_responses=answers, weighted_per_answered_response=per(answers),
                weighted_per_answered_response_bounds=span(answers) if whole else None,
                attempts=len(calls), weighted_per_attempt=per(len(calls)), weighted_per_attempt_bounds=span(len(calls)) if whole else None,
                diagnostic=['weighted_per_answered_response', 'weighted_per_attempt'],
                not_recorded=['whether a rejected task was completed', 'human correction time'],
                after_result=dict(tasks=sum(bool(t.get('after_result')) for t in tasks), calls=len(later),
                                  weighted=round(sum(known.get(k, 0) for k in later), 2) if not later or later & known.keys() else None),
                scored_tasks=len(scored), score_out_of_range=sum(bool(t.get('score_out_of_range')) for t in tasks),
                weighted_per_quality_point=None if qpp is None else round(qpp, 2),
                weighted_per_quality_point_text='undefined: no scored tasks' if not scored else 'undefined: scores sum to 0' if not points[0]
                else _ratio_text(qpp, minimum), weighted_per_quality_point_bounds=span(points[1], qlo, qhi),
                weighted_per_quality_point_ci95=None if qci is None else [round(x, 2) for x in qci],
                small_sample=len(joined) < MIN_RELIABLE_N, min_reliable_n=MIN_RELIABLE_N)


def _dominant(t, i, same=None):
    """Model (i=0) or profile (i=1) that carries MIXED_SHARE of the task's weighted units whatever its unreported calls used;
    'mixed' when none can, UNDECIDED when that depends on them or the task may have calls the record lacks (_open),
    'unknown' without calls. Names for which ``same`` returns one value count as one, under the first of them in sort order."""
    if _open(t):
        return UNDECIDED
    ends, names = {}, {}
    if same:
        for name in sorted({m[i] for m in t['rowmeta'].values()}, reverse=True):
            names[same(name)] = name
    for k, b in (t.get('rowbounds') or {}).items():
        name = t['rowmeta'][k][i] if k in t['rowmeta'] else None  # None: a call that may be someone else's
        name = names[same(name)] if same and name else name
        lo, hi = ends.get(name, (0.0, 0.0))
        ends[name] = lo + b[0], hi + b[1]
    if t.get('gap'):  # which model used it is not known
        lo, hi = ends.get(None, (0.0, 0.0))
        ends[None] = lo, hi + sum(t['gap'].values())
    if len(ends) < 2:
        return next(iter(ends), 'unknown') or UNDECIDED
    possible = False
    for name, (lo, hi) in ends.items():
        rest = [v for other, v in ends.items() if other != name]
        if name and lo > 0 and lo >= MIXED_SHARE * (lo + sum(v[1] for v in rest)):
            return name
        possible |= hi > 0 and hi >= MIXED_SHARE * (hi + sum(v[0] for v in rest))
    return UNDECIDED if possible else 'mixed'


def group_of(t, by):
    if by == 'kind':
        return t.get('kind') or 'unspecified'  # by kind/label every task counts, joined or not
    if by.startswith('label:'):
        return (t.get('labels') or {}).get(by[6:]) or '(none)'
    return _dominant(t, by == 'profile') if t['link'] else 'unjoined'


def grouped(tasks, by, seed=0, resamples=2000):
    """Per-group report blocks. By model/profile, a task without calls, or whose record does not say where it belongs, forms a
    group of its own and widens every other group's intervals: it may belong there."""
    gs = defaultdict(list)
    for t in tasks:
        gs[group_of(t, by)].append(t)
    unplaced = ('unjoined', UNDECIDED) if by in ('model', 'profile') else ()
    also = [t for g in unplaced for t in gs.get(g, ())]
    keys = ('tasks', 'passed', 'joined', 'unknown_usage', 'links', 'joined_successes', 'accepted_with_calls', 'total_weighted', 'total_weighted_bounds',
            'weighted_per_success', 'weighted_per_success_text', 'weighted_per_success_bounds',
            'weighted_per_success_ci95', 'scored_tasks', 'weighted_per_quality_point', 'weighted_per_quality_point_text',
            'weighted_per_quality_point_ci95', 'overlapping_tasks', 'partially_unknown', 'tasks_with_deleted_calls', 'lower_bound', 'small_sample', 'pass_rate', 'pass_rate_wilson95')
    out = []
    for g in sorted(gs, key=lambda g: (g in ('unjoined', UNDECIDED, 'mixed', 'unspecified', '(none)'), -len(gs[g]), g)):
        r = report(gs[g], seed, resamples, () if g in unplaced else also)
        out.append(dict(group=g, successes=r['passed'], unjoined=r['links']['none'], **{k: r[k] for k in keys}))
    return dict(by=by, groups=out, unplaced_tasks=len(also), mixed_share_threshold=MIXED_SHARE if unplaced else None,
                note='model/profile: a task goes to the model/profile carrying >= the threshold share of its weighted units, else mixed; '
                     'no calls in the ledger = group unjoined, share depends on calls without usage or calls the record may lack = group unknown usage; both may belong '
                     'to any other group and widen its intervals. '
                     'kind/label: every task is grouped by its kind/label; pass rate covers all of them, cost only those with calls')


def paired(base, cur, seed=0, resamples=2000, damaged=None):
    """Difference in weighted-per-success (current - baseline) over the task ids in both sets, whatever their calls reported.
    `direction` is 'lower' or 'higher' only if cheaper() holds that way; the bootstrap needs every cost to be known. `damaged`
    (load_store): the current side may lack any task, so nothing is compared."""
    b, ids = {t['id']: _whole(t) for t in base}, {t['id'] for t in cur}
    pairs = [(b[t['id']], _whole(t)) for t in cur if t['id'] in b]
    alone = len(b) + len(ids) - 2 * len(pairs)  # tasks in one set only: the other set proves they exist
    sides = [p[0] for p in pairs], [p[1] for p in pairs]
    rb, rc = (report(s, seed, 0) for s in sides)
    bs, cs = rb['weighted_per_success'], rc['weighted_per_success']
    out = dict(note='association, not proof: tasks differ only by what you changed if you changed one thing',
               paired_tasks=len(pairs), unpaired_tasks=[len(b) - len(pairs), len(ids) - len(pairs)],
               baseline_weighted_per_success=bs, current_weighted_per_success=cs, difference=None, difference_bounds=None, ci95=None, direction=None,
               tasks_with_deleted_calls=rb['tasks_with_deleted_calls'] + rc['tasks_with_deleted_calls'],
               ambiguous_tasks=[dict(id=t['id'], profiles=t['profiles']) for t in sides[0] if t.get('unjoined') == SHARED_ID])
    if damaged:
        out['difference_text'], out['ci_note'] = 'not known', f'no interval: {damaged}'
        return out
    if not all(any(t['passed'] for t in s) for s in sides):
        out['difference_text'] = ('no paired tasks' if not pairs
                                  else UNDEFINED + ' in ' + ('baseline' if not any(t['passed'] for t in sides[0]) else 'current') + ' pairs')
        return out
    (bl, bh), (cl, ch) = rb['weighted_per_success_bounds'], rc['weighted_per_success_bounds']
    out['difference_bounds'] = [None if bh is None else cl - bh, None if ch is None else ch - bl]
    out['direction'] = None if alone else 'lower' if cheaper(*sides) else 'higher' if cheaper(*sides[::-1]) else None
    out['partially_unknown'] = [rb['partially_unknown'], rc['partially_unknown']]
    out['overlapping_tasks'] = rb['overlapping_tasks'] + rc['overlapping_tasks']
    silent = sum(r['partially_unknown'] + r['unknown_usage'] for r in (rb, rc))
    partly, early, stray, short, none, timed = (rb[k][j] + rc[k][j] if j else rb[k] + rc[k] for k, j in (
        ('partly_recorded_tasks', None), ('maybe_started_before_record_tasks', None), ('tasks_beside_sessionless_calls', None),
        ('tasks_with_capture_gap', None), ('links', 'none'), ('links', 'time')))
    if silent or partly or early or stray or short or none:  # a side is "at least": the difference has no sign that can be trusted
        out['difference_text'] = 'not known'
        out['ci_note'] = 'no interval: ' + ', '.join(f'{k} tasks {what}' for k, what in (
            (silent, 'with calls (failed attempts included) that reported no usage'), (none, 'without calls in the ledger'),
            (partly, 'only partly recorded'), (early, 'that may have begun before the record'),
            (out['tasks_with_deleted_calls'], 'with calls that were, or may have been, deleted'),
            (stray, 'that may own calls lacking a session id'), (short, 'with use that their source counted and stored no call for')) if k) + ', so the difference is not established'
        return out
    diff = rc['total_weighted'] / rc['accepted_with_calls'] - rb['total_weighted'] / rb['accepted_with_calls']
    out['difference'], out['difference_text'] = round(diff, 2), f'{diff:+,.1f}'
    if timed or out['overlapping_tasks']:  # per-task costs double count shared calls; see report()
        out['ci_note'] = f'no interval: {timed} tasks tied by time only' if timed else 'no interval: tasks share calls'
        return out
    if alone:
        out['ci_note'] = f'no interval: {alone} tasks are in one set only'
        return out
    ci, skipped = _interval(_diff, pairs, seed, resamples)
    out['ci95'] = None if ci is None else [round(x, 2) for x in ci]
    out['undefined_resamples'] = skipped
    return out


def _overlap(tasks):
    """Number of tasks that share at least one ledger row with another task in the same set."""
    uses = defaultdict(int)
    for t in tasks:
        for k in t['rowbounds']:
            uses[k] += 1
    return sum(any(uses[k] > 1 for k in t['rowbounds']) for t in tasks)


def _diff(ps):
    b, c = _ratio([p[0] for p in ps]), _ratio([p[1] for p in ps])
    return None if b is None or c is None else c - b


def use_split(tasks, rows, meta, multipliers=None, since=None):
    """All use of the calls started at or after `since` (default: every recorded call, all profiles) = use tied to one of the
    joined `tasks`, each call once, + use tied to none. `weighted_bounds` say what each part can really be: a task without a
    link, or with one by time only, may own calls of the other part."""
    own, timed = set(), set()
    for t in tasks:
        (own if t['link'] == 'session' else timed).update(t['rowmeta'])
    sure = all(t['link'] == 'session' and not t.get('stray') and len(t['rowmeta']) == len(t['rowbounds']) for t in tasks)
    sums = [[0, 0, 0.0, 0.0, 0.0] for _ in range(3)]  # tied by session, by time only, not: calls, unknown, units, least, most
    for r in rows:
        if since is None or (r['started_at'] or 0) >= since:
            k = _key(r)
            s, (lo, hi) = sums[0 if k in own else 1 if k in timed else 2], attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta)
            s[0] += 1
            if usage_known(r):
                s[2] += lo
            else:
                s[1] += 1
            s[3] += lo
            s[4] += hi

    def part(i, lo=None, hi=None):
        calls, unknown, units, least, most = (sum(sums[j][n] for j in i) for n in range(5))
        return dict(calls=calls, unknown_usage_calls=unknown, weighted=None if calls and calls == unknown else round(units, 2),
                    weighted_bounds=public((least if lo is None else lo, most if hi is None else hi)))
    return dict(since=since, total=part((0, 1, 2)), tied=part((0, 1)) if sure else part((0, 1), sums[0][3], sum(s[4] for s in sums)),
                tied_by_time_only={k: v for k, v in part((1,)).items() if k != 'weighted_bounds'}, not_tied=part((2,)) if sure else part((2,), 0.0, sums[1][4] + sums[2][4]))


def _all(r, key):
    """What the whole group can have cost, unless the number beside it says as much: exact, or "at least" for every task."""
    lo, hi = r[key + '_bounds'] or (0, 0)
    told = (r['lower_bound'] and not r['links']['none'] and not r['links']['time'] and lo >= (r[key] or 0) - 1 if hi is None
            else hi - lo <= 1)  # rounding
    return '' if told else f'; all tasks: {span_text((lo, hi))}'


def _efficiency(r):
    """The figures in the order of docs/measurement.md, "Order of a report about efficiency"."""
    links, low, ci = r['links'], r['lower_bound'], r['weighted_per_success_ci95']
    calls = [f"per {name} {_ratio_text(r[key], low)} ({r[n]:,}{', time-tied calls included' if links['time'] else ''})" for name, key, n in (
        ('answered response', 'weighted_per_answered_response', 'answered_responses'), ('attempt', 'weighted_per_attempt', 'attempts')) if r[n]]
    wide = r['pass_rate_wilson95']
    return [f"tasks {r['tasks']}: {links['session']} tied to their calls by session id" + (f", {links['time']} by time only (may include other work)" if links['time'] else '')
            + (f", {links['none']} with no calls in the ledger" if links['none'] else ''),
            f"total {_ratio_text(r['total_weighted'], low)}{_all(r, 'total_weighted')}",
            f"per accepted task: {r['weighted_per_success_text']}" + (
                f" (bootstrap 95% {ci[0]:,}-{ci[1]:,}, seed {r['bootstrap']['seed']}, {r['bootstrap']['resamples']} resamples)" if ci
                else ' (no interval: tasks share calls)' if r['weighted_per_success'] is not None and r['overlapping_tasks']
                else ' (no interval: one task)' if r['weighted_per_success'] is not None and r['tasks'] == 1 else '')
            + _all(r, 'weighted_per_success'),
            f"per attempted task: {_ratio_text(r['weighted_per_attempted_task'], low)}{_all(r, 'weighted_per_attempted_task')}",
            f"accepted {r['passed']} of {r['tasks']} ({r['pass_rate']:.1%}, Wilson 95% {wide[0]:.1%}-{wide[1]:.1%})"] + (
                [f"per call (diagnostic, not a measure of efficiency): {', '.join(calls)}"] if calls else []) + [
            f"not recorded: {', '.join(r['not_recorded'])}"]


NAME_IN_FILE = 'name the profile beside the session id in the result file'
KEEP_CALLS = ('To keep the calls that a comparison needs, begin a study before the first of its tasks: TOKENSCOPE_STUDY=1 '
              '(docs/everyday-use.md#study-mode). An ingest without --since reads what the agent files still hold')


def _use_line(u, days):
    text = {k: figure(None if u[k]['weighted'] is None else round(u[k]['weighted']), u[k]['unknown_usage_calls']) for k in ('total', 'tied', 'tied_by_time_only', 'not_tied')}
    if u['tied_by_time_only']['calls']:  # those may be another agent's: they raise no "at least"
        for k in ('tied', 'tied_by_time_only'):
            if u[k]['unknown_usage_calls'] and u[k]['weighted'] is not None:
                text[k] = f"{round(u[k]['weighted']):,} in the calls that reported"
    return (f"all recorded use{f' in the last {days:g} days' if days else ''}, every profile: {text['total']} = tied to these tasks {text['tied']}"
            + (f" ({text['tied_by_time_only']} by time only)" if u['tied_by_time_only']['calls'] else '') + f" + tied to no task {text['not_tied']}")


def render(r, base=None, days=None):
    lines = [f"tokenscope outcomes: weighted proxy units, not money ({r['label']}); association, not proof", *_efficiency(r)]
    if r.get('use'):
        lines.append(_use_line(r['use'], days))
    if r['start_not_recorded_tasks']:
        lines.append(f"{r['start_not_recorded_tasks']} tasks: when their session started is not recorded"
                     + (f"; {r['maybe_started_before_record_tasks']} of them may have begun before the record did, so earlier calls may be missing"
                        if r['maybe_started_before_record_tasks'] else ''))
    cut = r['tasks_with_deleted_calls'] + (base['tasks_with_deleted_calls'] if base else 0)
    if r['tasks_with_deleted_calls']:
        lines.append(f"{r['tasks_with_deleted_calls']} tasks: {LOST}, so what these tasks cost has no upper end. "
                     'Calls are deleted when they expire or the ledger is full')
    if cut:
        lines.append(KEEP_CALLS)
    if r['after_result']['tasks']:
        a = r['after_result']
        lines.append(f"{a['tasks']} tasks went on after their result was recorded: {a['calls']:,} later calls are counted, "
                     f"{'usage unknown' if a['weighted'] is None else format(round(a['weighted']), ',') + ' units'}")
    lines.append(f"weighted per quality point: {r['weighted_per_quality_point_text']}"
                 + (_all(r, 'weighted_per_quality_point') if r['weighted_per_quality_point'] is not None else '') + (
        f" over {r['scored_tasks']} scored tasks of {r['tasks']}" if r['weighted_per_quality_point'] is not None
        else f" ({r['scored_tasks']} scored of {r['tasks']})") + (
        f" (bootstrap 95% {r['weighted_per_quality_point_ci95'][0]:,}-{r['weighted_per_quality_point_ci95'][1]:,})"
        if r['weighted_per_quality_point_ci95'] else ''))
    if r['score_out_of_range']:
        lines.append(f"{r['score_out_of_range']} promptfoo scores outside [0, 1] left out (not clamped)")
    if any(r['ignored_fields'].values()):
        lines.append('invalid optional fields ignored (left unset): ' + ', '.join(f'{k} {v}' for k, v in r['ignored_fields'].items() if v))
    if r.get('damaged'):
        lines.append(r['damaged'])
    for k, what in (('duplicates_ignored', 'duplicate ids in the store (last line kept)'),
                    ('unreadable_lines', 'unreadable store lines skipped (torn writes)'),
                    ('future_recorded_at', 'rows recorded in the future (left out of --since)')):
        if r.get(k):
            lines.append(f'{r[k]} {what}')
    if r['small_sample']:
        lines.append(f"WARNING small sample: {r['joined']} joined tasks < {r['min_reliable_n']} (rule of thumb, not a test); "
                     'read intervals and ratios as indicative')
    if r['partially_unknown'] or r['unknown_usage']:
        lines.append(f"{r['partially_unknown']} joined tasks include calls with unknown usage and {r['unknown_usage']} have no other calls, so costs are "
                     + ('not known in full' if r['links']['time'] else 'lower bounds'))
    if r['overlapping_tasks']:
        lines.append(f"{r['overlapping_tasks']} tasks share calls with another task (each call counted once in the total)")
    lines += [f"no known cost: {u['id']} ({u['reason']}" + (f"; it is used by {', '.join(u['profiles'])}: {u.get('settle') or NAME_IN_FILE}"
                                                          if u.get('profiles') else '') + ')' for u in r['unjoined_tasks'][:MAX_LISTED]]
    if len(r['unjoined_tasks']) > MAX_LISTED:
        lines.append(f"no known cost: {len(r['unjoined_tasks']) - MAX_LISTED} more (--json lists them)")
    if r.get('group_by'):
        g = r['group_by']
        lines.append(f"grouped by {g['by']}" + (f" (task goes to 'mixed' if no {g['by']} has >= {g['mixed_share_threshold']:.0%} of its weighted units)"
                                              if g['mixed_share_threshold'] else '')
                     + (f"; {g['unplaced_tasks']} tasks could not be placed and may belong to any group" if g['unplaced_tasks'] else ''))
        for b in g['groups']:
            ci, qci = b['weighted_per_success_ci95'], b['weighted_per_quality_point_ci95']
            lines.append(f"  {b['group']}: tasks {b['tasks']}, joined {b['joined']}, unjoined {b['unjoined']}, unknown usage {b['unknown_usage']}, successes {b['successes']}"
                         f" (with calls {b['accepted_with_calls']}), pass {b['pass_rate']:.1%} "
                         f"(Wilson {b['pass_rate_wilson95'][0]:.1%}-{b['pass_rate_wilson95'][1]:.1%}); "
                         f"per success {b['weighted_per_success_text']}{_all(b, 'weighted_per_success')} (n={b['accepted_with_calls']}"
                         + (f', 95% {ci[0]:,}-{ci[1]:,}' if ci else '') + f"); per quality point {b['weighted_per_quality_point_text']}"
                         f" (n={b['scored_tasks']} scored" + (f', 95% {qci[0]:,}-{qci[1]:,}' if qci else '') + ')'
                         + (' [small sample]' if b['small_sample'] and b['group'] not in ('unjoined', 'unknown usage') else ''))
    if base:
        ci, alone = base['ci95'], sum(base['unpaired_tasks'])
        lines.append(f"vs baseline over {base['paired_tasks']} paired tasks: {base['difference_text']} weighted per accepted task"
                     + (f' (bootstrap 95% {ci[0]:,} to {ci[1]:,})' if ci else f" ({base['ci_note']})" if base.get('ci_note') else '')
                     + (f"; direction: {base['direction'] or 'not established'}" if base['difference_bounds'] else '')
                     + (f'; {alone} tasks are in one set only and left out' if alone else '') + '; ' + base['note'])
        lines += [f"baseline: {u['id']} ({SHARED_ID}: {', '.join(u['profiles'])}: {NAME_IN_FILE})" for u in base['ambiguous_tasks'][:MAX_LISTED]]
        if len(base['ambiguous_tasks']) > MAX_LISTED:
            lines.append(f"baseline: {len(base['ambiguous_tasks']) - MAX_LISTED} more such ids (--json lists them)")
    lines += [f'capture: {x}' for x in (r.get('capture') or {}).get('notes', ())]
    return '\n'.join(lines)


def _store_lines(path):
    try:
        return _read_text(path, 'utf-8').splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise StoreError(f'cannot read the store ({type(e).__name__})') from None


def _is_json(line):
    try:
        _loads(line)
    except ValueError:
        return False
    return True


def _line_id(line):
    try:
        o = _loads(line)
    except ValueError:
        return None
    return o.get('id') if isinstance(o, dict) else None


def _try_lock(fd):
    if os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd):
    if os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _locked(path):
    """Advisory lock on <store>.lock around check + write; gives up (StoreError) after LOCK_WAIT seconds."""
    lock = os.fspath(path) + '.lock'
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                _try_lock(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StoreError(f'store is locked by another writer ({lock}); gave up after {LOCK_WAIT:g} s') from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _prepare(path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except (FileExistsError, NotADirectoryError):
        raise StoreError(f'{path.parent} exists and is not a directory') from None


def _append(path, line):
    """Add one line to a store. The caller holds its lock."""
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        data = (line + '\n').encode('utf-8')
        if os.fstat(fd).st_size:
            os.lseek(fd, -1, os.SEEK_END)
            if os.read(fd, 1) != b'\n':  # torn last line: do not glue ours onto it
                data = b'\n' + data
        os.write(fd, data)
    finally:
        os.close(fd)


def id_recorded(home, id_):
    return any(_line_id(x) == id_ for x in _store_lines(store_path(home)))


def _check_profile(session, profile):
    if session is None:
        raise ValueError('--profile says whose --session it is, so it needs one')
    if not identifier(profile):
        raise ValueError(BAD_PROFILE)


def record_outcome(home, id_, passed, score=None, kind=None, labels=None, session=None, start=None, end=None, replace=False, profile=None):
    """Append (or with `replace`, swap) one outcome in the store. ValueError = invalid input, FileExistsError = duplicate id.
    `profile`: whose session it is, as reports name it; needed only when several profiles use the id."""
    if not identifier(id_):
        raise ValueError('id must be an identifier (letters, digits, _.:/@+-; no free text)')
    score, kind, labels = _extras(score, kind, labels)
    if session is not None and (start is not None or end is not None):
        raise ValueError('use --session or --start/--end, not both')
    if session is not None and not identifier(session):
        raise ValueError('session must be an identifier')
    if profile is not None:
        _check_profile(session, profile)
    o = dict(id=id_, passed=passed)
    if session is not None:
        o['session_id'] = session
    if profile is not None:
        o['profile'] = profile
    if (start is None) != (end is None):
        raise ValueError('--start and --end go together')
    if start is not None:
        try:
            o['started_at'], o['ended_at'] = _ts(start), _ts(end)
        except ValueError:
            raise ValueError('bad --start/--end (epoch seconds or ISO-8601)') from None
        if o['ended_at'] < o['started_at']:
            raise ValueError('--end is before --start')
    for k, v in (('score', score), ('kind', kind), ('labels', labels)):
        if v is not None:
            o[k] = v
    o['recorded_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    line = json.dumps(o, separators=(',', ':'))
    path = store_path(home)
    _prepare(path)
    with _locked(path):
        keep = _store_lines(path)
        if any(_line_id(x) == id_ for x in keep):
            if not replace:
                raise FileExistsError(id_)
            export.write_atomic(path, '\n'.join([x for x in keep if x.strip() and _line_id(x) != id_]
                                                 + [line]) + '\n', force=True)  # torn lines stay: see _damage
            return o
        _append(path, line)
    return o


def set_profile(home, ids, profile):
    """Say whose session the stored outcomes `ids` mean. All else about them stays, when they were recorded included. ValueError:
    invalid, no such outcome, or one without a session id; then none of them is changed."""
    if not identifier(profile):
        raise ValueError(BAD_PROFILE)
    path = store_path(home)
    if not path.is_file():
        raise ValueError(f'no outcome store at {path}')
    with _locked(path):
        lines = _store_lines(path)
        last = {_line_id(x): i for i, x in enumerate(lines)}  # the reader keeps the last line of an id
        for id_ in dict.fromkeys(ids):
            if id_ is None or id_ not in last:
                raise ValueError(f'no outcome {id_!r} in the store')
            o = _loads(lines[last[id_]])
            if not isinstance(o.get('session_id'), str) or not o['session_id']:
                raise ValueError(f'outcome {id_!r} names no session, so it cannot name whose it is')
            out = {}
            for k, v in o.items():
                if k != 'profile':
                    out[k] = v
                if k == 'session_id':
                    out['profile'] = profile
            lines[last[id_]] = json.dumps(out, separators=(',', ':'))
        export.write_atomic(path, '\n'.join(lines) + '\n', force=True)


def _labels(pairs):
    out = {}
    for p in pairs or ():
        k, sep, v = p.partition('=')
        if not sep:
            raise ValueError(f'label {p!r}: expected KEY=VALUE')
        if k in out:
            raise ValueError(f'label {k!r} given more than once')
        out[k] = v
    return out


def _full_session(home, session, profile):
    """(the session id to store, what to say or None). Reports print a hash in place of a session id: it stands for the one
    recorded session that has it, of `profile` when that is given. Anything else is stored as it was given. The note never
    holds a full id."""
    if not session or not re.fullmatch('[0-9a-f]{8}', session):
        return session, None
    found = {}  # session id: (profiles, last call)
    for name, folder in sources.profile_dirs(Path(home)):
        if profile not in (None, name):
            continue
        with contextlib.suppress(OSError, sqlite3.Error), core.reader(folder / 'tokenscope' / 'ledger.sqlite3') as db:
            if db is not None:
                for id_, last in db.execute('SELECT session_id, max(coalesce(ended_at, started_at)) FROM requests '
                                            'WHERE session_id IS NOT NULL GROUP BY session_id'):
                    names, at = found.get(id_, ((), 0))
                    found[id_] = (*names, name), max(at, last or 0)
    if session in found:
        return session, None
    matches = [i for i in found if sources.sid8(i) == session]
    if len(matches) == 1:
        names, at = found[matches[0]]
        when = f', last call {datetime.datetime.fromtimestamp(at, datetime.timezone.utc):%Y-%m-%dT%H:%MZ}' if at else ''
        return matches[0], f"{session} is the short id of one recorded session ({', '.join(names)}{when}); its full id is stored"
    why = (f'{session} is the short id of several recorded sessions' if matches else f'no call is recorded under {session}')
    return session, (f'{why}, so this outcome will not be joined. Record it again with --replace and the id the agent uses '
                     '(Claude Code: the transcript file name; any agent: `tokenscope export --format csv --include-session-ids`)')


def _record(home, id_, passed, rec, **more):
    """record_outcome, with a short session id written out in full."""
    session, note = _full_session(home, rec['session'], rec['profile'])
    o = record_outcome(home, id_, passed, **{**rec, 'session': session}, **more)
    return o, note and f'tokenscope outcome: {note}'


def run_outcome(args):
    """`tokenscope outcome record|run`: the only writes are to <home>/tokenscope/outcomes.jsonl (+ its .lock).
    `run` returns the child's exit code verbatim (a signal -N becomes 128+N, Ctrl-C 130); its own pre-launch errors
    print 'tokenscope outcome:' on stderr."""
    home = sources.hermes_home(args.home)
    if args.outcome == 'set-profile':
        try:
            set_profile(home, args.id, args.profile)
        except (ValueError, OSError) as e:
            print(f'tokenscope outcome: {e}', file=sys.stderr)
            return 3
        print(f"{', '.join(dict.fromkeys(args.id))}: profile {args.profile}")
        return 0
    rec = dict(kind=args.kind, session=args.session, replace=args.replace, profile=args.profile)
    try:
        rec['labels'] = _labels(args.label) or None
        if args.outcome == 'record':
            rec.update(score=args.score, start=args.start, end=args.end)
            if args.score is not None:
                try:
                    rec['score'] = float(args.score)
                except ValueError:
                    raise ValueError('score must be a finite number in [0, 1]') from None
            o, note = _record(home, args.id, args.passed, rec)
            print(f"recorded {o['id']}: {'passed' if o['passed'] else 'failed'}")
            if note:
                print(note, file=sys.stderr)
            return 0
        cmd = args.cmd[1:] if args.cmd[:1] == ['--'] else args.cmd
        if not cmd:
            raise ValueError('no command given: tokenscope outcome run [options] -- CMD [ARGS...]')
        id_ = args.id or f"run-{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
        _extras(None, rec['kind'], rec['labels'])  # fail before running anything
        if not identifier(id_) or (args.session and not identifier(args.session)):
            raise ValueError('id and session must be identifiers')
        if args.profile is not None:
            _check_profile(args.session, args.profile)
        exe = shutil.which(cmd[0])
        if exe and _is_windows() and exe.lower().endswith(('.bat', '.cmd')):
            raise ValueError(f'{cmd[0]} resolves to a batch file, which cmd.exe would parse (argument injection); '
                             f'refused. Run it explicitly: tokenscope outcome run -- cmd /c {cmd[0]} ...')
        if not args.replace and id_recorded(home, id_):
            raise FileExistsError(id_)  # before the command runs, not after
    except ValueError as e:
        print(f'tokenscope outcome: {e}', file=sys.stderr)
        return 3
    except FileExistsError:
        print(f'tokenscope outcome: id {args.id or id_!r} already recorded; use --replace to overwrite it', file=sys.stderr)
        return 2
    except OSError as e:
        print(f'tokenscope outcome: cannot write the store ({type(e).__name__}: {e})', file=sys.stderr)
        return 3
    start = time.time()
    if exe is None:
        print(f'tokenscope outcome: command not found: {cmd[0]}', file=sys.stderr)
        code = 127
    else:
        try:
            code = subprocess.call([exe, *cmd[1:]], env=child_env())
            if code < 0:  # POSIX: killed by signal -code
                code = 128 - code
        except KeyboardInterrupt:
            code = 130
        except OSError as e:
            print(f'tokenscope outcome: cannot run {cmd[0]}: {type(e).__name__}', file=sys.stderr)
            code = 126
    try:
        win = {} if args.session else dict(start=start, end=time.time())
        o, note = _record(home, id_, code == 0, rec, **win)
        print(f"tokenscope outcome: recorded {o['id']}: {'passed' if o['passed'] else 'failed'} (exit {code})", file=sys.stderr)
        if note:
            print(note, file=sys.stderr)
    except (ValueError, FileExistsError, OSError) as e:  # the command's own exit code still wins
        print(f'tokenscope outcome: result not recorded ({type(e).__name__}: {e})', file=sys.stderr)
    return code


def run(args):
    from . import capture, refresh  # they load the history

    home = sources.hermes_home(args.home)
    try:
        if args.since is not None and args.results:
            raise InputError('--since filters the outcome store; it cannot be combined with --results')
        # a result file with either is refused, so these are counts here too
        tasks, stats = ((load_tasks(args.results, args.format), dict(duplicates_ignored=0, unreadable_lines=0)) if args.results
                        else load_store(home, args.since))
        base_tasks = load_tasks(args.baseline, args.format) if args.baseline else None
        sources.require_readable(home)
    except (InputError, sqlite3.DatabaseError) as e:
        print(f'tokenscope outcomes: {e}', file=sys.stderr)
        return 3
    mult = sources.load_config(home).get('multipliers') or {}
    rows, meta = sources.load_attempts(home), sources.load_sessions(home)  # all profiles: delegation crosses them
    gaps = capture.load(home, rows, mult)
    deleted = Deleted.load(home)
    cur, base = (join(ts, rows, meta, mult, args.profile, gaps, deleted) if ts else [] for ts in (tasks, base_tasks))
    since = None if args.since is None else time.time() - args.since * 86400
    data = dict(report(cur, args.seed, args.resamples), use=use_split([*cur, *base], rows, meta, mult, since), **stats)
    for u in data['unjoined_tasks']:
        if u.get('profiles'):
            u['settle'] = NAME_IN_FILE if args.results else f"`tokenscope outcome set-profile --id {u['id']} --profile NAME`"
    if base_tasks:
        data['baseline'] = paired(base, cur, args.seed, args.resamples, stats.get('damaged') or refresh.missing(refresh.behind(args)))
    if args.group_by:
        data['group_by'] = grouped(cur, args.group_by, args.seed, args.resamples)
    from . import health

    used = {k[0] for t in [*cur, *base] for k in t['rowbounds']}
    tied = {k for t in [*cur, *base] for k in t['rowbounds']}
    data['capture'] = capture.beside(home, used, min((r['started_at'] for r in rows if _key(r) in tied), default=None))
    data, text = health.stamp(data, render(data, data.get('baseline'), args.since), home, args.profile, since)
    print(json.dumps(data, indent=2) if args.json else text)
    return 0
