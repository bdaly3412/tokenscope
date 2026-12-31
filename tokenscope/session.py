"""`tokenscope session ID`: why one session was heavy (docs/session.md). Read-only, local, no model calls.

It adds no calculation of its own where a report has one: usage, the largest prompt and rebuilds are the entry that `sessions`
and the dashboard show (breakdown.py), the split of a session into contexts and what entered each prompt are `composition`'s,
files read again and the first thing to look at are the rules of `waste`. A session is read whole, not cut at a window. Only
the records of this session are read, so it stays quick on a large home. Names, sizes and counts leave here, never text, a
path or a full id."""

import json
import sys
import time
from collections import defaultdict

from . import attrib, breakdown, composition, health, measure, sources, summary
from .measure import plural
from .profile import fit

SCHEMA = 'tokenscope.session.v1'
LATEST = 'latest'
DAY = 86400
SHOWN = 8  # candidates an error names
FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
NOT_NAMED = 'measured growth minus the estimate of what entered: messages, replies and the error of the estimate'
CHILD = ('calls', 'failed_calls', 'weighted', 'weighted_unknown_rows', 'weighted_bounds', 'peak_prompt_tokens')
INSIDE = "a subagent's calls are part of this session and of its total"
APART = 'each is a session of its own, and its usage is not in the total of this one'
REASONS = {'sdk': 'SDK and OTLP events carry token counts, not tool output'}


class Unclear(Exception):
    """No one session has this id. The message names the candidates."""


# ---- which session ---------------------------------------------------------------------------------------------------

def label(key):
    """How an error names a session, in a form that `find` takes: PROFILE/ID, with the short id `sessions` prints."""
    return f'{key[0]}/{sources.sid8(key[1])}'


def _listed(keys, index):
    keys = sorted(keys, key=lambda k: (-(index[k]['last'] or 0), k))
    lines = [f"  {label(k)}  {index[k]['calls']:,} calls, last {_when(index[k]['last'])}" for k in keys[:SHOWN]]
    return '\n'.join(lines + ([f'  and {len(keys) - SHOWN:,} more'] if len(keys) > SHOWN else []))


def find(index, wanted):
    """The (profile, session id) that `wanted` names: the agent's own id, the short id or its start, either one also after
    `PROFILE/`, or `latest`. Raises Unclear when it names none or several."""
    if not index:
        raise Unclear('no call here names a session')
    hits = [k for k in index if wanted in (k[1], f'{k[0]}/{k[1]}')]
    if not hits and wanted == LATEST:
        newest = max((v['last'] for v in index.values() if v['last'] is not None), default=None)
        hits = [k for k, v in index.items() if newest is not None and v['last'] == newest]
        if len(hits) > 1:
            raise Unclear(f'{len(hits)} sessions share the newest call time; name one of them:\n{_listed(hits, index)}')
    if not hits:
        profile, _, short = wanted.rpartition('/')
        hits = [k for k in index if short and profile in ('', k[0]) and sources.sid8(k[1]).startswith(short.lower())]
    if not hits:
        raise Unclear(f'no session {wanted!r}. Give the short id that `tokenscope sessions` prints, or the full id the agent uses. '
                      f'The newest sessions:\n{_listed(index, index)}')
    if len(hits) > 1:
        raise Unclear(f'{wanted!r} names {len(hits)} sessions; name one of them:\n{_listed(hits, index)}')
    if index[hits[0]]['first'] is None:
        raise Unclear(f"none of the {index[hits[0]]['undated']:,} calls of {label(hits[0])} has a usable start time, so they have no order")
    return hits[0]


# ---- loading ---------------------------------------------------------------------------------------------------------

def _within(index, key, until):
    """The sessions of this agent that began while the session ran or up to a day after: it cannot have started another."""
    return {s for (p, s), v in index.items() if p == key[0] and s != key[1] and v['first'] is not None
            and index[key]['first'] <= v['first'] <= until + DAY}


