"""`tokenscope mcp`: an MCP server (JSON-RPC 2.0 over stdio, newline-delimited, spec 2025-06-18) that exposes
TokenScope's existing reports as tools. Stdlib only: no network, no model calls. Before a tool
answers, the ledgers of agents this home already records are brought up to date (refresh.py): that writes TokenScope's own
files, never the agent's, and `--no-ingest` leaves it out. Results carry aggregates and identifiers already in the ledgers (model names, 8-hex session
ids, tool names); never prompts, replies, file paths, command lines or money. stdout carries only JSON-RPC; logs go to
stderr. Weighted units are a proxy, not billing.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

from . import breakdown, dashboard_data as dd, health, refresh, session, sources
from .attrib import waste_size
from .measure import answered, figure, incomplete, public, share_text, weighted_text
from .optimise import clean

SUPPORTED = ('2025-06-18', '2024-11-05')  # 2025-03-26 allowed JSON-RPC batches, which this server does not answer
MAX_LINE = 1 << 20  # one request line
MAX_TEXT = 64 * 1024  # one tool result (text and structuredContent each)
AGENTS = ('all', 'hermes', 'claude-code', 'codex', 'opencode')
COMPARED = AGENTS[1:]
ANNOTATIONS = {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False, 'idempotentHint': True}
ERR_READ = 'TokenScope could not read the ledgers. Run `tokenscope doctor` for details.'
ERR_BIG = 'The result was too large. Use a smaller days value, or pick one agent.'
WORST_KINDS = re.compile(r'idle_gap_cache_rebuilds|results_over_\d+k_tokens|unreferenced_large_results_heuristic')
PROSE = frozenset({'reasons', 'action', 'fix', 'verify', 'limitations', 'risk', 'note', 'heuristic_note', 'caveat', 'conclusion', 'text', 'title', 'not_judged', 'reason', 'not_named', 'counted', 'entered_basis'})
NOTE = 'Weighted units are a proxy for token load, not billing. Unknown usage is counted, never treated as zero.'
CAVEATS = {
    'hermes': 'Hermes ledgers record request timing, so latency is available where the route reports it.',
    'claude-code': 'Read from Claude Code transcripts: no request timing, so no latency; some token fields can be unknown.',
    'codex': 'Read from Codex session files: no request timing, so no latency; cache writes are unknown on some builds.',
    'opencode': 'Read from the OpenCode database: token totals are a lower bound.',
}
SDK_CAVEAT = 'Recorded by the agent itself through the SDK or OTLP: only what it sends is known.'

_DAYS = {'type': 'integer', 'minimum': 1, 'maximum': 90, 'default': 7, 'description': 'How many days back to look (1-90).'}
# Tools that also read transcripts / tool results (the slow scan) look back at most 30 days.
_DAYS30 = dict(_DAYS, maximum=30, description='How many days back to look (1-30).')
_AGENT = {'type': 'string', 'enum': list(AGENTS), 'default': 'all',
          'description': "Which agent's ledgers: 'all', 'hermes', 'claude-code', 'codex' or 'opencode'."}
_LIMIT = {'type': 'integer', 'minimum': 1, 'maximum': 50, 'default': 10, 'description': 'How many rows to return (1-50).'}
_SESSION = {'type': 'string', 'pattern': '^(latest|[0-9a-f]{8})$', 'default': session.LATEST,
            'description': "The 8-hex session id that expensive_sessions returns, or 'latest' for the session with the newest call."}
STEPS = 5  # steps, rebuilds, children and parts of a step that `explain_session` lists


def _tool(name, title, description, props):
    return dict(name=name, title=title, description=description, annotations=dict(ANNOTATIONS, title=title),
                inputSchema={'type': 'object', 'properties': props, 'additionalProperties': False})


TOOLS = [
    _tool('usage_summary', 'Token usage summary',
          'Use when the user asks how many tokens they used, or where usage went: totals, per day, per model and per '
          'agent for the last N days, with how many calls had unknown usage.', {'days': _DAYS, 'agent': _AGENT}),
    _tool('expensive_sessions', 'Most expensive sessions',
          'Use when the user asks which sessions used the most tokens. Returns the top sessions by weighted tokens '
          '(an 8-hex session id, model, calls, peak prompt size, cache rebuilds); no session content.',
          {'days': _DAYS, 'agent': _AGENT, 'limit': _LIMIT}),
    _tool('explain_session', 'Explain one session',
          'Use when the user asks why one session was heavy: its usage, the steps in which its prompt grew most and what entered just '
          'before, cache rebuilds, files read again, what it delegated and its waste findings. Reads the whole session, not a window; no '
          'session content.', {'session': _SESSION, 'agent': _AGENT}),
    _tool('context_waste', 'Context waste findings',
          'Use when the user asks why context fills up or what is wasted: repeated file reads, very large tool results '
          'and idle-gap cache rebuilds, with counts and token estimates, plus the current context-window meter.',
          {'days': _DAYS30, 'agent': _AGENT}),
    _tool('recommendations', 'Ranked recommendations',
          "Use when the user asks what to change to use fewer tokens. Returns TokenScope's rule-based findings, grouped into problems, with "
          'evidence level, impact, risk, limitations and how to verify. Nothing is applied and no savings are promised.',
          {'days': _DAYS30, 'agent': _AGENT}),
    _tool('cache_efficiency', 'Prompt-cache efficiency',
          'Use when the user asks about prompt caching: cache-read share of input, cache-write tokens, per day and per '
          'model, and idle-gap cache rebuilds.', {'days': _DAYS30, 'agent': _AGENT}),
    _tool('compare_agents', 'Compare agents',
          'Use when the user asks how Hermes, Claude Code, Codex, OpenCode and agents recorded through the SDK compare: calls, weighted tokens, cache share, '
          'unknown counts and what each source can and cannot measure (for example no latency from transcripts).',
          {'days': _DAYS}),
]
BY_NAME = {t['name']: t for t in TOOLS}


def _only(home, agent):
    """Ledger names for an agent choice (None = every ledger). No match gives a name nothing carries, never 'all'."""
    if agent == 'all':
        return None
    if agent == 'hermes':
        return [n for n, _ in sources.profile_dirs(home, agents=False)] or ['-none-']
    return [f'agent:{agent}']


def _label(profile):
    return profile[6:] if profile.startswith('agent:') else 'hermes'


def _agents(profiles):
    """Profile names as the agent names this server uses (a Hermes profile name is not sent)."""
    return sorted({_label(p) for p in profiles})


def _agg(home, only, days, now):
    """Aggregate of the requests in the window: calls, weighted, unknown counts, token sums, cache share, latency."""
    since = now - days * 86400
    rows = sources.load_attempts(home, only, since)  # totals: failed attempts used resources too
    meta = sources.load_sessions(home, only, folders=False)
    mult = sources.load_config(home).get('multipliers')
    w, w_unknown, span = breakdown._price(rows, meta, mult)
    starts = sources.profile_starts(home, only)
    if not rows and not starts:  # an agent nothing was ever recorded for: unknown, where a quiet one has 0
        w = None
    sums, unknown = breakdown._sums(rows)
    lat = [r['ended_at'] - r['started_at'] for r in rows if answered(r) and r['ended_at'] is not None and r['ended_at'] >= r['started_at']]
    out = dict(calls=len(rows), failed_calls=breakdown._failed(rows), weighted=None if w is None else round(w),
                weighted_bounds=public(span), unknown_usage_calls=w_unknown, **sums,
                unrecorded_profiles=_agents(sources.unrecorded(starts, {r['profile'] for r in rows}, since)),
                unknown_rows=unknown, cache_read_share=breakdown._cache_share(rows), latency_p50_s=breakdown._pct(lat, 0.5))
    return incomplete(out, _agents(sources.unreadable(home, only, since)))


def _by_agent(home, days, now):
    """The four known agents, each also when nothing is recorded for it, then every agent recorded through the SDK."""
    others = [n[6:] for n, _ in sources.profile_dirs(home) if n.startswith('agent:') and n[6:] not in COMPARED]
    return {a: _agg(home, _only(home, a), days, now) for a in (*COMPARED, *others)}


def _num(v):
    return 'unknown' if v is None else f'{v:,}'


def _units(d):
    """Weighted units as text: 'at least' when calls without usage, or a whole unreadable ledger, are missing from them."""
    return weighted_text(d['weighted'], d.get('unknown_usage_calls') or d.get('weighted_unknown_rows') or d.get('unreadable_ledgers'),
                         d.get('weighted_bounds'))


def _pct(v):
    return share_text(v)


def _new(d):
    """Said beside a total whose period began before a profile's record did."""
    names = d['unrecorded_profiles']
    return f" ({', '.join(names)} not recorded for all of this period)" if names else ''


