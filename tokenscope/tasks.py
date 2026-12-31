"""`tokenscope task define|bind|unbind|show`: one task across agents, sessions and ledgers (docs/v2-attribution.md).

A task is an identifier with an optional parent and project. Bindings say which recorded calls belong to it. Both are lines
in <home>/tokenscope/tasks.jsonl, beside the outcome store: a ledger covers one profile or agent, a task several. Bindings
already in a ledger (`task_bindings`, written by core.bind_task and by SDK events with a `task_id`) are read as well.

Invariants: identifiers and times only; every joined call is explicit or inferred; a call that unrelated tasks claim goes to
none of them; a total counts each call once; what may be missing takes away the upper end (docs/measurement.md).
"""

import datetime
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import attrib, outcomes, projects, sources
from .core import RESERVED_TASKS, TASK, _integer, identifier, reader, task_name
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .measure import UNBOUNDED, add, from_transcript, model_of, public, session_meta, span_text, tally, usage_known
from .measure import shared_ids as _shared

SCHEMA = 'tokenscope.task.v1'
STORE = ('tokenscope', 'tasks.jsonl')
MAX_EVENTS = 1000  # calls named by one binding
DEFINITION = ('parent', 'project')
BINDING = ('profile', 'session', 'start', 'end', 'events', 'attempt', 'agent_version', 'config_version')
DELEGATED = ('delegation', 'delegation_by_time')


class Unknown(LookupError):
    """No task, or no binding, has this id."""


def _id(value, name):
    if identifier(value) is None:
        raise ValueError(f'{name} must be an identifier (letters, digits, _.:/@+-; no free text)')
    return value


def _task_id(value, name='task'):
    if task_name(_id(value, name)) is None:
        raise ValueError(f"{name} must not start with {', '.join(RESERVED_TASKS)}")
    return value


def _definition(parent=None, project=None):
    return dict(parent=None if parent is None else _task_id(parent, 'parent'),
                project=None if project is None else _id(project, 'project'))


def _binding(profile=None, session=None, start=None, end=None, events=None, attempt=None, agent_version=None, config_version=None):
    """The checked selector of a binding: named calls, a session or part of one, or everything a profile did in a period."""
    b = dict(profile=_id(profile, 'profile'))
    for name, value in (('session', session), ('agent_version', agent_version), ('config_version', config_version)):
        b[name] = None if value is None else _id(value, name)
    for name, value in (('start', start), ('end', end)):
        try:
            b[name] = None if value is None else outcomes._ts(value)
        except ValueError:
            raise ValueError(f'bad {name} (epoch seconds or ISO-8601)') from None
    if attempt is not None and not _integer(attempt):
        raise ValueError('attempt must be a whole number from 1')
    b.update(attempt=attempt, events=None)
    if events is not None:
        if session is not None or start is not None or end is not None:
            raise ValueError('name calls, or a session or period, not both')
        if type(events) not in (list, tuple) or not 0 < len(events) <= MAX_EVENTS:
            raise ValueError(f'events must be a list of 1 to {MAX_EVENTS} event ids')
        b['events'] = sorted({_id(e, 'event id') for e in events})
    elif session is None and (start is None or end is None):
        raise ValueError('name a session, calls, or a period with both a start and an end')
    if None not in (b['start'], b['end']) and b['end'] <= b['start']:
        raise ValueError('end must be after start (a period runs up to, not including, its end)')
    return b


def _binding_id(task, b):
    """The same binding always has the same id, so recording it twice counts it once."""
    return 'b' + hashlib.sha256(json.dumps([task, *(b[k] for k in BINDING)]).encode()).hexdigest()[:12]