def _descend(key, index, meta):
    """[(session key, levels below)] of the sessions that name this one as their parent, or one of those."""
    shared = measure.shared_ids(index)
    several = shared | measure.shared_ids(k for k in meta if isinstance(k, tuple))
    name = lambda k: k if k[1] in several else k[1]  # noqa: E731 - as attrib.tree_ids: no work of two profiles is joined by an id
    kids = defaultdict(list)
    for k in index:
        m = measure.session_meta(meta, k, shared)
        if m and m.get('parent') and m.get('profile') is not None:  # None: two profiles disagree, so whose parent it is, is not known
            kids[name((m['profile'], m['parent']))].append(k)
    out, seen, level, depth = [], {key}, [key], 0
    while level:
        depth += 1
        level = list(dict.fromkeys(k for up in level for k in kids[name(up)] if k not in seen))
        seen.update(level)
        out += [(k, depth) for k in level]
    return out


def _family(home, key, index):
    """(session metadata, the sessions below this one, how many that began meanwhile do not say what started them)."""
    source, own = composition.source_of(key[0]), [key[0]]
    if source == 'hermes':  # a child can be in another profile, and state.db names every parent
        meta = sources.load_sessions(home, among=set())
        return meta, _descend(key, index, meta), 0
    asked, below, until = {key[1]}, [], index[key]['last']
    meta = sources.load_sessions(home, own, among=asked)
    while source in sources.RESULT_AGENTS and (new := _within(index, key, until) - asked):
        asked |= new
        meta.update(sources.load_sessions(home, own, among=new))
        below = _descend(key, index, meta)
        until = max([until] + [index[k]['last'] for k, _ in below])
    return meta, below, sum(not (meta.get(s) or {}).get('parent_known') for s in asked - {key[1]})


def load(home, keys, index, claude_dir=None):
    """{key: what `explain` needs of this session}."""
    out, rows, families = {}, defaultdict(list), {k: _family(home, k, index) for k in keys}
    for r in sources.load_session_attempts(home, {*keys, *(c for _, below, _ in families.values() for c, _ in below)}):
        rows[measure.session_key(r)].append(r)
    silent = measure.silent_writers(sources.load_cache_use(home, sorted({p for p, _ in rows})))
    for key in keys:
        meta, below, unsaid = families[key]
        main = sorted((r for r in rows[key] if r['kind'] == 'main' and measure.answered(r)), key=lambda r: (r['started_at'], r['ended_at'] or 0))
        contexts, facts = composition.read_contexts(home, main, claude_dir, few=True)
        out[key] = dict(rows=rows[key], main=main, contexts=contexts, unsized=sum(f.get('unsized', 0) for f in facts.values()),
                        meta=meta, below=[(k, depth, rows[k]) for k, depth in below], unsaid=unsaid, silent=silent)
    return out


# ---- one session -----------------------------------------------------------------------------------------------------

def _where(source):
    return {'hermes': "Hermes' state.db", 'claude-code': 'the Claude Code transcripts'}.get(source, f'the {source} session files')


def _groups(got):
    """[(context or None, its answered main calls)]. None: no record says which context of the session these belong to."""
    placed = {r['event_id'] for c in got['contexts'] for r in c['calls']}
    loose = [r for r in got['main'] if r['event_id'] not in placed]
    return [(c, c['calls']) for c in got['contexts']] + ([(None, loose)] if loose else [])


def _coverage(source, key, got):
    """Whether the tool output behind the calls was read, in the shape of ``sources.output_coverage``, and why not."""
    read, every = sum(len(c['calls']) for c in got['contexts'] if c['covered']), len(got['main'])
    why = REASONS.get(source) or (
        f'this session was not found in {_where(source)}' if every and not read else
        f'{every - read:,} of {every:,} calls could not be matched to {_where(source)}' if read < every else
        f"the size of {got['unsized']:,} tool results could not be read" if got['unsized'] else None)
    return dict(status='checked' if why is None else 'partial' if read else 'not_checked', not_checked=[key[0]] if why else [], reason=why)


def _entered(ctx, i):
    """What the record says entered the prompt of call `i` of a context, largest first."""
    parts = defaultdict(lambda: dict(est_tokens=0, items=0, image_results=0))
    for it in ctx['placed']:
        if it['first'] == i:
            p = parts[it['component'], 'loaded' if it['later'] is None else 'tool result']
            p['est_tokens'] += it['tokens']
            p['items'] += 1
            p['image_results'] += it['image']
    return [dict(name=name, kind=kind, **p) for (name, kind), p in sorted(parts.items(), key=lambda kv: (-kv[1]['est_tokens'], kv[0]))]