def _unread(cov):
    """A coverage dict with agent names, never a Hermes profile name."""
    return dict(cov, not_checked=_agents(cov['not_checked']))


def usage_summary(home, a, now):
    only = _only(home, a['agent'])
    total = _agg(home, only, a['days'], now)
    models = dd.models(home, only, a['days'], now)['models'][:10]
    trend = dd.trend(home, only, a['days'], now)
    days = [{k: b[k] for k in ('day', 'covered', 'calls', 'weighted', 'weighted_bounds', 'weighted_unknown_rows', 'input_tokens', 'output_tokens')}
            | {'unrecorded_profiles': _agents(b.get('unrecorded_profiles', ()))} for b in trend['buckets']]
    out = dict(days=a['days'], agent=a['agent'], note=NOTE, totals=total,
               by_agent=_by_agent(home, a['days'], now) if a['agent'] == 'all' else None,
               by_model=[{k: m[k] for k in ('model', 'calls', 'weighted', 'weighted_bounds', 'weighted_unknown_rows', 'share_pct', 'input_tokens', 'output_tokens')} for m in models],
               by_day=days)
    text = (f"Last {a['days']} days ({a['agent']}): {total['calls']:,} calls, {_units(total)} weighted units "
            f"({total['unknown_usage_calls']} calls with unknown usage). " +
            ('; '.join(f"{_scrub(m['model'])} {_units(m)}" for m in models[:3]) or 'No model data.') + _new(total) + f' {NOTE}')
    return text, out


