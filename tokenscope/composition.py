"""`tokenscope composition`: what the context of a model call is made of, and which parts repeat, break the cache, grow,
or were loaded without a recorded use. Read-only, local, no model calls. Contract: docs/composition.md.

Two kinds of figure, never added together: `measured` (token counters the provider reported, from the ledger) and
`estimated` (characters / 4 of what a session file recorded). The one figure that uses both is `unexplained`: a measured
prompt minus the estimate of its known parts, given only where the estimate fits inside the prompt. Every sequence is
read inside one context: a subagent is its own, and nothing is compared across a compaction, a change of model or a
call that did not report its prompt size. Text is measured in memory by the loaders and never reaches this module.
"""

import json
import re
import sqlite3
import sys
import time
from bisect import bisect_right
from collections import Counter, defaultdict

from . import cachebust, claudecode, measure, profile, sources
from .attrib import tool_group
from .core import _has_table, reader

SCHEMA = 'tokenscope.composition.v1'
BIG = 5_000    # estimated tokens from which a tool result is checked for a later reference
DROP = 0.6     # a prompt below this share of the one before lost much of its content (as optimise.DROP)
COLUMNS = ('event_id', 'request_id', 'kind', 'outcome', 'session_id', 'model', 'started_at', 'ended_at', 'input_tokens',
           'output_tokens', 'cached_input_tokens', 'cache_write_tokens')
ESTIMATE = 'characters / 4 of the recorded text; not a tokenizer and not provider usage'
UNEXPLAINED = ('measured prompt minus the estimate of the parts named here, over the requests where the estimate fits in the '
               'prompt; it holds the system prompt, tool definitions, messages, replies and the error of the estimate')
LARGE = (f'a tool result of at least {BIG:,} estimated tokens, sent in at least one later request, where no later reply or '
         'tool argument in that context repeats a file name or id-like word from it')
NEVER = 'no recorded use in the sessions read; a use that was not recorded cannot be ruled out'
CAUSES = {  # cause -> what it rests on
    'compaction': 'a compaction recorded between the two requests',
    'model_change': 'the two requests name different models; caches are kept per model',
    'idle_ttl': 'the gap between the requests is longer than the cache lifetime',
    'system_prompt': 'request digests differ (cachebust on)',
    'tool_set': 'request digests differ (cachebust on)',
    'history_rewrite': 'request digests differ (cachebust on)',
    'unknown': 'nothing recorded names the cause'}
LOADED = {'tools': 'deferred tool names', 'agents': 'agent type listing', 'mcp_servers': 'MCP server instructions',
          'skills': 'skill listing', 'memory_files': 'memory files'}
ITEMS = ('components', 'repeated', 'cache_breaks', 'growth', 'never_used', 'large_unreferenced')
SDK_ONLY = 'SDK and OTLP events carry token counts, not what was in the prompt'
SDK_CONTEXT = 'SDK and OTLP events do not say which context of a session a call belongs to'
INTERNAL = 'the transcript lines behind this are internal to Claude Code and may change between versions'


def source_of(profile_name):
    if not profile_name.startswith('agent:'):
        return 'hermes'
    agent = profile_name[len('agent:'):]
    return agent if agent in sources.AGENT_READERS else 'sdk'


# ---- loading -----------------------------------------------------------------------------------------------------

def load(home, only=None, days=7, session=None, claude_dir=None, now=None):
    """(rows, contexts, facts). Rows: every answered main call of each session active in the window, from the session's
    first recorded call, so that what entered before the window is not missing from its requests; and the calls of the
    window that name no session. Session files are read only for sessions this home's ledgers hold."""
    since = (now or time.time()) - days * 86400
    every = [r for r in sources.load_attempts(home, only, None, columns=COLUMNS) if r['kind'] == 'main' and measure.answered(r)]
    recent = [r for r in every if (r['started_at'] or 0) >= since]
    if session is not None:
        session, why = profile.resolve_session(recent, session)
        if why:
            raise LookupError(why)
        recent = [r for r in recent if r['session_id'] == session]
    active = {measure.session_key(r) for r in recent if r['session_id']}
    rows = sorted((r for r in every if r['session_id'] and measure.session_key(r) in active),
                  key=lambda r: (r['started_at'] or 0, r['ended_at'] or 0))
    wanted, begin = defaultdict(set), {}
    for r in rows:
        source = source_of(r['profile'])
        wanted[source].add(measure.session_key(r))
        begin.setdefault(source, r['started_at'] or 0)  # rows are in time order
    contexts, facts, events = {}, {}, {}
    if wanted['hermes']:
        facts['hermes'] = _load_hermes(home, wanted['hermes'], begin['hermes'], contexts, rows)
    if wanted['claude-code']:
        facts['claude-code'], events = _load_claude(claude_dir, wanted['claude-code'], begin['claude-code'], contexts)
    for agent in sources.RESULT_AGENTS:
        if wanted[agent]:
            _load_agent(home, agent, wanted[agent], begin[agent], contexts)
    for r in rows:
        ctx = _owner(r, contexts, events)
        if ctx is not None:
            ctx['calls'].append(r)
    return rows + [r for r in recent if not r['session_id']], [c for c in contexts.values() if c['calls']], facts