def _growth(got, number, top):
    """The largest steps between two neighbouring calls of one context."""
    jumps, steps, unknown, apart = [], 0, 0, 0
    for ctx, calls in _groups(got):
        if ctx:
            composition._place(ctx)
        else:
            apart = len(calls)
        for i, (a, b) in enumerate(zip(calls, calls[1:]), 1):
            steps += 1
            if a['input_tokens'] is None or b['input_tokens'] is None:
                unknown += 1
                continue
            grew = b['input_tokens'] - a['input_tokens']
            if grew <= 0:
                continue
            entered = _entered(ctx, i) if ctx and ctx['covered'] else None
            est = None if entered is None else sum(p['est_tokens'] for p in entered)
            jumps.append(dict(call=number[b['event_id']], after_call=number[a['event_id']], from_tokens=a['input_tokens'],
                              to_tokens=b['input_tokens'], growth_tokens=grew, subagent=ctx['subagent'] if ctx else None,
                              model_changed=bool(a['model'] and b['model'] and a['model'] != b['model']), entered=entered,
                              est_entered_tokens=est, not_named_tokens=None if est is None else composition._gap(grew, est)))
    jumps.sort(key=lambda j: (-j['growth_tokens'], j['call']))
    why = [] if steps else ['there are no two answered main calls of one context to compare']
    if apart > 1:
        why.append(f'no record says which context {apart:,} of the calls belong to, so a step can also be the change from a chat to its subagent')
    if unknown:
        why.append(f'{unknown:,} of {steps:,} steps are unknown, because a call did not report the size of its prompt')
    known = unknown < steps
    return dict(basis='measured', state='unavailable' if not known else 'partial' if why else 'available', reason='; '.join(why) or None,
                first_prompt_tokens=got['main'][0]['input_tokens'] if got['main'] else None, steps=steps, steps_unknown=unknown,
                growing=len(jumps) if known else None, jumps=jumps[:top] if known else None, entered_basis=composition.ESTIMATE, not_named=NOT_NAMED)


def _rebuilds(got, number, entry, top):
    """The calls that `sessions` and the dashboard count as rebuilds, largest first, with the time since the call before them."""
    before, begins, out = {}, set(), []
    for _, calls in _groups(got):
        begins.add(calls[0]['event_id'])
        before.update((b['event_id'], a) for a, b in zip(calls, calls[1:]))
    for r in got['rows']:
        if breakdown._rebuilt(r, got['silent']):
            a = before.get(r['event_id'])
            out.append(dict(call=number[r['event_id']], cache_write_tokens=r['cache_write_tokens'], first_of_context=r['event_id'] in begins,
                            after_call=number[a['event_id']] if a else None,
                            gap_s=round(max(r['started_at'] - a['ended_at'], 0), 1) if a and a['ended_at'] is not None else None,
                            start_gap_s=round(r['started_at'] - a['started_at'], 1) if a else None))
    out.sort(key=lambda x: (-x['cache_write_tokens'], x['call']))
    return dict(basis='measured', min_cache_write_tokens=breakdown.REBUILD_MIN, count=entry['cache_rebuilds'],
                unknown_calls=entry['cache_write_unknown_calls'], largest=None if entry['cache_rebuilds'] is None else out[:top])


def _read_again(source, results, cover, top):
    """Files that were read more than once, by the rule of `waste`."""
    why = 'Codex has no whole-file read tool' if source == 'codex' else cover['reason'] if cover['status'] == 'not_checked' else None
    if why:
        return dict(basis='estimated', state='unavailable', reason=why, count=None, est_repeat_tokens=None, image_results=None, files=None)
    again = sorted(attrib.repeated_reads(results), key=lambda x: (-x[2], x[0]))
    return dict(basis='estimated', state='partial' if cover['reason'] else 'available', reason=cover['reason'], count=len(again),
                est_repeat_tokens=sum(x[2] for x in again), image_results=sum(x[3] for x in again),
                files=[dict(file=f, reads=n, est_repeat_tokens=t, image_results=i) for f, n, t, i in again[:top]])