def expensive_sessions(home, a, now):
    only = _only(home, a['agent'])
    since = now - a['days'] * 86400
    rows = sources.load_attempts(home, only, since)
    d = breakdown.sessions_report(rows, sources.load_sessions(home, only, rows=rows), sources.load_config(home).get('multipliers'), a['limit'])
    keep = ('session', 'model', 'calls', 'weighted', 'weighted_bounds', 'weighted_unknown_rows', 'peak_prompt_tokens', 'cache_rebuilds',
            'duration_s', 'first_call', 'last_call', 'delegated')
    sessions = [dict({k: s[k] for k in keep}, agent=_label(s['profile'])) for s in d['sessions']]
    out = dict(days=a['days'], agent=a['agent'], note=NOTE, total_sessions=d['total_sessions'], sessions=sessions,
               unattributed=d['unattributed'])
    loose = d['unattributed']['calls']
    text = (f"Top {len(sessions)} of {d['total_sessions']} sessions, last {a['days']} days: " +
            '; '.join(f"{s['session']} ({s['agent']}) {_units(s)} units, {s['calls']} calls" for s in sessions[:5]) +
            (f". {loose:,} {'call names' if loose == 1 else 'calls name'} no session and {'is' if loose == 1 else 'are'} in none of these ({_units(d['unattributed'])} units)"
             if loose else '') + f'. {NOTE}')
    return text, out


def _unnamed(reason):
    """A reason that names ledgers, with agent names: a Hermes profile name is not sent."""
    return reason and re.sub(r'(?<=the ledger of )(.*?)(?= could not be read| was written by a newer tokenscope)',
                             lambda m: ', '.join(_agents(m[1].split(', '))), reason)