def _owner(r, contexts, events):
    """The context a call belongs to, or None when nothing says. A Claude Code subagent shares its parent's session id in
    the ledger, so those rows are placed by the transcript file that holds the response."""
    p, sid = r['profile'], r['session_id']
    if source_of(p) == 'claude-code':
        own = [k for k in events.get(r['event_id'], ()) if k == sid or k.startswith(f'{sid}:')]
        return contexts.get((p, own[0])) if len(own) == 1 else None
    return contexts.get((p, sid))


def _context(source, profile_name, session, *, name=None, covered=False, compactions=()):
    """`covered`: the session's own record was read, so what is not named in it is unexplained rather than unread."""
    return dict(source=source, profile=profile_name, session=session, subagent=name is not None and name != session,
                covered=covered, compactions=sorted(compactions), calls=[], items=[])


def _item(component, chars, ts, later=None, bounded=False, referenced=None):
    """One thing with a recorded size that entered a context at `ts`. `referenced`: a later turn repeated a name from it;
    None when that could not be judged. `later` is None for what is not a tool result."""
    return dict(component=component, tokens=chars // 4, ts=ts, later=later, bounded=bounded, referenced=referenced)


def _tool_item(r):
    unref = r.get('unreferenced')
    name = sources.tool_name(tool_group(r['tool']) if type(r['tool']) is str else None)
    return _item(name, r['chars'], r['ts'], r['later_calls'], r['bounded'], None if unref is None else not unref)


def _add_items(results, contexts, profile_name=None):
    for r in results:
        ctx = contexts.get((profile_name or r['profile'], r['session']))
        if ctx is not None:
            ctx['items'].append(_tool_item(r))


def _load_hermes(home, wanted, begin, contexts, rows):
    names, read = sorted({p for p, _ in wanted}), set()
    state = _hermes_state(home, names, wanted)
    begin = min([begin] + [s['started'] for s in state.values() if s['started'] is not None])
    results = sources.load_tool_results(home, names, begin, BIG, read=read)
    for key in wanted:
        s = state.get(key)
        contexts[key] = _context('hermes', *key, covered=s is not None and key[0] in read, compactions=s['compactions'] if s else ())
    _add_items(results, contexts)
    prints, counted, digests = _fingerprints(home, names), {}, 0
    for r in rows:
        key = measure.session_key(r)
        fp = prints.get((*key, r['request_id'])) if key in wanted else None
        if fp:
            r['fingerprint'] = fp
            digests += fp.get('key_id') is not None
            if fp.get('tool_count') is not None:
                counted[key] = max(fp['tool_count'], counted.get(key, 0))
    return dict(fingerprinted=digests, counted=[
        dict(session=sources.sid8(k[1]), profile=k[0], loaded=n, called=len(state[k]['called']),
             without_recorded_use_at_least=max(n - len(state[k]['called']), 0)) for k, n in sorted(counted.items()) if k in state])


def _hermes_state(home, profiles, wanted):
    """{(profile, session): dict(started, compactions, called)} for the wanted sessions whose messages state.db holds.
    `called`: every tool name with a call or a result, also in messages a compaction retired, which were used too."""
    out = {}
    for name, db in sources._each_state(home, profiles):
        sids = sorted(s for p, s in wanted if p == name)
        try:
            there = {r[1] for r in db.execute('PRAGMA table_info(messages)')}
            cut = '_compressed_summary = 1' if '_compressed_summary' in there else '0'
            timed = 'started_at' in {r[1] for r in db.execute('PRAGMA table_info(sessions)')}
            for sid in sids:
                rows = db.execute(f'SELECT tool_name, tool_calls, timestamp, {cut} FROM messages WHERE session_id = ?', (sid,)).fetchall()
                if not rows:
                    continue
                start = db.execute('SELECT started_at FROM sessions WHERE id = ?', (sid,)).fetchone() if timed else None
                called = {r[0] for r in rows if type(r[0]) is str and r[0]}.union(*(_called(r[1]) for r in rows))
                out[name, sid] = dict(started=start[0] if start and isinstance(start[0], (int, float)) else None, called=called,
                                      compactions=[r[2] for r in rows if r[3] and isinstance(r[2], (int, float))])
        except sqlite3.Error:
            for sid in sids:  # half a history would make tools look uncalled
                out.pop((name, sid), None)
    return out


def _called(calls):
    """Tool names of one message's recorded tool calls."""
    try:
        calls = json.loads(calls) if type(calls) is str and calls else None
    except (ValueError, RecursionError):
        return set()
    fns = [c.get('function') for c in calls if type(c) is dict] if type(calls) is list else []
    return {f['name'] for f in fns if type(f) is dict and type(f.get('name')) is str}


def _fingerprints(home, profiles):
    """{(profile, session, request id): digests} written by the opt-in cache-bust hook. No text is in there."""
    out = {}
    for name, d in sources.profile_dirs(home, profiles, agents=False):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None or not _has_table(db, 'cache_fingerprints'):
                    continue
                there = {r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')}
                cols = [c for c in cachebust.FINGERPRINT_FIELDS if c in there]
                for r in db.execute(f"SELECT session_id, api_request_id, {', '.join(cols)} FROM cache_fingerprints"):
                    out[name, r[0], r[1]] = dict(zip(cols, tuple(r)[2:]))
        except (OSError, sqlite3.Error):
            continue
    return out


def _load_claude(claude_dir, wanted, begin, contexts):
    root = claudecode.default_dir(claude_dir)
    events, found, used = claudecode.load_contexts(root, {s for _, s in wanted})
    for name, c in found.items():
        if c['mixed']:  # an old transcript with subagent lines in the main file cannot be read as one context
            continue
        ctx = _context('claude-code', profile.CLAUDE_AGENT, c['session'], name=name, covered=True, compactions=c['compactions'])
        ctx['items'] = [_item(LOADED[kind], chars, ts) for kind, ts, chars, _ in c['loaded']]
        contexts[profile.CLAUDE_AGENT, name] = ctx
    _add_items(claudecode.load_tool_results(root, begin, BIG), contexts, profile.CLAUDE_AGENT)
    return dict(found=found, used=used), events


def _load_agent(home, agent, wanted, begin, contexts):
    name, covered = f'agent:{agent}', {}
    results = sources.load_agent_tool_results(home, [name], begin, BIG, covered=covered)
    read = covered.get(agent, {}).get('read', set())
    for key in wanted:
        contexts[key] = _context(agent, *key, covered=key[1] in read)
    _add_items(results, contexts)


# ---- one context -------------------------------------------------------------------------------------------------

def _between(times, a, b):
    """A recorded time falls after request a began and no later than request b."""
    return bisect_right(times, b['started_at'] or 0) > bisect_right(times, a['started_at'] or 0)


def _place(ctx):
    """Give every item the span of requests [first, end) that carried it, as far as the record says: until a recorded
    compaction, or a prompt under DROP of the one before. Content removed in another way is not seen."""
    calls, cuts, last = ctx['calls'], [], None
    starts = [c['started_at'] or 0 for c in calls]
    for i, c in enumerate(calls):
        size = c['input_tokens']
        if size is not None:
            if last is not None and size < DROP * last:
                cuts.append(i)
            last = size
    placed = []
    for it in ctx['items']:
        if not isinstance(it['ts'], (int, float)):
            continue
        first, end = bisect_right(starts, it['ts']), len(calls)
        # Codex may log an output before the counters of the call that asked for it: that call did not carry it
        if ctx['source'] == 'codex' and not it['bounded'] and it['later'] is not None and end - first == it['later'] + 1:
            first += 1
        after = bisect_right(ctx['compactions'], it['ts'])
        if after < len(ctx['compactions']):
            end = min(end, bisect_right(starts, ctx['compactions'][after]))
        if it['bounded'] and it['later'] is not None:
            end = min(end, first + it['later'])
        end = min([end] + [c for c in cuts if c > first])
        if end > first:
            placed.append(dict(it, first=first, end=end))
    ctx['placed'] = placed
    known = [0] * (len(calls) + 1)
    for it in placed:
        known[it['first']] += it['tokens']
        known[it['end']] -= it['tokens']
    for i in range(1, len(known)):
        known[i] += known[i - 1]
    ctx['known'] = known[:-1]  # estimated tokens of the named parts in each request


def _pair(ctx, a, b, ttl):
    """What happened to the cached prefix between two neighbouring requests: None when the counters do not say, False when
    it held, 'shortened' when the prompt itself got shorter and nothing says why, else a dict describing the break."""
    read, wrote, now, new = a['cached_input_tokens'], a['cache_write_tokens'], b['cached_input_tokens'], b['cache_write_tokens']
    if read == 0:
        return False  # as cachebust: a request that read nothing does not show a working cache
    if None in (read, wrote, now, new, b['input_tokens']):
        return None
    lost = min(read + wrote, b['input_tokens']) - now  # a shorter prompt cannot read more than itself
    if new <= 0 or lost < cachebust.MIN_LOST:
        return False
    x, y = ({**dict.fromkeys(cachebust.FINGERPRINT_FIELDS), **r, **r.get('fingerprint', {})} for r in (a, b))
    cause, also, gap = cachebust.classify(x, y, ttl)
    if _between(ctx['compactions'], a, b):
        also, cause = [c for c in (cause, *also) if c not in ('unknown', 'idle_ttl', 'history_rewrite')], 'compaction'
    elif a['model'] and b['model'] and a['model'] != b['model']:
        also, cause = [c for c in (cause, *also) if c != 'unknown'], 'model_change'
    elif cause == 'unknown' and b['input_tokens'] < read + wrote:
        return 'shortened'
    diff = None
    if 'tool_set' in (cause, *also) and y['tools_diff'] and cachebust._chained(x, y):
        try:
            diff = json.loads(y['tools_diff'])
        except ValueError:
            diff = None
    return dict(cause=cause, also_changed=also, gap_s=None if gap is None else round(gap, 1), lost_tokens=lost,
                cache_write_tokens=new, tool_diff=diff)


def _runs(ctx):
    """[(i, j)]: stretches of at least two requests that can be compared: same context and model, every prompt size
    reported, no recorded compaction and no large drop inside."""
    out, start, calls = [], None, ctx['calls']
    for i, c in enumerate(calls):
        prev = calls[i - 1] if i else None
        if start is not None and c['input_tokens'] is not None and (prev['model'] or '') == (c['model'] or '') \
                and c['input_tokens'] >= DROP * prev['input_tokens'] and not _between(ctx['compactions'], prev, c):
            continue
        if start is not None and i - 1 > start:
            out.append((start, i - 1))
        start = None if c['input_tokens'] is None else i
    if start is not None and len(calls) - 1 > start:
        out.append((start, len(calls) - 1))
    return out


# ---- report ------------------------------------------------------------------------------------------------------

def _label(ctx):
    return dict(session=sources.sid8(ctx['session']), profile=ctx['profile'], subagent=ctx['subagent'])


def _ranked(sizes, top=None):
    return [dict(component=k, est_tokens=v) for k, v in sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0])) if v][:top]