class Store:
    """What the lines of the store say in order: {task: definition}, {binding id: binding}, and how many lines were torn."""

    def __init__(self, lines=()):
        self.tasks, self.bindings, self.torn = {}, {}, 0
        for n, line in enumerate(lines, 1):
            if not line.strip():
                continue
            if not outcomes._is_json(line):  # a crash in the middle of an append
                self.torn += 1
                continue
            try:
                self._apply(json.loads(line))
            except (ValueError, TypeError, KeyError, AttributeError) as e:
                raise outcomes.InputError(f'line {n} of the task store: {e if type(e) is ValueError else "not a task record"}') from None

    def _apply(self, o):
        o = o.copy()
        op, at = o.pop('op'), o.pop('recorded_at', None)
        if op == 'unbind':
            self.bindings.pop(o['id'], None)
        elif op == 'define':
            task = _task_id(o.pop('task'))
            self.tasks[task] = _definition(**o)
        elif op == 'bind':
            task = _task_id(o.pop('task'))
            b = _binding(**o)
            self.bindings[_binding_id(task, b)] = dict(b, task=task, recorded_at=at)
        else:
            raise ValueError('unknown record; a newer tokenscope may have written it')

    def parents(self):
        """({task: parent}, tasks whose parents form a loop). A loop can only come from an edit by hand; its links are dropped."""
        up = {t: d['parent'] for t, d in self.tasks.items() if d['parent']}
        loop = {t for t in up if t in _above(up, up[t])}
        return {t: p for t, p in up.items() if t not in loop}, sorted(loop)


def _above(up, task):
    """`task` and every task above it."""
    seen = []
    while task is not None and task not in seen:
        seen.append(task)
        task = up.get(task)
    return seen


def store_path(home):
    return Path(home).joinpath(*STORE)


def load(home):
    return Store(outcomes._store_lines(store_path(home)))