def explain_session(home, a, now):
    """`tokenscope session` without the names of files and projects."""
    index, loose = sources.session_index(home)
    asked = {n for n, _ in sources.profile_dirs(home, _only(home, a['agent']))}
    mine = {k: v for k, v in index.items() if k[0] in asked}
    newest = max((v['last'] for v in mine.values() if v['last'] is not None), default=None)
    hits = [k for k, v in mine.items() if (newest is not None and v['last'] == newest if a['session'] == session.LATEST else sources.sid8(k[1]) == a['session'])]
    if len(hits) != 1 or mine[hits[0]]['first'] is None:
        return _no_session(a, mine, hits, now)
    (key,) = hits
    s = session.explain(home, key, session.load(home, [key], index)[key], index, loose.get(key[0], 0),
                        multipliers=sources.load_config(home).get('multipliers'), top=STEPS, lost=sources.unreadable(home))
    grew, again, kids = s['growth'], s['read_again'], s['children']
    keep = ('session', 'model', 'other_models', 'calls', 'failed_calls', 'weighted', 'weighted_bounds', 'weighted_unknown_rows', 'peak_prompt_tokens',
            'first_call', 'last_call', 'duration_s', 'delegated', 'started_by', 'undated_calls', 'calls_without_session', 'counters', 'cache_read_share',
            'cache_read_unknown_calls', 'rebuilds')
    jumps = grew['jumps'] and [dict(j, entered=j['entered'] and j['entered'][:STEPS], entered_left_out=len((j['entered'] or ())[STEPS:])) for j in grew['jumps']]
    out = dict(agent=a['agent'], note=NOTE, session=dict(
        {k: s[k] for k in keep}, agent=_label(key[0]), growth=dict(grew, jumps=jumps), read_again={k: v for k, v in again.items() if k != 'files'},
        children=dict(kids, reason=_unnamed(kids['reason']),
                      largest=kids['largest'] and [dict({k: v for k, v in c.items() if k != 'profile'}, agent=_label(c['profile'])) for c in kids['largest']]),
        findings=_findings(dict(f, what=f['kind'].replace('_', ' '), heuristic=bool(f.get('heuristic'))) for f in s['findings']),
        tool_output=_unread(s['tool_output'])))
    text = (f"Session {s['session']} ({_label(key[0])}, {_scrub(s['model'])}): {s['calls']:,} calls, {_units(s)} weighted units, largest prompt "
            f"{_num(s['peak_prompt_tokens'])} tokens, cache-read share {_pct(s['cache_read_share'])}. " + _grew(grew)
            + f" Cache rebuilds: {figure(s['rebuilds']['count'], s['rebuilds']['unknown_calls'])}."
            + (f" Files read again: not checked, {again['reason']}." if again['count'] is None else
               f" Files read again: {session._count(again)}" + (f", {session._least(again['est_repeat_tokens'], again['image_results'])} tokens (estimated)" if again['count'] else '') + '.')
            + (f" Children: unknown, {_unnamed(kids['reason'])}." if kids['count'] is None else
               f" Children: {session._count(kids)}, {_units(kids)} units; {kids['counted']}." if kids['count'] else
               f" Children: none {'found' if kids['reason'] else 'recorded'}.")
            + ' Waste findings: ' + ('; '.join(f"{f['what']}: {f['count']} ({'' if f.get('image_results') else '~'}{waste_size(f)}), {f['fix']}"
                                               for f in out['session']['findings'])
                                     or ('none' if s['tool_output']['status'] == 'checked' else 'none in what could be checked'))
            + (f". What tools returned was not all read: {s['tool_output']['reason']}" if s['tool_output']['reason'] else '') + f'. {NOTE}')
    return text, out, ([key[0]], index[key]['first'])


def _no_session(a, mine, hits, now):
    """Nothing is guessed: why there is no one session to explain, and those it could be."""
    latest = a['session'] == session.LATEST
    why = ('No call here names a session' if not mine else
           'No call of this session has a usable start time, so they have no order' if len(hits) == 1 else
           ('No call here has a usable start time' if latest else 'No session here has this id') if not hits else
           f"{len(hits)} sessions {'share the newest call time' if latest else 'have this id'}")
    could = sorted(hits if len(hits) > 1 else mine, key=lambda k: (-(mine[k]['last'] or 0), k))
    rows = [dict(session=sources.sid8(k[1]), agent=_label(k[0]), calls=mine[k]['calls'], last_call=breakdown._iso(mine[k]['last'])) for k in could[:session.SHOWN]]
    more = len(could) - len(rows)
    same = len(hits) > 1 and not latest and len({r['agent'] for r in rows}) < len(rows)
    text = (f'{why}.' + (' Sessions it could be: ' if len(hits) > 1 else ' The newest sessions: ' if rows else '')
            + '; '.join(f"{r['session']} ({r['agent']}), {r['calls']:,} calls, last {r['last_call'] or 'unknown'}" for r in rows)
            + (f'; and {more:,} more' if more else '') + ('.' if rows else '')
            + (' `tokenscope session PROFILE/ID` in a terminal tells them apart.' if same else ''))
    out = dict(agent=a['agent'], note=NOTE, session=None, reason=why, candidates=rows, total_candidates=len(could))
    return text, out, (sorted({k[0] for k in mine}), min((v['first'] for v in mine.values() if v['first'] is not None), default=now))


def _grew(g):
    if not g['jumps']:
        return f"Where its prompt grew is unknown: {g['reason']}." if g['jumps'] is None else 'No call had a larger prompt than the one before it.'
    j = g['jumps'][0]
    part, rest = (j['entered'] or [None])[0], j['not_named_tokens']
    return (f"Its prompt grew most at call {j['call']:,}, by {j['growth_tokens']:,} tokens" + ('' if j['entered'] is None else '; just before it entered '
            + (f"{_scrub(part['name'])} {session._least(part['est_tokens'], part['image_results'])} (estimated)" if part else 'nothing with a recorded size')
            + (f', and ~{rest:,} are not named (messages, replies)' if rest else '')) + '.')


def _waste(home, only, days, now):
    d = dd.waste(home, only, days, now)
    return d, _findings(d['findings'])


def _findings(findings):
    found = []
    for f in findings:  # 'worst' only for kinds known to carry a tool name or an idle-gap bucket, never a file or command
        found.append({k: f[k] for k in ('kind', 'what', 'count', 'tokens', 'heuristic', 'fix')} |
                     ({'worst': f['worst']} if WORST_KINDS.fullmatch(f['kind']) else {}) |
                     ({'image_results': f['image_results']} if f.get('image_results') else {}))
    return found