def _children(home, key, source, got, number, entry_of, index, lost, top):
    """What the session delegated: sessions of their own or, for Claude Code, the subagents inside it."""
    shared, inside = measure.shared_ids(index), source == 'claude-code'
    out = dict(state='unavailable', reason=None, counted=None, count=None, calls=None, weighted=None, weighted_unknown_rows=None,
               weighted_bounds=None, without_calls=None, largest=None)
    known = any(c['covered'] for c in got['contexts']) if inside else measure.session_meta(got['meta'], key, shared) is not None
    if source == 'sdk' or not known:
        return dict(out, reason='SDK and OTLP events do not say which session started which' if source == 'sdk' else
                    f'this session was not found in {_where(source)}')
    why, without = [], 0
    if inside:
        kids = [(None, 1, c['calls'], number[c['calls'][0]['event_id']]) for c in got['contexts'] if c['subagent']]
        if apart := sum(len(calls) for ctx, calls in _groups(got) if ctx is None):
            why.append(f'{apart:,} calls could not be matched to {_where(source)}, so whether a subagent made them is unknown')
    else:
        kids = [(k, depth, rows, None) for k, depth, rows in got['below']]
        recorded = {sid for _, sid in index}
        without = sum(m.get('parent') == key[1] and sid not in recorded for sid, m in got['meta'].items() if type(sid) is str)
        if got['unsaid']:
            why.append(f"{got['unsaid']:,} sessions that began while this one ran do not say what started them")
        if gone := [p for p in lost if source == 'hermes' and not p.startswith('agent:')]:
            why.append(f"the ledger of {', '.join(gone)} could not be read")
    dirs, listed = dict(sources.profile_dirs(home, agents=False)), []
    for k, depth, rows, at in kids:
        entry, marked = entry_of(k or key, rows), True
        if source == 'hermes':  # a parent in state.db is also how a chat goes on after its history was compressed
            owner = (measure.session_meta(got['meta'], k, shared) or {}).get('profile')
            marked = owner in dirs and sources._hermes_child(dirs[owner] / 'state.db', k[1])
        listed.append(dict(session=entry['session'] if k else None, profile=entry['profile'], level=depth, from_call=at,
                           marked_subagent=True if marked else None, **{f: entry[f] for f in CHILD}))
    listed.sort(key=breakdown.heaviest)
    units, unknown, span = breakdown._price([r for _, _, rows, _ in kids for r in rows], got['meta'], got['mult'])
    return dict(out, state='partial' if why else 'available', reason='; '.join(why) or None, counted=INSIDE if inside else APART,
                count=len(listed), calls=sum(c['calls'] for c in listed), weighted=0 if not listed else None if units is None else round(units),
                weighted_unknown_rows=unknown, weighted_bounds=measure.public(span), without_calls=without, largest=listed[:top])


def _counters(rows, silent):
    """{counter: its sum over the calls that reported it, and how many did not}. A group that never reports what it writes to
    the cache sends 0 for it: that is not reported (measure.silent_writers)."""
    out = {}
    for f in FIELDS:
        said = [v for r in rows if (v := measure.cache_write(r, silent) if f == 'cache_write_tokens' else r[f]) is not None]
        out[f] = dict(tokens=sum(said) if said else None, unknown_calls=len(rows) - len(said))
    return out