def _write(home, change):
    """Append the record `change(store)` returns, if any, under the store's lock. Returns whether something was written."""
    path = store_path(home)
    outcomes._prepare(path)
    with outcomes._locked(path):
        o = change(load(home))
        if o is None:
            return False
        o = {k: v for k, v in o.items() if v is not None}
        o['recorded_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        outcomes._append(path, json.dumps(o, separators=(',', ':')))
    return True


def define(task, parent=None, project=None, home=None, replace=False):
    """Record a task. True when something was written: repeating a definition, or leaving a field out, changes nothing.
    FileExistsError when it contradicts the recorded one (unless `replace`); ValueError for a loop of parents."""
    _task_id(task)
    new = _definition(parent, project)

    def change(store):
        old = store.tasks.get(task)
        want = new
        if old and not replace:
            if any(new[k] is not None and old[k] not in (None, new[k]) for k in DEFINITION):
                raise FileExistsError(task)
            want = {k: old[k] if new[k] is None else new[k] for k in DEFINITION}
        if want['parent'] and task in _above({t: d['parent'] for t, d in store.tasks.items() if t != task}, want['parent']):
            raise ValueError('a task cannot be its own parent, directly or through others')
        return None if old == want else dict(op='define', task=task, **want)
    return _write(sources.hermes_home(home), change)


def bind(task, profile, session=None, start=None, end=None, events=None, attempt=None, agent_version=None, config_version=None,
         home=None):
    """Say which recorded calls of `profile` (as reports name it: 'default', 'agent:codex') belong to `task`. Applies to past
    and future calls. Returns the binding's id; repeating a binding changes nothing."""
    _task_id(task)
    b = _binding(profile, session, start, end, events, attempt, agent_version, config_version)
    id_ = _binding_id(task, b)
    _write(sources.hermes_home(home), lambda store: None if id_ in store.bindings else dict(op='bind', task=task, **b))
    return id_


def unbind(id_, home=None):
    """Withdraw a binding. Unknown when there is none with this id."""
    _id(id_, 'binding')

    def change(store):
        if id_ not in store.bindings:
            raise Unknown(id_)
        return dict(op='unbind', id=id_)
    _write(sources.hermes_home(home), change)


def ledger_bindings(home):
    """{(profile, hermes_task_id): task} from every ledger: core.bind_task and SDK events that carried a task_id."""
    out = {}
    for name, d in sources.profile_dirs(Path(home)):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is not None:
                    out.update({(name, k): t for k, t in db.execute('SELECT hermes_task_id, task_id FROM task_bindings')})
        except (OSError, sqlite3.Error):
            continue  # sources.unreadable names it
    return out


def _covers(b, at):
    return at is not None and (b['start'] is None or b['start'] <= at) and (b['end'] is None or at < b['end'])


def _whole(b):
    return b['start'] is None and b['end'] is None


def claims(bindings, in_ledger, rows, meta):
    """{row key: (explicit?, [(task, basis, binding id or None)])} for every call that something ties to a task.

    The nearest statement counts. A call that is named itself, or lies in the named (part of a) session, is taken from that
    alone. Otherwise its session follows the closest session above it, by recorded parents, that has a binding: explicit when
    that session is bound whole, inferred when only a part is and the child began in it. A period of a profile without a
    session is always inferred, and only decides about calls that no explicit binding covers."""
    calls, sessions, periods, first, owners = defaultdict(list), defaultdict(list), defaultdict(list), {}, defaultdict(set)
    for id_, b in bindings.items():
        if b['events']:
            for e in b['events']:
                calls[b['profile'], e].append((id_, b))
        elif b['session']:
            sessions[b['session']].append((id_, b))
        else:
            periods[b['profile']].append((id_, b))
    for r in rows:
        if r['session_id']:
            owners[r['session_id']].add(r['profile'])
            first.setdefault((r['profile'], r['session_id']), r['started_at'])  # rows come in time order
    listed, known = outcomes._listed(meta), {}

    def delegated(sid, profile):
        """(explicit, inferred) claims on a session through the ones that delegated it."""
        seen = set()
        while sid not in seen:
            seen.add(sid)
            up = outcomes._parents(sid, profile, meta, listed, owners)
            up = next(iter(up)) if len(up) == 1 else None
            if up is None or len(owners.get(up, ())) > 1 or len(listed.get(up, ())) > 1:
                break  # none, or it is not known which session that is: see _missing
            lives = owners.get(up) or listed.get(up) or ()
            own = (meta.get((profile, sid)) or meta.get(sid) or {}).get('started')
            began = first.get((profile, sid)) if own is None else own
            mine = [(id_, b) for id_, b in sessions.get(up, ()) if not lives or b['profile'] in lives]
            sure = [(b['task'], 'delegation', id_) for id_, b in mine if _whole(b)]
            maybe = [(b['task'], 'delegation_by_time', id_) for id_, b in mine if not _whole(b) and _covers(b, began)]
            if sure or maybe:
                return sure, maybe
            sid, profile = up, next(iter(lives), None)
        return [], []

    out = {}
    for r in rows:
        key, sid = (r['profile'], r['event_id']), r['session_id']
        sure = [(b['task'], 'call', id_) for id_, b in calls.get(key, ())]
        task = in_ledger.get((r['profile'], r['hermes_task_id']))
        if task is not None:
            sure.append((task, 'ledger', None))
        maybe = []
        if sid:
            sure += [(b['task'], 'session', id_) for id_, b in sessions.get(sid, ())
                     if b['profile'] == r['profile'] and _covers(b, r['started_at'])]
            if not sure:
                if (r['profile'], sid) not in known:
                    known[r['profile'], sid] = delegated(sid, r['profile'])
                sure, maybe = known[r['profile'], sid]
        if not sure:
            maybe = maybe + [(b['task'], 'time', id_) for id_, b in periods.get(r['profile'], ()) if _covers(b, r['started_at'])]
        if sure or maybe:
            out[key] = bool(sure), sure or maybe
    return out


def _lowest(tasks, up):
    """The claiming tasks that are not above another one: a call of a subtask is a call of its parent, so that is no conflict."""
    over = {a for t in tasks for a in _above(up, t)[1:]}
    return sorted(set(tasks) - over)


def _one(values):
    """The one value given, or None when none was or they differ; and whether they differ."""
    values = {v for v in values if v is not None}
    return (next(iter(values)) if len(values) == 1 else None), len(values) > 1


class _Part:
    """The cost of a set of calls."""

    def __init__(self, rows, meta, multipliers):
        self.rows = {(r['profile'], r['event_id']): r for r in rows}
        self.price = lambda r: attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta)

    def bounds(self, keys):
        return add(self.price(self.rows[k]) for k in keys)

    def __call__(self, keys, bounds=None):
        rows = [self.rows[k] for k in keys]
        known = [self.price(r)[0] for r in rows if usage_known(r)]
        return dict(calls=len(rows), failed_calls=sum(r['outcome'] == 'failed' for r in rows),
                    retried_calls=tally(None if r['retry_count'] is None else r['retry_count'] > 0 for r in rows)[0],
                    unknown_usage_calls=len(rows) - len(known), weighted=round(sum(known), 2) if known or not rows else None,
                    weighted_bounds=public(self.bounds(keys) if bounds is None else bounds))