def context_waste(home, a, now):
    only = _only(home, a['agent'])
    d, found = _waste(home, only, a['days'], now)
    c = dd.context(home, only, now)
    ctx = {k: c[k] for k in ('status', 'context_tokens', 'cap', 'pct', 'handoff_soon', 'handoff_now')}
    ctx['chats'] = [dict({k: x[k] for k in ('session', 'status', 'context_tokens', 'cap', 'pct', 'cap_source', 'measured_at')},
                         agent=_label(x['profile'])) for x in c['chats']]
    ctx['unread'] = [dict({k: x[k] for k in ('reason', 'measured_at')}, agent=_label(x['profile'])) for x in c['unread']]
    out = dict(days=a['days'], agent=a['agent'], note=d['estimate_note'], heuristic_note=d['heuristic_note'],
               unknown_cache_write_calls=d['unknown_cache_write_calls'], findings=found, context=ctx,
               tool_output=_unread(d['tool_output']))
    none = {'no_calls': 'no calls recorded, so nothing was checked', 'checked': 'no waste findings'}.get(
        d['tool_output']['status'], 'no idle-gap rebuilds found; tool results were not all checked')
    unread = sources.not_checked_text(out['tool_output'])
    text = (f"Last {a['days']} days ({a['agent']}): " + ('; '.join(f"{f['what']}: {f['count']} ({'' if f.get('image_results') else '~'}{waste_size(f)})" for f in found)
                                                           or none)
            + (f'. {unread.rstrip(".")}' if unread else '')
            + (f". {d['unknown_cache_write_calls']} calls did not report cache writes, so rebuilds may be missing" if d['unknown_cache_write_calls'] else '')
            + '. Token figures are estimates.'
            + ''.join(f" Context of the latest {x['agent']} chat: {x['context_tokens']:,} of {x['cap']:,} tokens ({x['status']}, "
                      f"measured {x['measured_at']}{', default size' if x['cap_source'] == 'default' else ''})." for x in ctx['chats'])
            + ''.join(f" No context reading for {x['agent']}: {x['reason']}." for x in ctx['unread']))
    return text, out


def recommendations(home, a, now):
    d = dd.optimise(home, _only(home, a['agent']), a['days'], now)
    keep = ('priority', 'id', 'problem', 'relation', 'rule', 'status', 'evidence_level', 'title', 'scope', 'impact', 'action', 'risk',
            'verify', 'limitations', 'overlaps_with')
    out = dict(days=a['days'], agent=a['agent'], note=d['note'], conclusion=d['conclusion'], coverage=d['coverage'], total=d['total'], total_problems=d['total_problems'],
               problems=[{k: p[k] for k in ('priority', 'id', 'title', 'note', 'findings', 'members')} for p in d['problems']],
               tool_output=_unread(d['tool_output']))
    for each in (dd.MAX_DETAILS, 4, 2, 1):  # findings told in full per problem: fewer when the answer would be too large to send
        first = {i for p in d['problems'] for i in p['findings'][:each]}
        out['findings'] = [{k: f[k] for k in keep} for f in d['findings'] if f['id'] in first]
        if len(json.dumps(out)) < MAX_TEXT * 3 // 4:
            break
    by = {f['id']: f for f in d['findings'] if f['id'] in first}
    said = lambda f: (f"{_scrub(f['title'], 'title')} [{f['evidence_level']}]"  # noqa: E731
                      + (f" ({f['relation_text']})" if f['relation_text'] else ''))
    text = (f"{d['conclusion']}: {d['total']} finding(s) in {d['total_problems']} problem(s), last {a['days']} days. " +
            ' '.join(f"{p['priority']}. {'; also: '.join(said(by[i]) for i in p['findings'] if i in by)}"
                     + (f"; and {more} more" if (more := sum(i not in by for i in p['findings'])) else '') + '.' for p in d['problems'])
            + f" {d['note']}."
            + ''.join(f' Not checked for unusual use: {x}.' for x in d['coverage']['not_judged'])
            + (f" {sources.not_checked_text(out['tool_output'])}" if out['tool_output']['not_checked'] else ''))
    return text, out