def _gap(measured, estimated):
    """Measured minus estimated, or None when the estimate is the larger: then it says nothing about the rest."""
    return measured - estimated if estimated <= measured else None


def _measured(rows):
    said = [r for r in rows if measure.cache_read_known(r)]
    dark = bool(rows) and not said
    return dict(basis='measured', requests=len(rows),
                input_tokens=measure.total(r['input_tokens'] for r in rows), input_unknown=sum(r['input_tokens'] is None for r in rows),
                cache_read_tokens=None if dark else measure.total(r['cached_input_tokens'] for r in said),
                cache_read_of_input_tokens=None if dark else measure.total(r['input_tokens'] for r in said),
                cache_read_unknown=len(rows) - len(said),
                cache_write_tokens=measure.total(r['cache_write_tokens'] for r in rows),
                cache_write_unknown=sum(r['cache_write_tokens'] is None for r in rows))


def _requests_with(ctx):
    """{component: requests of this context that carried at least one of its items}."""
    spans, out = defaultdict(list), {}
    for it in ctx['placed']:
        spans[it['component']].append((it['first'], it['end']))
    for name, pairs in spans.items():
        n = reach = 0
        for first, end in sorted(pairs):
            n += max(end - max(first, reach), 0)
            reach = max(reach, end)
        out[name] = n
    return out