def explain(home, key, got, index, loose=0, *, multipliers=None, top=5, lost=()):
    """One session of `load` as a dict, in the order the text has it."""
    got, source, rows, silent = dict(got, mult=multipliers), composition.source_of(key[0]), got['rows'], got['silent']
    number = {r['event_id']: i for i, r in enumerate(rows, 1)}  # as the dashboard numbers them: every attempt, in order
    shared = measure.shared_ids(index)

    def entry_of(k, rs):
        return breakdown.session_entry(k, rs, got['meta'], multipliers, shared=shared, silent=silent)

    entry, meta = entry_of(key, rows), measure.session_meta(got['meta'], key, shared) or {}
    results, cover = [r for c in got['contexts'] for r in c.get('results', ())], _coverage(source, key, got)
    waste = attrib.waste_report(rows, results, silent=silent)
    return dict(
        entry, source=source, started_by=sources.sid8(meta['parent']) if meta.get('parent') else None, undated_calls=index[key]['undated'],
        calls_without_session=loose, counters=_counters(rows, silent), cache_read_share=measure.cache_read_share(rows),
        cache_read_unknown_calls=sum(not measure.cache_read_known(r) for r in rows), tool_output=cover, growth=_growth(got, number, top),
        rebuilds=_rebuilds(got, number, entry, top), read_again=_read_again(source, results, cover, top),
        children=_children(home, key, source, got, number, entry_of, index, lost, top), findings=waste['findings'],
        first_look=summary.first_action(dict(waste=waste['findings'], waste_unknown_calls=waste['unknown_cache_write_calls'], by_model=(),
                                             tool_output=cover)))


# ---- text ------------------------------------------------------------------------------------------------------------

def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _when(t):
    return 'unknown' if t is None else time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(t))


def _long(s):
    s = round(s)
    d, h, m = s // DAY, s % DAY // 3600, s % 3600 // 60
    return f'{d}d {h}h' if d else f'{h}h {m}m' if h else f'{m}m {s % 60}s' if m else f'{s}s'


def _least(tokens, images):
    """An estimate. A picture has no recorded size: with one in it, 0 is unknown and the rest is the least it can be."""
    return 'unknown (images)' if images and not tokens else ('at least ' if images else '~') + f'{tokens:,}'


def _model(s):
    return s['model'] + (f" (+{s['other_models']} other)" if s['other_models'] else '')


def _reason(part):
    return [f"  {part['state'].replace('unavailable', 'unknown')}: {part['reason']}"] if part['reason'] else []


def _text_growth(g, cover):
    lines = ['WHERE THE PROMPT GREW (measured; what entered is estimated, characters / 4)',
             f"  first prompt {_n(g['first_prompt_tokens'])} tokens"] + _reason(g)
    for j in g['jumps'] or ():
        note = [w for w, on in (('in a subagent', j['subagent']), ('the model changed, and models count tokens differently', j['model_changed'])) if on]
        lines.append(f"  +{j['growth_tokens']:,} at call {j['call']:,} ({j['from_tokens']:,} to {j['to_tokens']:,})" + (f" [{'; '.join(note)}]" if note else ''))
        if j['entered'] is not None:
            said = [f"{p['name']} {_least(p['est_tokens'], p['image_results'])}" + (f" ({p['items']:,}x)" if p['items'] > 1 else '') for p in j['entered'][:3]]
            said += [f"{len(j['entered']) - 3} more"] if len(j['entered']) > 3 else []
            rest = j['not_named_tokens']
            lines.append(f"      entered just before: {', '.join(said) or 'nothing with a recorded size'}; "
                         + ('the estimate is larger than the step' if rest is None else f'~{rest:,} not named (messages, replies)'))
    if g['jumps'] == []:
        lines.append('  no call had a larger prompt than the one before it')
    if g['jumps'] and cover['reason']:
        lines.append(f"  what entered before a step is {'only partly' if cover['status'] == 'partial' else 'not'} known: {cover['reason']}")
    return lines


def _text_rebuilds(b):
    lines = [f"CACHE REBUILDS: {measure.figure(b['count'], b['unknown_calls'])} (calls that wrote {b['min_cache_write_tokens']:,} tokens or more to the cache)"]
    if b['unknown_calls']:
        lines.append(f"  {plural(b['unknown_calls'], 'call')} did not report what was written")
    for r in b['largest'] or ():
        after = ('the first recorded call of its context' if r['first_of_context'] else
                 'not a main call that was answered, so no gap is given' if r['after_call'] is None else
                 f"{_long(r['gap_s'])} after call {r['after_call']:,} ended" if r['gap_s'] is not None else
                 f"at most {_long(r['start_gap_s'])} after call {r['after_call']:,}, whose end is not recorded")
        lines.append(f"  call {r['call']:,}: {r['cache_write_tokens']:,} written, {after}")
    return lines