def cache_efficiency(home, a, now):
    only = _only(home, a['agent'])
    keep = ('calls', 'input_tokens', 'cached_input_tokens', 'cache_write_tokens', 'unknown_rows', 'unknown_usage_calls', 'cache_read_share')
    total = {k: v for k, v in _agg(home, only, a['days'], now).items() if k in keep}
    models = [{k: m[k] for k in ('model', 'calls', 'cache_read_share', 'cached_input_tokens', 'cache_write_tokens')}
              for m in dd.models(home, only, a['days'], now)['models'][:10]]
    byday = [{k: b[k] for k in ('day', 'covered', 'cache_read_share')} for b in dd.trend(home, only, a['days'], now)['buckets']]
    waste, found = _waste(home, only, a['days'], now)
    # calls without a count, or, when more, the calls that could be a rebuild: those with a 0 that says nothing are in it too
    dark = max(total['unknown_rows']['cache_write_tokens'], waste['unknown_cache_write_calls'])
    rebuilds = next((f for f in found if f['kind'] == 'idle_gap_cache_rebuilds'), None)
    out = dict(days=a['days'], agent=a['agent'], note=NOTE, totals=total, by_model=models, by_day=byday, idle_rebuilds=rebuilds)
    text = (f"Cache-read share {_pct(total['cache_read_share'])}{' of calls that reported it' if total['unknown_rows']['cached_input_tokens'] else ''}, "
            f"cache-write tokens {figure(total['cache_write_tokens'], total['unknown_rows']['cache_write_tokens'])} "
            f"(last {a['days']} days, {a['agent']}). " + (f"{rebuilds['count']} idle-gap rebuilds, ~{_num(rebuilds['tokens'])} tokens."
                                                          if rebuilds else 'Idle-gap rebuilds: unknown.' if waste['idle_gap_rebuilds'] is None
                                                          else 'No idle-gap rebuilds found.')
            + (f" {dark} calls did not report cache writes, so rebuilds may be missing." if dark else ''))
    return text, out


def compare_agents(home, a, now):
    agents = {}
    for name, v in _by_agent(home, a['days'], now).items():
        agents[name] = dict(v, latency_available=v['latency_p50_s'] is not None, caveat=CAVEATS.get(name, SDK_CAVEAT),
                            has_data=v['calls'] > 0)
    out = dict(days=a['days'], note=NOTE + ' Agents report different fields, so compare shares, not absolute totals.', agents=agents)
    text = (f"Last {a['days']} days: " + '; '.join(f"{n} {v['calls']:,} calls, {_units(v)} units, cache {_pct(v['cache_read_share'])}"
                                                  f"{_new(v)}" for n, v in agents.items()) + '. Transcript sources (Claude Code, Codex) have no latency.')
    return text, out


RUN = dict(usage_summary=usage_summary, expensive_sessions=expensive_sessions, explain_session=explain_session, context_waste=context_waste,
           recommendations=recommendations, cache_efficiency=cache_efficiency, compare_agents=compare_agents)


# A model id as routers write it (openrouter/anthropic/claude-x, accounts/fireworks/models/x) has the slashes of a path. Those of
# known routers are kept; any other name of three parts or more is taken for a path.
_ROUTED = (r'(?<![\w.~@/\\-])(?:(?:(?:openrouter|litellm_proxy|vercel_ai_gateway|fireworks_ai|together_ai|deepinfra|nvidia_nim|huggingface|bedrock|vertex_ai'
           r'|azure_ai|groq|novita|replicate)/){1,2}|accounts/[\w.-]+/(?:models|routers|deployments)/)[\w.@-]+(?:/[\w.@-]+)?(?![\w/\\])')
_PATHISH = re.compile(rf'(?P<model>{_ROUTED})|[A-Za-z]:[\\/]\S*|(?:[\\/][\w.~-]+){{2,}}[\\/]?')
# Claude Code's path-encoded project dirs (C--Users-me-source-repos-app, -home-me-app). The ledger carries no cwd, so the
# real directory cannot be recovered. This machine's home dir is stripped from the front (Claude Code encodes every
# non-alphanumeric as '-'), which keeps hyphenated names intact: 'source-repos-my-app'. A dir that does not start with
# it (another user or machine) cannot be split safely, so it becomes an opaque 'project-<8 hex>'.
_ENCODED = re.compile(r'\b[A-Za-z]--[\w.-]+|(?<![\w-])-(?:Users|home|mnt|root)-[\w.-]+')  # mnt: WSL -mnt-c-Users-…


def _project(m):
    enc = m.group().rstrip('-')
    home = re.sub(r'[^A-Za-z0-9]', '-', str(Path.home())).rstrip('-').lower()
    if enc.lower() == home:
        return 'home'
    if enc.lower().startswith(home + '-'):
        return enc[len(home) + 1:]
    return 'project-' + sources.sid8(enc)