def _components(contexts):
    parts = defaultdict(lambda: dict(items=0, est_tokens=0, est_resent_tokens=0, requests=0))
    for ctx in contexts:
        for it in ctx['placed']:
            p = parts[it['component']]
            p['items'] += 1
            p['est_tokens'] += it['tokens']
            p['est_resent_tokens'] += it['tokens'] * (it['end'] - it['first'] - 1)  # every request after its first
        for name, n in _requests_with(ctx).items():
            parts[name]['requests'] += n
    order = sorted(parts.items(), key=lambda kv: (-kv[1]['est_tokens'] - kv[1]['est_resent_tokens'], kv[0]))
    return [dict(component=k, **v) for k, v in order]


def _unexplained(contexts):
    gap = whole = fits = over = 0
    for ctx in contexts:
        for c, est in zip(ctx['calls'], ctx['known']):
            size = c['input_tokens']
            left = None if size is None else _gap(size, est)
            if left is None:
                over += size is not None
            else:
                gap, whole, fits = gap + left, whole + size, fits + 1
    return dict(basis='measured minus estimated', tokens=gap if fits else None, of_measured_input_tokens=whole if fits else None,
                requests=fits, requests_estimate_too_large=over, note=UNEXPLAINED)


def _largest(contexts):
    """The request with the largest prompt, taken apart."""
    sizes = [(c['input_tokens'], n, i) for n, ctx in enumerate(contexts) for i, c in enumerate(ctx['calls']) if c['input_tokens'] is not None]
    if not sizes:
        return None
    size, n, i = max(sizes, key=lambda x: x[0])
    ctx, parts = contexts[n], Counter()
    for it in ctx['placed']:
        if it['first'] <= i < it['end']:
            parts[it['component']] += it['tokens']
    return dict(_label(ctx), request=i + 1, measured_prompt_tokens=size, est_known_tokens=ctx['known'][i],
                components=_ranked(parts), unexplained_tokens=_gap(size, ctx['known'][i]))