def _text_again(a):
    if a['state'] == 'unavailable':
        return [f"READ AGAIN: not checked. {a['reason']}"]
    head = (f"READ AGAIN (estimated): {a['count']:,} {'file' if a['count'] == 1 else 'files'}, {_least(a['est_repeat_tokens'], a['image_results'])} tokens after their first read"
            if a['count'] else 'READ AGAIN: no file was read more than once' + (' in what could be read' if a['reason'] else ''))
    return [head] + _reason(a) + [f"  {f['file']}: {f['reads']:,} reads, {_least(f['est_repeat_tokens'], f['image_results'])} tokens after the first" for f in a['files']]


def _text_children(c):
    if c['state'] == 'unavailable':
        return [f"CHILDREN: unknown. {c['reason']}"]
    head = (f"CHILDREN: {c['count']:,}, {c['calls']:,} calls, {breakdown._wt(c)} weighted units; {c['counted']}" if c['count'] else
            f"CHILDREN: none {'found' if c['reason'] else 'recorded'}")
    lines = [head] + _reason(c)
    for k in c['largest']:
        who = f"{k['session']} {k['profile']}" if k['session'] else f"subagent, first call {k['from_call']:,}"
        lines.append(f"  {who}  calls {k['calls']:,}  weighted {breakdown._wt(k)}  largest prompt {_n(k['peak_prompt_tokens'])}"
                     + (f"  level {k['level']}" if k['level'] > 1 else '')
                     + ('' if k['marked_subagent'] else '  (not marked as a subagent: it may be this chat, continued)'))
    if c['without_calls']:
        lines.append(f"  {c['without_calls']:,} more name this session as their parent and have no recorded call")
    return lines


def _counter(s, field):
    return measure.figure(s['counters'][field]['tokens'], s['counters'][field]['unknown_calls'])


def _share(s):
    return 'unknown' if s['cache_read_share'] is None else f"{s['cache_read_share']:.0%}"


def render(s):
    lines = [f"session {s['session']}  {s['profile']}/{_model(s)}  {s['project']}",
             f"{s['first_call']} to {s['last_call']} ({_long(s['duration_s'])}), {plural(s['calls'], 'call')}"
             + (f", {s['failed_calls']:,} failed" if s['failed_calls'] else '') + (f"; its parent is session {s['started_by']}" if s['started_by'] else ''),
             '', f"USAGE: {breakdown._wt(s)} weighted units ({breakdown.LABEL})",
             f"  unknown: {s['weighted_unknown_rows']:,} of {s['calls']:,} calls did not report all they used" if s['weighted_unknown_rows'] else
             '  unknown: none, every call reported its usage',
             f"  input {_counter(s, 'input_tokens')}  output {_counter(s, 'output_tokens')}  read from cache {_counter(s, 'cached_input_tokens')}  "
             f"written to cache {_counter(s, 'cache_write_tokens')}",
             f"  read from cache is {_share(s)} of the input" + (
                 f" of the calls that reported both; {s['cache_read_unknown_calls']:,} did not" if s['cache_read_unknown_calls'] else ''),
             f"  largest prompt {_n(s['peak_prompt_tokens'])} tokens"]
    if s['undated_calls']:
        lines.append(f"  {s['undated_calls']:,} more calls have no usable start time and are in none of these figures")
    if s['calls_without_session']:
        lines.append(f"  {s['calls_without_session']:,} calls of {s['profile']} name no session, so whether they belong here is unknown")
    for part in (_text_growth(s['growth'], s['tool_output']), _text_rebuilds(s['rebuilds']), _text_again(s['read_again']),
                 _text_children(s['children']), ['LOOK AT FIRST: ' + s['first_look']]):
        lines += ['', *part]
    return fit('\n'.join(lines))


def _step(s):
    jumps = s['growth']['jumps']
    return 'unknown' if jumps is None else f"+{jumps[0]['growth_tokens']:,} at call {jumps[0]['call']:,}" if jumps else 'none'


def _count(part):
    return 'unknown' if part['count'] is None else ('at least ' if part['state'] == 'partial' else '') + f"{part['count']:,}"