def _calls_gone(deleted, profile, hid, seen, meta, at_once):
    """May calls of this task id be among the deleted ones? `seen`: {(profile, session id): first call left}. `at_once`: the binding was
    stored with the calls (an SDK event), so a deleted one was noted with it. One made later says nothing of the calls gone by then."""
    named = {k: at for k, at in seen.items() if k[1]}
    return bool(deleted.of(profile, TASK + hid) or any(deleted.maybe(profile, outcomes._started(meta, k), at) for k, at in seen.items())
                or not at_once and outcomes._deleted_from(named, meta, deleted))


def _missing(home, store, mine, ties, claimed, rows, meta, deleted):
    """Why the calls tied to the task may not be all of it, one sentence each. Any of them takes away the upper end."""
    why = [f'the ledger of {p} could not be read' for p in sources.unreadable(home)]
    if store.torn:
        why.append(f'{store.torn} unreadable lines in the task store: each could be a binding')
    by_key, first = {(r['profile'], r['event_id']): r for r in rows}, {}
    of_session, of_profile, of_tie = defaultdict(list), defaultdict(list), defaultdict(dict)
    for r in rows:
        first.setdefault(r['profile'], r['started_at'])
        of_session[r['profile'], r['session_id']].append(r['started_at'])
        of_profile[r['profile']].append(r['started_at'])
        if (r['profile'], r['hermes_task_id']) in ties:
            of_tie[r['profile'], r['hermes_task_id']].setdefault((r['profile'], r['session_id']), r['started_at'])
    sids = sorted({b['session'] for b in mine.values() if b['session']})
    joined = {t['id']: t for t in outcomes.join([outcomes._task(s, False, s) for s in sids], rows, meta, deleted=deleted)} if sids else {}
    loose = [r['started_at'] for k, r in by_key.items() if outcomes.sessionless(r) and not claimed.get(k, (False,))[0]]
    for id_, b in mine.items():
        if b['events']:
            gone = sum((b['profile'], e) not in by_key for e in b['events'])
            if gone:
                why.append(f'{id_}: {gone} of {len(b["events"])} named calls are not in the ledger')
            continue
        times = of_session.get((b['profile'], b['session']), ()) if b['session'] else of_profile.get(b['profile'], ())
        if not any(_covers(b, at) for at in times):
            why.append(f'{id_}: no recorded call matches')
            continue
        begun_before = b['start'] is None or b['start'] < first[b['profile']]
        if b['session']:
            t = joined[b['session']]
            first_gone, _, last_gone = t['deleted'] or (UNBOUNDED, 0, -UNBOUNDED)
            if t['unjoined'] == 'session id used by more than one profile':
                why.append(f'{id_}: several profiles use this session id, so work it delegated cannot be placed')
            elif ((b['start'] is None or b['start'] <= last_gone) and (b['end'] is None or (first_gone or 0) < b['end'])) and t['deleted']:
                why.append(f'{id_}: calls of this session, or of one it delegated, {outcomes.GONE}')
            elif t['lost_session']:
                why.append(f'{id_}: calls of this session, or of one it delegated, are not in the ledger')
            elif begun_before and t['covered'] in (False, outcomes.MAYBE):
                why.append(f'{id_}: the session may have begun before the record of its profile')
            lo = min(times) - outcomes.EARLY_S if b['start'] is None else b['start']
            if any(lo <= at < (UNBOUNDED if b['end'] is None else b['end']) for at in loose):
                why.append(f'{id_}: calls without a session id were made meanwhile, and may belong to it')
        elif begun_before:
            why.append(f'{id_}: the period begins before the record of {b["profile"]}')
    for (profile, hid), task in sorted(ties.items()):
        seen = of_tie.get((profile, hid))
        if not seen:
            why.append(f'{task}: a binding in the ledger of {profile} has no calls left')
        elif _calls_gone(deleted, profile, hid, seen, meta, hid == task):
            why.append(f'{task}: calls bound to it in the ledger of {profile} {outcomes.GONE}')
        elif outcomes._covered(seen, meta, first) in (False, outcomes.MAYBE):
            why.append(f'{task}: it may have begun before the record of {profile}')
    return why


def _outcomes(home):
    """({task: [outcome]}, why the store supports no conclusion or None, could it be read?). An outcome belongs to the task
    whose id it has, or that its label `task_id` names."""
    try:
        found, stats = outcomes.load_store(Path(home))
    except outcomes.NoOutcomes as e:
        return {}, e.damaged, True
    except outcomes.InputError as e:
        return {}, str(e), False
    out = defaultdict(list)
    for o in found:
        out[(o['labels'] or {}).get('task_id', o['id'])].append(o)
    return out, stats.get('damaged'), True