def _breaks(contexts, top, ttl):
    causes = {c: dict(breaks=0, lost_tokens=0, evidence=e) for c, e in CAUSES.items()}
    found, flags, shortened = [], [], 0
    for ctx in contexts:
        for i, (a, b) in enumerate(zip(ctx['calls'], ctx['calls'][1:]), 2):
            got = _pair(ctx, a, b, ttl)
            broke = type(got) is dict
            flags.append(None if got is None else broke)
            shortened += got == 'shortened'
            if broke:
                causes[got['cause']]['breaks'] += 1
                causes[got['cause']]['lost_tokens'] += got['lost_tokens']
                found.append(dict(_label(ctx), request=i, **got))
    n, unknown = measure.tally(flags)
    found.sort(key=lambda b: -b['lost_tokens'])
    return dict(basis='measured', pairs=len(flags), breaks=n, pairs_unknown=unknown, prompt_got_shorter=shortened,
                min_lost_tokens=cachebust.MIN_LOST, ttl_s=ttl, by_cause=None if n is None else causes, top=found[:top])


def _growth(contexts, top):
    runs, everything, stretches, total, gap, fits, over = [], Counter(), 0, 0, 0, 0, 0
    for ctx in contexts:
        for i, j in _runs(ctx):
            stretches += 1
            first, last = ctx['calls'][i]['input_tokens'], ctx['calls'][j]['input_tokens']
            grew = last - first
            if grew <= 0:
                continue
            total += grew
            run = dict(_label(ctx), first_request=i + 1, last_request=j + 1, first_prompt_tokens=first, last_prompt_tokens=last,
                       growth_tokens=grew, components=None, est_entered_tokens=None, unexplained_tokens=None)
            if ctx['covered']:
                entered = Counter()
                for it in ctx['placed']:
                    if i < it['first'] <= j < it['end']:
                        entered[it['component']] += it['tokens']
                everything += entered
                est = sum(entered.values())
                left = _gap(grew, est)
                run.update(components=_ranked(entered, 3), est_entered_tokens=est, unexplained_tokens=left)
                if left is None:
                    over += 1
                else:
                    gap, fits = gap + left, fits + grew
            runs.append(run)
    runs.sort(key=lambda r: -r['growth_tokens'])
    named = any(c['covered'] for c in contexts)
    return dict(basis='measured', stretches=stretches, growing=len(runs), growth_tokens=total if stretches else None,
                components=_ranked(everything) if named else None,
                unexplained=dict(basis='measured minus estimated', tokens=gap if fits else None, of_growth_tokens=fits or None,
                                 stretches_estimate_too_large=over) if named else None,
                top=runs[:top])