FACTS = (('Agent', lambda s: s['profile']), ('Model', _model), ('Project', lambda s: s['project']), ('First call', lambda s: s['first_call']),
         ('Duration', lambda s: _long(s['duration_s'])), ('Calls', lambda s: f"{s['calls']:,}"), ('Failed calls', lambda s: f"{s['failed_calls']:,}"),
         ('Weighted units', breakdown._wt), ('Calls of unknown usage', lambda s: f"{s['weighted_unknown_rows']:,}"),
         ('Input tokens', lambda s: _counter(s, 'input_tokens')), ('Output tokens', lambda s: _counter(s, 'output_tokens')),
         ('Read from cache', _share), ('First prompt', lambda s: _n(s['growth']['first_prompt_tokens'])),
         ('Largest prompt', lambda s: _n(s['peak_prompt_tokens'])), ('Largest step', _step),
         ('Cache rebuilds', lambda s: measure.figure(s['rebuilds']['count'], s['rebuilds']['unknown_calls'])),
         ('Files read again', lambda s: _count(s['read_again'])), ('Children', lambda s: _count(s['children'])))


def render_pair(a, b):
    rows = [('', a['session'], b['session'])] + [(name, f(a), f(b)) for name, f in FACTS]
    wide = [max(len(r[i]) for r in rows) for i in (0, 1)]
    lines = [f'{x:<{wide[0]}}  {y:<{wide[1]}}  {z}' for x, y, z in rows]
    for name, part in (('Files read again', 'read_again'), ('Children', 'children')):
        lines += [f"{name}, {s['session']}: {s[part]['reason']}" for s in (a, b) if s[part]['reason']]
    counted = {s['children']['counted'] for s in (a, b)} - {None}
    if len(counted) > 1:
        lines.append(f'Children are not counted alike. Claude Code: {INSIDE}. Other agents: {APART}.')
    return fit('\n'.join(lines + [f'Weighted units: {breakdown.LABEL}. These are facts, not a verdict: check that the tasks and their outcomes match.']))


# ---- CLI -------------------------------------------------------------------------------------------------------------

def _say(text):
    print(f'tokenscope session: {text}', file=sys.stderr)


def run(args):
    home, only = sources.hermes_home(args.home), args.profile
    if not any((d / 'tokenscope' / 'ledger.sqlite3').is_file() for _, d in sources.profile_dirs(home, only)):
        _say(sources.no_ledger(home, only))
        return 3
    lost = sources.unreadable(home)  # also of profiles not asked for: a child can be in one
    index, loose = sources.session_index(home)
    asked = {n for n, _ in sources.profile_dirs(home, only)}
    mine = {k: v for k, v in index.items() if k[0] in asked}
    unread = [p for p in lost if p in asked]
    try:
        keys = [find(mine, x) for x in (args.id, args.compare) if x is not None]
        if len(set(keys)) < len(keys):
            raise Unclear(f'both ids name {label(keys[0])}; --compare needs another session')
    except Unclear as e:
        _say(str(e) + (f"\nThe ledger of {', '.join(unread)} could not be read, so its sessions are not among these." if unread else ''))
        return 3
    mult = {**(sources.load_config(home).get('multipliers') or {}), **args.multipliers}
    got = load(home, keys, index, args.claude_dir)
    docs = [explain(home, k, got[k], index, loose.get(k[0], 0), multipliers=mult, top=args.top, lost=lost) for k in keys]
    names = breakdown.project_labels({k: measure.session_meta(got[k]['meta'], k, measure.shared_ids(index)) for k in keys}, got[keys[0]]['meta'])
    docs = [dict(d, project=names[k][0], project_id=names[k][1]) for d, k in zip(docs, keys)]
    d = dict(schema=SCHEMA, label=breakdown.LABEL, session=docs[0], compared_with=docs[1] if len(docs) > 1 else None, unreadable_ledgers=unread)
    text = render_pair(*docs) if len(docs) > 1 else render(docs[0])
    if unread:
        gone = f"the ledger of {', '.join(unread)} could not be read, so none of its sessions can be shown or counted here"
        _say(gone)
        text = f'INCOMPLETE: {gone}\n{text}'
    d, text = health.stamp(d, text, home, sorted({p for p, _ in keys}), min(index[k]['first'] for k in keys), told=bool(unread))
    print(json.dumps(d, indent=2) if args.json else text)
    return 0