def _verdict(found, readable):
    """The state of a task from its own outcomes. One about a single attempt (label `attempt`) does not decide the task."""
    if not readable:
        return 'unavailable'
    said = {o['passed'] for o in found if 'attempt' not in (o['labels'] or {})}
    return 'not_recorded' if not said else 'mixed' if len(said) > 1 else 'passed' if said.pop() else 'failed'


def _project(own, keys, part, meta):
    """The project the task was given, else the one state.db shows for all of its calls (inferred)."""
    sessions = {(r['profile'], r['session_id']) for r in (part.rows[k] for k in keys) if r['session_id']}
    shared = _shared({(r['profile'], r['session_id']) for r in part.rows.values() if r['session_id']})
    folders, seen, silent = projects.of(meta), {}, 0
    for key in sessions:
        m = session_meta(meta, key, shared)
        if m is None:
            silent += 1
        else:
            p = folders.project(m)
            seen[p.id] = min(p, seen.get(p.id, p), key=lambda x: x.sort)
    loose = any(not part.rows[k]['session_id'] for k in keys)
    shown = projects.labels(seen.values())
    names = sorted(shown.get(p.id, p.name) for p in seen.values())
    alone = names[0] if len(seen) == 1 and not silent and not loose else None
    return dict(name=own or alone, id=folders.public(*seen.values()) if alone and not own else None,
                source='explicit' if own else 'inferred' if alone else 'unknown', seen=names,
                sessions_without_project=silent)