def _text(s):
    return _PATHISH.sub(lambda m: m['model'] or '<path>', _ENCODED.sub(_project, s))


def _scrub(v, key=''):
    """Text that came from session logs reaches the model: control characters and paths removed, every string capped
    (80 characters; 300 for fixed advice prose). Applied recursively to the whole payload."""
    if isinstance(v, str):
        return clean(_text(v), 300 if key in PROSE else 80)
    if isinstance(v, dict):
        return {k: _scrub(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub(x, key) for x in v]
    return v


def _args(tool, given):
    """Validated arguments with defaults, or an error text naming the parameter (never its value)."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        return None, 'arguments must be an object'
    props = tool['inputSchema']['properties']
    if any(k not in props for k in given):
        return None, 'unknown parameter'
    out = {}
    for name, spec in props.items():
        v = given.get(name, spec['default'])
        if spec['type'] == 'integer':
            if type(v) is float and v.is_integer():  # JSON Schema: 7.0 is an integer
                v = int(v)
            if type(v) is not int or not spec['minimum'] <= v <= spec['maximum']:
                return None, f"{name} must be an integer from {spec['minimum']} to {spec['maximum']}"
        elif 'pattern' in spec:
            if type(v) is not str or not re.fullmatch(spec['pattern'][1:-1], v):
                return None, f'{name} must be 8 hexadecimal digits or latest'
        elif v not in spec['enum'] or type(v) is not str:
            return None, f"{name} must be one of: {', '.join(spec['enum'])}"
        out[name] = v
    return out, None


MEMO_MAX = 32
_memo = {}  # (tool, args, ledger stamp, minute) -> (text, data, json): a repeated question costs no second scan


def _stamp(home):
    """Size and mtime of every file a report reads: a changed ledger changes the key."""
    out = []
    for _n, d in sources.profile_dirs(home):
        for f in ('tokenscope/ledger.sqlite3', 'tokenscope/ledger.sqlite3-wal', 'state.db', 'state.db-wal', 'tokenscope/limits.json'):
            try:
                st = os.stat(d / f)
                if st.st_size == 0:
                    continue  # a reader's empty -wal sidecar must not change the key
                out.append((str(d / f), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    return tuple(out)


def _trusted(home, only, since, text, data, told):
    """(text, data) with the data line, the same for every tool. A Hermes profile name is not sent here either."""
    found = health.trust(home, only, since)
    found['reasons'] = [re.sub(r'^(the ledger of )(.*)( could not be read| was written by a newer tokenscope)$',
                               lambda m: m[1] + ', '.join(_agents(m[2].split(', '))) + m[3], r) for r in found['reasons']]
    for name in found['stored_from']:
        # the whole name: `work` is also how the profile `work-client` begins
        found['reasons'] = [re.sub(rf'(?<= \(){re.escape(name)}(?=[,)])', _label(name), r) for r in found['reasons']]
    found['stored_from'] = {_label(n): t for n, t in sorted(found['stored_from'].items(), key=lambda x: x[1])[::-1]}
    states = {}
    for name, state in found['capture'].items():
        found['reasons'] = [_label(name) + r[len(name):] if r.startswith(f'{name}: its own') else r for r in found['reasons']]
        states.setdefault(_label(name), set()).add(state)
    found['capture'] = {k: next(s for s in ('known_gap', 'not_checked', 'partly_stored', 'reconciled') if s in v) for k, v in sorted(states.items())}
    found['unreadable_ledgers'] = _agents(found['unreadable_ledgers'])
    warn = health.line(found, told)
    return f'{warn} {text}' if warn else text, dict(data, data_trust=found)


def call_tool(home, name, arguments, now=None, ingest=None):
    """A tools/call result dict. Fixed error texts only; details go to stderr."""
    def fail(text):
        return {'content': [{'type': 'text', 'text': text}], 'isError': True}

    args, err = _args(BY_NAME[name], arguments)
    if err:
        return fail(f'Invalid arguments: {err}.')
    now = now or time.time()
    told = refresh.update(home, _only(home, args.get('agent', 'all')), on=ingest)
    key = (name, tuple(sorted(args.items())), _stamp(home), int(now // 60))
    if key not in _memo:
        saved, sources.SCAN_TTL = sources.SCAN_TTL, 30  # the loads inside one call share a ledger scan
        try:
            only = _only(home, args.get('agent', 'all'))
            text, data, *about = RUN[name](home, args, now)
            lost = sources.unreadable(home, only)
            only, since = about[0] if about else (only, now - args['days'] * 86400)  # a session is read whole, not cut at a window
            text, data = _trusted(home, only, since, text, data, bool(lost))
            if lost:  # here, so that no tool can leave it out
                text = f"INCOMPLETE: the ledger of {', '.join(map(_label, lost))} could not be read; totals are lower bounds. {text}"
                data = incomplete(data, [_label(x) for x in lost])
            data = _scrub(data)
            blob = json.dumps(data, separators=(',', ':'))
        except Exception as e:  # noqa: BLE001 - a broken ledger must not kill the server
            print(f'tokenscope mcp: {name} failed: {type(e).__name__}', file=sys.stderr)
            return fail(ERR_READ)
        finally:
            sources.SCAN_TTL = saved
            sources.scan_cache_clear()
        if len(_memo) >= MEMO_MAX:
            _memo.pop(next(iter(_memo)))
        _memo[key] = (text, data, blob)
    text, data, blob = _memo[key]
    if len(blob) > MAX_TEXT:
        return fail(ERR_BIG)
    if told:  # not part of the memo: it changes when the ledgers do not
        data = dict(data, updates=[dict(agent=e['agent'], state=e['state'], updated_at=e['updated_at']) for e in told])
        text = f'{text} {refresh.line(told)}.'
    return {'content': [{'type': 'text', 'text': clean(_text(text), 4000)}], 'structuredContent': data, 'isError': False}


def _err(rid, code, message):
    return {'jsonrpc': '2.0', 'id': rid, 'error': {'code': code, 'message': message}}


def handle(msg, home, now=None, ingest=None):
    """The JSON-RPC response for one decoded message, or None for a notification."""
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
        return _err(msg.get('id') if isinstance(msg, dict) and type(msg.get('id')) in (int, str) else None, -32600, 'Invalid Request')
    if 'id' not in msg:
        return None  # notifications (notifications/initialized, cancelled, ...) need no answer
    rid, method, params = msg['id'], msg['method'], msg.get('params') or {}
    if type(rid) not in (int, str) or not isinstance(params, dict):
        return _err(rid if type(rid) in (int, str) else None, -32600, 'Invalid Request')
    if method == 'initialize':
        from .cli import _version

        asked = params.get('protocolVersion')
        result = {'protocolVersion': asked if asked in SUPPORTED else SUPPORTED[0], 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'tokenscope', 'title': 'TokenScope', 'version': _version()}}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        reads = not (refresh.enabled() if ingest is None else ingest)  # bringing the ledgers up to date is a write
        result = {'tools': [dict(t, annotations={**t['annotations'], 'readOnlyHint': reads}) for t in TOOLS]}
    elif method == 'tools/call':
        name = params.get('name')
        if not isinstance(name, str) or name not in BY_NAME:
            return _err(rid, -32602, 'Unknown tool')
        result = call_tool(home, name, params.get('arguments'), now, ingest)
    else:
        return _err(rid, -32601, 'Method not found')
    return {'jsonrpc': '2.0', 'id': rid, 'result': result}


def _send(out, obj):
    out.write(json.dumps(obj, separators=(',', ':')).encode() + b'\n')
    out.flush()


def serve(stdin, stdout, home, now=None, ingest=None):
    """Read newline-delimited JSON-RPC from binary `stdin` until EOF; write responses to binary `stdout`."""
    while True:
        line = stdin.readline(MAX_LINE + 1)
        if not line:
            return 0
        if len(line) > MAX_LINE and not line.endswith(b'\n'):
            while (rest := stdin.readline(MAX_LINE)) and not rest.endswith(b'\n'):
                pass  # discard the remainder of the oversize line
            _send(stdout, _err(None, -32600, 'Request too large'))
            continue
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):  # includes bad UTF-8
            _send(stdout, _err(None, -32700, 'Parse error'))
            continue
        try:
            reply = handle(msg, home, now, ingest)
        except Exception as e:  # noqa: BLE001 - never let one request end the session
            print(f'tokenscope mcp: internal error: {type(e).__name__}', file=sys.stderr)
            reply = _err(msg.get('id') if isinstance(msg, dict) and type(msg.get('id')) in (int, str) else None, -32603, 'Internal error')
        if reply is not None:
            _send(stdout, reply)


def run(args):
    home = sources.hermes_home(args.home)
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # a stray print() in any imported module goes to stderr, never into the protocol stream
    try:
        return serve(sys.stdin.buffer, out, home, **({'ingest': False} if getattr(args, 'no_ingest', False) else {}))
    except KeyboardInterrupt:
        return 0
    except OSError as e:  # a closed pipe is BrokenPipeError, or EINVAL on Windows: a clean exit, but say what it was
        print(f'tokenscope mcp: I/O error, exiting: {type(e).__name__} {e.errno}', file=sys.stderr)
        return 0