def _never(facts, top):
    """Claude Code: names its transcripts list as loaded, against the names used in any session read."""
    found = facts['found']
    broken = {c['session'] for c in found.values() if not c['complete']}
    everything = set().union(*facts['used'].values())
    # a skill may be called without its plugin prefix: either form counts as a use of every skill it can mean
    skills = {n.split(':')[-1] for k, n in everything if k == 'skills'}

    def was_used(kind, name):
        if kind == 'skills':
            return name.split(':')[-1] in skills
        return (kind, re.sub(r'[^A-Za-z0-9_-]', '_', name) if kind == 'mcp_servers' else name) in everything

    out = []
    for kind, label in LOADED.items():
        names, listed, times = defaultdict(list), set(), 0
        for c in found.values():
            for k, _, _, parts in c['loaded']:
                if k == kind:
                    listed.add(c['session'])
                    times += 1
                    for n, chars in parts.items():
                        names[n].append((c['session'], chars))
        if not listed:
            continue
        entry = dict(kind=kind, component=label, sessions=len(listed - broken), sessions_incomplete=len(listed & broken))
        if kind == 'memory_files':  # nothing records whether what a file says was used
            out.append(dict(entry, use_recorded=False, loaded=times, used=None, without_recorded_use=None, not_judged=None, names=[]))
            continue
        idle, dark = [], 0
        for n, seen in names.items():
            if was_used(kind, n):
                continue
            whole = {s for s, _ in seen} - broken
            dark += not whole
            if whole:
                known = [chars for _, chars in seen if chars is not None]
                idle.append(dict(name=sources.tool_name(n), sessions=len(whole), est_tokens=max(known) // 4 if known else None))
        idle.sort(key=lambda x: (-(x['est_tokens'] or 0), -x['sessions'], x['name']))
        out.append(dict(entry, use_recorded=True, loaded=len(names), used=sum(was_used(kind, n) for n in names),
                        without_recorded_use=len(idle), not_judged=dark, names=idle[:top]))
    return out


def _large(contexts, top):
    big = [(ctx, it) for ctx in contexts for it in ctx['placed'] if it['tokens'] >= BIG and it['later'] is not None]
    found = [(ctx, it) for ctx, it in big if it['referenced'] is False]
    by = Counter()
    for _, it in found:
        by[it['component']] += it['tokens']
    rows = [dict(_label(ctx), component=it['component'], est_tokens=it['tokens'], requests=it['end'] - it['first'],
                 est_resent_tokens=it['tokens'] * (it['end'] - it['first'] - 1)) for ctx, it in found]
    rows.sort(key=lambda r: -r['est_tokens'] - r['est_resent_tokens'])
    return dict(basis='estimated', definition=LARGE, min_est_tokens=BIG, large_results=len(big),
                not_judged=sum(it['referenced'] is None for _, it in big), found=len(found), components=_ranked(by), top=rows[:top])


# ---- what each source supports -------------------------------------------------------------------------------------

def _say(state, reason=None):
    return dict(state=state, reason=reason)


def _support(source, contexts, facts, rows, growth, breaks, never):
    """{item: dict(state, reason)}: what this run could answer for one source, and why not."""
    if source == 'sdk':
        return {k: _say('unavailable', SDK_CONTEXT if k in ('cache_breaks', 'growth') else SDK_ONLY) for k in ITEMS}
    where = {'hermes': "Hermes' state.db", 'claude-code': 'the Claude Code transcripts (--claude-dir)'}.get(source, f'the {source} session files')
    matched, judged = (sum(len(c['calls']) for c in cs) for cs in ([c for c in contexts if c['covered']], contexts))
    parts = (_say('unavailable', f'none of these sessions was found in {where}') if not matched else
             _say('partial', f'{len(rows) - matched:,} of {len(rows):,} requests could not be matched to {where}')
             if matched < len(rows) else _say('available'))
    apart = f'{len(rows) - judged:,} of {len(rows):,} requests could not be placed in one context' if judged < len(rows) else None
    if not contexts:
        grow = _say('unavailable', apart)
    elif not growth['stretches']:
        grow = _say('unavailable', 'no two neighbouring requests of one context can be compared')
    else:
        grow = _say('partial' if apart else 'available', apart)
    return dict(components=parts, repeated=parts, cache_breaks=_breaks_support(source, contexts, facts, breaks, apart), growth=grow,
                never_used=_never_support(source, never), large_unreferenced=parts)


def _breaks_support(source, contexts, facts, breaks, apart):
    if not contexts:
        return _say('unavailable', apart)
    if not breaks['pairs']:
        return _say('unavailable', 'no context has two requests to compare')
    if breaks['breaks'] is None:
        return _say('unavailable', 'no two neighbouring requests both reported cache reads and cache writes')
    why = [apart] if apart else []
    if breaks['pairs_unknown']:
        why.append(f"{breaks['pairs_unknown']:,} of {breaks['pairs']:,} pairs did not report cache reads and writes")
    if source != 'hermes':
        why.append('no request digests, so a changed system prompt or tool set shows as unknown')
    elif facts.get('fingerprinted', 0) < sum(len(c['calls']) for c in contexts):
        why.append('a request without digests (`tokenscope cachebust on`) shows a changed system prompt, tool set or history as unknown')
    if source in ('claude-code', 'codex'):
        why.append('no end times, so an idle gap shows as unknown')
    return _say('partial' if why else 'available', '; '.join(why) or None)


def _never_support(source, never):
    if source == 'claude-code':
        return _say('partial', 'only what the transcripts list (deferred tools, skills, agent types, MCP instructions, memory files), '
                               f'not the built-in tool definitions or the system prompt; {INTERNAL}') if never else \
            _say('unavailable', 'no line in the transcripts read says what was loaded')
    if source == 'hermes':
        return _say('partial', 'only the number of tool definitions in a request, not their names, for sessions recorded while '
                               '`tokenscope cachebust` was on') if never else \
            _say('unavailable', 'Hermes does not record what was loaded; `tokenscope cachebust on` records the number of tool definitions')
    return _say('unavailable', f'no record of what {source} loaded is read, only its tool results')


def build(rows, contexts, facts=None, *, days=7, top=5, session=None, ttl=cachebust.TTL_S):
    """Pure. rows: answered main calls; contexts: `_context` dicts with their calls (in time order) and items."""
    facts, out = facts or {}, []
    for ctx in contexts:
        _place(ctx)
    for source in ('hermes', *sources.AGENT_READERS, 'sdk'):
        mine = [r for r in rows if source_of(r['profile']) == source]
        if not mine:
            continue
        ctxs, fact, never = [c for c in contexts if c['source'] == source], facts.get(source, {}), None
        covered = [c for c in ctxs if c['covered']]
        if fact.get('found'):
            never = _never(fact, top)
        elif fact.get('counted'):
            never = sorted(fact['counted'], key=lambda c: -c['without_recorded_use_at_least'])
        growth, breaks = _growth(ctxs, top), _breaks(ctxs, top, ttl)
        support = _support(source, ctxs, fact, mine, growth, breaks, never)

        def given(item, value, support=support):
            return value() if support[item]['state'] != 'unavailable' else None

        named = source == 'claude-code'
        out.append(dict(
            source=source, profiles=sorted({r['profile'] for r in mine}),
            sessions=len({measure.session_key(r) for r in mine if r['session_id']}), contexts=len(ctxs),
            requests_without_context=len(mine) - sum(len(c['calls']) for c in ctxs), support=support, measured=_measured(mine),
            components=given('components', lambda: dict(basis='estimated', method=ESTIMATE, parts=_components(covered))),
            unexplained=given('components', lambda: _unexplained(covered)),
            largest_request=given('components', lambda: _largest(covered)),
            cache_breaks=given('cache_breaks', lambda: breaks), growth=given('growth', lambda: growth),
            never_used=given('never_used', lambda: dict(
                basis='recorded use', meaning=NEVER, sessions_read=len({c['session'] for c in fact['found'].values()} if named else never),
                named=never if named else None, counted=None if named else never[:top])),
            large_unreferenced=given('large_unreferenced', lambda: _large(covered, top))))
    return dict(schema=SCHEMA, window_days=int(days) if float(days).is_integer() else days,
                session=None if session is None else sources.sid8(session), sources=out)


# ---- text --------------------------------------------------------------------------------------------------------

def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _est(v):
    return 'unknown' if v is None else f'~{v:,}'


def _who(x):
    return x['session'] + (' (subagent)' if x['subagent'] else '')


def _parts(parts, top=3):
    return ', '.join(f"{p['component']} {_est(p['est_tokens'])}" for p in parts[:top]) or 'none of the named parts'


def _why(support):
    return [f"  partial: {support['reason']}"] if support['state'] == 'partial' else []


def _text_components(d, top):
    big, u, parts = d['largest_request'], d['unexplained'], d['components']['parts']
    lines = _why(d['support']['components'])
    if big:
        lines.append(f"LARGEST PROMPT  {_who(big)} request {big['request']:,}: {big['measured_prompt_tokens']:,} tokens measured")
        shown, rest = big['components'][:top], big['components'][top:]
        shown += [dict(component=f'{len(rest)} more', est_tokens=sum(p['est_tokens'] for p in rest))] if rest else []
        lines += [f"  {p['component']:<28} {_est(p['est_tokens']):>12} estimated" for p in shown]
        left = big['unexplained_tokens']
        lines.append(f"  {'not explained':<28} " + ('unknown: the estimate is larger than the prompt' if left is None else
                                                    f'{_est(left):>12} measured minus estimated'))
    lines.append('1 REPEATED ACROSS REQUESTS (estimated)')
    lines += [f"  {p['component']:<28} {p['items']:>5,} items {_est(p['est_tokens']):>11} once, {_est(p['est_resent_tokens']):>13} "
              f"sent again, in {p['requests']:,} requests" for p in parts[:top]] or ['  no part with a recorded size']
    if len(parts) > top:
        lines.append(f'  {len(parts) - top} more (--top, --json)')
    whole = u['of_measured_input_tokens']
    lines.append(f"  not explained: {_est(u['tokens'])}" + (f" ({u['tokens'] / whole:.0%} of their measured input)" if whole else '')
                 + f" over {u['requests']:,} requests" + (f"; in {u['requests_estimate_too_large']:,} more the estimate is larger than "
                                                          'the prompt' if u['requests_estimate_too_large'] else ''))
    return lines


def _text_breaks(b):
    lines = [f"2 CACHED PREFIX INVALIDATED (measured): {measure.figure(b['breaks'], b['pairs_unknown'])} times in {b['pairs']:,} pairs of requests"
             + (f"; {b['prompt_got_shorter']:,} more prompts only got shorter" if b['prompt_got_shorter'] else '')]
    return lines + [f"  {c:<16} {v['breaks']:>5,}  {v['lost_tokens']:>12,} cached tokens not read again ({v['evidence']})"
                    for c, v in sorted(b['by_cause'].items(), key=lambda kv: -kv[1]['lost_tokens']) if v['breaks']]


def _text_growth(g, top):
    lines = [f"3 GROWING OVER A SESSION: {_n(g['growth_tokens'])} tokens measured, in {g['growing']:,} of {g['stretches']:,} stretches "
             'without a compaction, model change or unknown size']
    if g['components'] is not None:
        u = g['unexplained']
        lines.append(f"  entered (estimated): {_parts(g['components'], top)}")
        lines.append(f"  not explained: {_est(u['tokens'])} of {_n(u['of_growth_tokens'])} measured"
                     + (f"; in {u['stretches_estimate_too_large']:,} stretches the estimate is larger than the growth"
                        if u['stretches_estimate_too_large'] else ''))
    return lines + [f"  {_who(r)} requests {r['first_request']}-{r['last_request']}: {r['first_prompt_tokens']:,} to "
                    f"{r['last_prompt_tokens']:,} measured" + (f"; entered {_parts(r['components'])} estimated" if r['components'] is not None else '')
                    for r in g['top']]


def _text_never(v):
    lines = [f"4 LOADED, NO RECORDED USE in the {v['sessions_read']:,} sessions read (a use that was not recorded cannot be ruled out)"]
    for k in v['named'] or ():
        if not k['use_recorded']:
            lines.append(f"  {k['component']}: loaded {k['loaded']:,} times; whether they were used is not recorded")
            continue
        lines.append(f"  {k['component']}: {k['without_recorded_use']:,} of {k['loaded']:,} names, over {k['sessions']:,} sessions that list them"
                     + (f"; {k['not_judged']:,} not judged (unreadable lines)" if k['not_judged'] else ''))
        lines += [f"    {n['name']} ({_est(n['est_tokens'])} estimated, {n['sessions']:,} sessions)" for n in k['names']]
    return lines + [f"  {c['session']}: {c['loaded']:,} tool definitions in a request, {c['called']:,} tool names called, so at least "
                    f"{c['without_recorded_use_at_least']:,} without a recorded call" for c in v['counted'] or ()]


def _text_large(w):
    return [f"5 LARGE, NOT REFERENCED LATER (estimated): {w['found']:,} of {w['large_results']:,} results of {w['min_est_tokens']:,}+ tokens"
            + (f"; {w['not_judged']:,} could not be judged" if w['not_judged'] else '')] + [
        f"  {_who(r)} {r['component']}: {_est(r['est_tokens'])}, in {r['requests']:,} requests" for r in w['top']]


def _text_source(d, top):
    m = d['measured']
    lines = ['', f"== {d['source']} ({', '.join(d['profiles'])}): {d['sessions']:,} sessions, {m['requests']:,} requests",
             f"MEASURED  input {measure.figure(m['input_tokens'], m['input_unknown'])}; read from cache "
             f"{measure.figure(m['cache_read_tokens'], m['cache_read_unknown'])}"
             + (f" ({m['cache_read_tokens'] / m['cache_read_of_input_tokens']:.0%} of the input of the calls that reported it)"
                if m['cache_read_of_input_tokens'] else '')
             + f"; written to cache {measure.figure(m['cache_write_tokens'], m['cache_write_unknown'])}"]
    for item, key, title, text in (
            ('components', 'components', 'MADE OF, 1 REPEATED ACROSS REQUESTS', lambda _: _text_components(d, top)),
            ('cache_breaks', 'cache_breaks', '2 CACHED PREFIX INVALIDATED', _text_breaks),
            ('growth', 'growth', '3 GROWING OVER A SESSION', lambda g: _text_growth(g, top)),
            ('never_used', 'never_used', '4 LOADED, NO RECORDED USE', _text_never),
            ('large_unreferenced', 'large_unreferenced', '5 LARGE, NOT REFERENCED LATER', _text_large)):
        if d[key] is None:
            lines.append(f"{title}: unavailable. {d['support'][item]['reason']}")
        else:
            lines += text(d[key]) + ([] if item in ('components', 'large_unreferenced') else _why(d['support'][item]))
    return lines


def render(d, top=5):
    lines = [f"tokenscope composition: sessions active in the last {d['window_days']:g}d, each from its first recorded request"
             + (f"; only session {d['session']}" if d['session'] else ''),
             'measured = provider usage; estimated (~) = characters / 4. The two are never added together.']
    if not d['sources']:
        lines.append('no answered calls in this window (try a longer --days)')
    for s in d['sources']:
        lines += _text_source(s, top)
    if any(s['large_unreferenced'] and s['large_unreferenced']['found'] for s in d['sources']):
        lines += ['', f'5 means: {LARGE}. It can still have been useful.']
    return profile.fit('\n'.join(lines))


def run(args):
    home = sources.hermes_home(args.home)
    if not any((d / 'tokenscope' / 'ledger.sqlite3').is_file() for _, d in sources.profile_dirs(home, args.profile)):
        print(f'tokenscope composition: no ledger under {home} yet. Run `tokenscope init`, or pass --home <hermes home>.', file=sys.stderr)
        return 3
    try:
        rows, contexts, facts = load(home, args.profile, args.days, args.session, args.claude_dir)
    except LookupError as e:
        print(f'tokenscope composition: {e.args[0]}', file=sys.stderr)
        return 2
    session = next((r['session_id'] for r in rows), None) if args.session else None
    lost = sources.unreadable(home, args.profile)
    d = dict(build(rows, contexts, facts, days=args.days, top=args.top, session=session), unreadable_ledgers=lost)
    if lost:
        print(f"tokenscope composition: the ledger of {', '.join(lost)} could not be read; its sessions are missing here", file=sys.stderr)
    from . import health

    d, text = health.stamp(d, None if args.json else render(d, args.top), home, args.profile, time.time() - args.days * 86400, told=bool(lost))
    print(json.dumps(d, indent=2) if args.json else text)
    return 0