def report(home, task, multipliers=None):
    """The whole cost of `task` and its subtasks. Unknown when nothing names the task."""
    home = Path(home)
    store, in_ledger = load(home), ledger_bindings(home)
    up, loop = store.parents()
    if task not in {*store.tasks, *up.values(), *(b['task'] for b in store.bindings.values()), *in_ledger.values()}:
        raise Unknown(task)
    rows, meta = sources.load_attempts(home), sources.load_sessions(home)
    part, kids = _Part(rows, meta, multipliers), defaultdict(list)
    for t in sorted(up):
        kids[up[t]].append(t)
    tree, todo = {}, [(task, 0)]
    while todo:  # depth first, in the order they are shown
        t, depth = todo.pop()
        tree[t] = depth
        todo += [(k, depth + 1) for k in reversed(kids[t])]
    above, claimed = set(_above(up, task)), claims(store.bindings, in_ledger, rows, meta)

    sure, maybe, disputed = [], [], []
    own, attempts, used, conflicts = (defaultdict(list) for _ in range(4))
    version_conflicts = attempt_conflicts = 0
    for key, (explicit, tied) in claimed.items():
        names = {t for t, *_ in tied}
        if not names & tree.keys():
            continue
        low = _lowest(names, up)
        if names - tree.keys() - above:  # an unrelated task claims the call too
            disputed.append(key)
            conflicts[tuple(low), False].append(key)
            continue
        (sure if explicit else maybe).append(key)
        if len(low) > 1:
            conflicts[tuple(low), True].append(key)
        owner = low[0] if len(low) == 1 else None
        own[owner].append(key)
        attempt, clash = _one(store.bindings[id_]['attempt'] for t, _, id_ in tied if id_ and t == owner)
        attempt_conflicts += clash
        attempts[owner, attempt].append(key)
        # a version was given for the session or calls that were named, not for what they delegated to another agent
        said = [store.bindings[id_] for _, basis, id_ in tied if id_ and basis in ('call', 'session')]
        (agent, a), (config, c) = _one(b['agent_version'] for b in said), _one(b['config_version'] for b in said)
        version_conflicts += a or c
        used[key[0], model_of(part.rows[key], meta), agent, config].append(key)

    mine = {id_: b for id_, b in store.bindings.items() if b['task'] in tree}
    why = _missing(home, store, mine, {k: t for k, t in in_ledger.items() if t in tree}, claimed, rows, meta, outcomes.Deleted.load(home))
    every = sure + maybe
    if not every and not disputed and not why:
        why.append('no recorded call is bound to the task')
    by_time = maybe or any(not b['session'] and not b['events'] for b in mine.values())
    least, most = part.bounds(sure)[0], part.bounds(every + disputed)[1]
    total = part(every, (least, UNBOUNDED if why or by_time else most))
    if not every:
        total['weighted'] = None  # nothing is known to belong to it, which is not a cost of 0
    total['lower_bound'] = total['weighted_bounds'][1] is None and not maybe

    results, damaged, readable = _outcomes(home)
    order = {t: i for i, t in enumerate(tree)}
    agents = sorted({k[0] for k in every if k[0].startswith('agent:')})
    counts = Counter((id_, basis in DELEGATED) for _, tied in claimed.values() for _, basis, id_ in tied)
    return dict(
        schema=SCHEMA, label=LABEL, note='weighted proxy units, not money; inferred calls may be other work and support no claim',
        task=task, parent=up.get(task), defined=task in store.tasks, outcome=_verdict(results.get(task, ()), readable),
        project=_project((store.tasks.get(task) or {}).get('project'), every, part, meta),
        total=total, explicit=part(sure), inferred=part(maybe), conflicting=part(disputed), incomplete=why,
        tasks=[dict(task=t, parent=up.get(t), depth=d, defined=t in store.tasks, project=(store.tasks.get(t) or {}).get('project'),
                    outcome=_verdict(results.get(t, ()), readable), own=part(own[t])) for t, d in tree.items()],
        shared_by_subtasks=part(own[None]),
        attempts=[dict(task=t, attempt=n, **part(keys)) for (t, n), keys in
                  sorted(attempts.items(), key=lambda x: (order.get(x[0][0], len(order)), x[0][1] or 0))],
        attempt_conflicts=attempt_conflicts,
        used=[dict(profile=p, model=m, agent_version=a, config_version=c, **part(keys)) for (p, m, a, c), keys in
              sorted(used.items(), key=lambda x: [v or '' for v in x[0]])],
        version_conflicts=version_conflicts,
        conflicts=[dict(tasks=list(names), in_total=counted, **part(keys)) for (names, counted), keys in sorted(conflicts.items())],
        outcomes=[dict(task=t, id=o['id'], passed=o['passed'], kind=o['kind'], score=o['score'],
                       attempt=(o['labels'] or {}).get('attempt')) for t in tree for o in results.get(t, ())],
        outcomes_problem=damaged,
        bindings=[dict(id=id_, task=b['task'], profile=b['profile'], session=b['session'] and sources.sid8(b['session']),
                       start=b['start'], end=b['end'], named_calls=b['events'] and len(b['events']), attempt=b['attempt'],
                       agent_version=b['agent_version'], config_version=b['config_version'], calls=counts[id_, False],
                       delegated_calls=counts[id_, True]) for id_, b in sorted(mine.items())],
        parent_loop=loop,
        unavailable=dict(  # what the sources do not record, so no figure above can show it
            failed_calls=sorted({k[0] for k in every if from_transcript(k[1])}),
            delegation=[p for p in agents if not all((session_meta(meta, (p, part.rows[k]['session_id']), ()) or {}).get('parent_known')
                                                     for k in every if k[0] == p)]))


def _line(p):
    """One set of calls in words. The calls that did not report their usage are counted, never priced as 0."""
    extra = ''.join(f', {p[k]:,} {what}' for k, what in (('failed_calls', 'failed'), ('unknown_usage_calls', 'of unknown usage')) if p[k])
    lo, hi = p['weighted_bounds']
    exact = hi is not None and hi - lo <= 1 and p['weighted'] is not None  # the ends are rounded outwards
    return f"{format(round(p['weighted']), ',') if exact else span_text((lo, hi))} ({p['calls']:,} calls{extra})"


OUTCOME_TEXT = dict(not_recorded='no outcome recorded', unavailable='outcomes could not be read', mixed='mixed: its outcomes disagree')


def _outcome_text(state):
    return OUTCOME_TEXT.get(state, state)


def _binding_text(b):
    what = (f"{b['named_calls']} named calls" if b['named_calls'] else f"session {b['session']}" if b['session'] else 'by time only')
    return (f"binding {b['id']}: {b['task']} <- {b['profile']} {what}" + (', part' if b['session'] and (b['start'], b['end']) != (None, None) else '')
            + f", {b['calls']:,} calls" + (f" and {b['delegated_calls']:,} delegated" if b['delegated_calls'] else ''))


def render(r):
    project, missing = r['project'], r['unavailable']
    lines = [f"tokenscope task {r['task']}: weighted proxy units, not money ({r['label']})",
             f"outcome: {_outcome_text(r['outcome'])}; project: {project['name'] or 'unknown'}"
             + (f" ({project['source']})" if project['name'] else '') + (f"; subtask of {r['parent']}" if r['parent'] else ''),
             f"total with subtasks: {_line(r['total'])}", f"  explicit: {_line(r['explicit'])}"]
    if r['inferred']['calls']:
        lines.append(f"  inferred, may be other work: {_line(r['inferred'])}")
    if r['conflicting']['calls']:
        lines.append(f"  also claimed by an unrelated task, not in the total: {_line(r['conflicting'])}")
    if len(r['tasks']) > 1:
        lines += ['own calls of each task:'] + [
            f"  {'  ' * t['depth']}{t['task']}: {_line(t['own'])}; {_outcome_text(t['outcome'])}" for t in r['tasks']]
        if r['shared_by_subtasks']['calls']:
            lines.append(f"  claimed by several of them, counted once: {_line(r['shared_by_subtasks'])}")
    if any(a['attempt'] for a in r['attempts']):
        lines += ['attempts:'] + [f"  {a['task'] or 'several tasks'}, {'attempt ' + str(a['attempt']) if a['attempt'] else 'attempt not given'}: {_line(a)}"
                                  for a in r['attempts']]
    if r['used']:
        lines += ['agents and models:'] + [
            f"  {u['profile']}, {u['model'] or 'model not recorded'}, agent version {u['agent_version'] or 'not given'}, "
            f"configuration {u['config_version'] or 'not given'}: {_line(u)}" for u in r['used']]
    lines += [f"outcome {o['id']} of {o['task']}: {'passed' if o['passed'] else 'failed'}" + (f", attempt {o['attempt']}" if o['attempt'] else '')
              + (f", {o['kind']}" if o['kind'] else '') for o in r['outcomes']]
    lines += [f"conflict: {', '.join(c['tasks'])} claim the same {c['calls']:,} calls ({'counted once' if c['in_total'] else 'not in the total'})"
              for c in r['conflicts']]
    lines += [f'{r[k]:,} calls have bindings that disagree on the {what}: shown as not given' for k, what in (
        ('attempt_conflicts', 'attempt'), ('version_conflicts', 'agent or configuration version')) if r[k]]
    if r['parent_loop']:
        lines.append(f"parents form a loop, so these have none here: {', '.join(r['parent_loop'])}")
    lines += [f'may be incomplete: {w}' for w in r['incomplete']]
    if r['outcomes_problem']:
        lines.append(f"outcome store: {r['outcomes_problem']}")
    if missing['failed_calls']:
        lines.append(f"not available: failed calls of {', '.join(missing['failed_calls'])} (its transcripts do not show them)")
    if missing['delegation']:
        lines.append(f"not available: which session started which, for some or all of {', '.join(missing['delegation'])}; bind a sub-agent's own session to count it")
    return '\n'.join(lines + [_binding_text(b) for b in r['bindings']])


def run(args):
    """CLI: exit 0 done, 2 the definition contradicts the recorded one, 3 invalid input, unknown task or unusable store."""
    home = sources.hermes_home(args.home)
    try:
        if args.action == 'define':
            new = define(args.task_id, args.parent, args.project, home, args.replace)
            print(f"{'defined' if new else 'already defined'} {args.task_id}")
        elif args.action == 'bind':
            print('bound ' + bind(args.task_id, args.profile, args.session, args.start, args.end, args.call, args.attempt,
                                  args.agent_version, args.config_version, home))
        elif args.action == 'unbind':
            unbind(args.binding, home)
            print(f'withdrew {args.binding}')
        else:
            data = report(home, args.task_id, sources.load_config(home).get('multipliers') or {})
            from . import health

            data, text = health.stamp(data, None if args.json else render(data), home)  # a task spans ledgers
            print(json.dumps(data, indent=2) if args.json else text)
        return 0
    except FileExistsError:
        print(f'tokenscope task: {args.task_id} has another parent or project; use --replace to change it', file=sys.stderr)
        return 2
    except Unknown as e:
        print(f"tokenscope task: no {'binding' if args.action == 'unbind' else 'task'} {e} is recorded", file=sys.stderr)
    except ValueError as e:  # outcomes.InputError included
        print(f'tokenscope task: {e}', file=sys.stderr)
    except OSError as e:
        print(f'tokenscope task: cannot use the task store ({type(e).__name__})', file=sys.stderr)
    return 3
