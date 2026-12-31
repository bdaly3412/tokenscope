"""JSON payloads for the dashboard tab. Pure functions over the read-only loaders; aggregates only (no prompts,
replies, arguments or raw session IDs). Weighted units are proxy, not billing; no savings or dollar claims."""

import time

from . import attrib, breakdown, health, roundtrip, sources, summary
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .measure import UNBOUNDED, incomplete, least_share, percent

MAX_RECS = 5  # recommendations, and problems of `optimise`
MAX_DETAILS = 8  # findings shown in full in one problem; the others are named and counted
TOP_SESSIONS = 10


# The routes that read tool output, which takes longest: a server computes the others first. These are tiny and never wait.
HEAVY = frozenset({'tools', 'composition', 'waste', 'optimise', 'recommendations', 'health'})
NO_TURN = frozenset({'trust', 'context'})


def _only(only):
    return list(only) if only else None


def clamp_days(days):
    """1..90; 0 and negatives are 1, never the default."""
    return max(1, min(int(days), 90))


def to_100(rows, truncated=False):
    """Top-N shares [[name, pct]] -> rows that total 100. Only when rows were really cut off (`truncated`) is the
    remainder an 'other' row; otherwise rounding drift (+-1..2) is absorbed by the largest row. No weight at all
    (sum 0) or no rows stays as is, never 'other 100%'."""
    rows = [list(r) for r in rows]
    rest = round(100 - sum(p for _, p in rows), 9)  # shares next to 0 and 100 have decimals
    if not rows or not sum(p for _, p in rows):
        return rows
    if truncated and rest >= 1:
        return rows + [['other', rest]]
    big = max(range(len(rows)), key=lambda k: rows[k][1])
    rows[big][1] = round(rows[big][1] + rest, 9) if rest else rows[big][1]
    return rows


def overview(home, only=None, days=7, now=None):
    now = now or time.time()
    keep = ('calls', 'failed_calls', 'weighted', 'weighted_bounds', 'unknown_usage_calls', 'share_basis', 'covered', 'prev_covered', 'prev_weighted', 'change_pct', 'uncovered_profiles', 'silent_profiles', 'by_model',
            'by_profile', 'by_project')

    def pick(d):  # by_project -> [[name, pct of weighted]], the same shape as by_model / by_profile
        total = d['weighted'] or 1
        return {k: to_100([[n, percent(w, total)] for n, w in d[k]] if k == 'by_project' else d[k], d['truncated'][k] or (k == 'by_project' and sum(w for _, w in d[k]) < (d['weighted'] or 0)))  # left-out weight = cut
                if k.startswith('by_') else d.get(k, []) if k.endswith('_profiles') else d[k] for k in keep}

    # The 24-hour filter requests identical windows. Build once so both comparisons share the same snapshot.
    today = pick(summary.build(home, _only(only), 1, now, light=True, scope_sessions=True))
    week = today if days == 1 else pick(summary.build(home, _only(only), days, now, light=True, scope_sessions=True))
    lost = sources.unreadable(home, _only(only))
    short = health.trust(home, _only(only), now - days * 86400)['stored_from']  # ledgers that hold only a part of these days
    return dict(label=LABEL, week_days=days, today=incomplete(today, lost), week=incomplete(week, lost),
                stored_from={name: time.strftime('%Y-%m-%d', time.gmtime(t)) for name, t in short.items()})


def _breakdown(home, only, days, now, pad=0, *, folders=True):
    """(rows from the last `days` (+pad) days, session meta, config multipliers) for the breakdown routes."""
    now = now or time.time()
    cfg = sources.load_config(home)
    rows = sources.load_attempts(home, _only(only), now - (days + pad) * 86400)
    return rows, sources.load_sessions(home, _only(only), folders=folders), cfg.get('multipliers'), now


def models(home, only=None, days=7, now=None):
    rows, meta, mult, now = _breakdown(home, only, days, now, folders=False)
    # `weights`: how weighted units are formed, so the page can explain the metric without hard-coding it
    d = dict(breakdown.models_report(rows, meta, mult, recorded=bool(rows or sources.profile_starts(home, _only(only)))), days=days, weights=dict(DEFAULT_WEIGHTS), model_multipliers=bool(mult))
    return incomplete(d, sources.unreadable(home, _only(only)))


def sessions(home, only=None, days=7, now=None, *, profile_calls=False):
    rows, meta, mult, now = _breakdown(home, only, days, now)
    d = dict(breakdown.sessions_report(rows, meta, mult, TOP_SESSIONS, profile_calls=profile_calls), days=days)
    return incomplete(d, sources.unreadable(home, _only(only)))


def trend(home, only=None, days=14, now=None, *, detail=False):
    """`detail` adds usage by agent and cache reuse to each day (breakdown.trend_report)."""
    rows, meta, mult, now = _breakdown(home, only, days, now, pad=1, folders=False)
    d = breakdown.trend_report(rows, meta, days, now, mult, covered_from=sources.profile_starts(home, _only(only)), detail=detail)
    return incomplete(d, sources.unreadable(home, _only(only)))


def anomalies_report(home, only=None, days=28, now=None):
    from . import anomalies
    rows, meta, mult, now = _breakdown(home, only, days, now, pad=anomalies.BASELINE_DAYS + 2)
    lost = sources.unreadable(home, _only(only))
    starts = sources.profile_starts(home, _only(only))
    past = None if lost else anomalies.past_of(home, _only(only), rows, starts, now, days, meta=meta, multipliers=mult)
    out = anomalies.report(rows, meta, now, days, mult, covered_from=starts, lost=lost, past=past)
    return incomplete(dict(out, assessment=assessment(out['judged'])), lost)


def assessment(judged):
    """Whether days and sessions could be judged, in one word each, from the report's own `judged`: 'assessed', 'insufficient_history'
    (there are some, but how many are unusual is unknown; `judged` has the reasons) or 'nothing_to_assess' (no sessions in the
    recent window). Not from the scores: a session equal to a flat baseline has none and is judged. A zero count is only
    meaningful when 'assessed'."""
    word = lambda k: 'assessed' if k['unusual'] is not None else 'insufficient_history'
    return dict(days=word(judged['days']), sessions=word(judged['sessions']) if judged['sessions']['of'] else 'nothing_to_assess')


def tools(home, only=None, days=7, now=None, trips=False):
    """`trips` adds the round-trip report: one more ledger read, so only the page that shows it asks for it."""
    now = now or time.time()
    since = now - days * 86400
    results, read = sources.load_outputs(home, _only(only), since)
    cov = sources.output_coverage(sources.load_attempts(home, _only(only), since), read)
    d = attrib.tools_report(results, top=15)
    for t in d['tools'] + d['terminal_families']:
        t['upper_bound'] = t['upper_bound_calls'] > 0
    keys = ('note', 'terminal_note', 'tool_results', 'bounded_results', 'cce_calls', 'cce_calls_terminal',
            'cce_calls_mcp', 'tools', 'terminal_families')
    out = dict({k: d[k] for k in keys}, days=days, tool_output=cov)
    if trips:
        out['round_trips'] = roundtrip.public(roundtrip.analyse(
            sources.load_requests(home, _only(only), since, columns=roundtrip.COLUMNS), results,
            multipliers=sources.load_config(home).get('multipliers') or {}, top=8, meta=sources.load_sessions(home, _only(only), folders=False)))
    return out


def _images(f):
    """How many results of a finding held an image, whose size is not recorded: its tokens are then the least they can be."""
    return {'image_results': f['image_results']} if f.get('image_results') else {}


def waste(home, only=None, days=7, now=None):
    now = now or time.time()
    since = now - days * 86400
    rows = sources.load_attempts(home, _only(only), since, columns=attrib.WASTE_COLUMNS)
    results, read = sources.load_outputs(home, _only(only), since)
    d = attrib.waste_report(rows, results)
    out = dict(days=days, tool_output=sources.output_coverage(rows, read), heuristic_note=d['heuristic_note'], estimate_note='tokens are chars/4 or ledger counts: estimates',
               **{k: d[k] for k in ('unknown_cache_write_calls', 'idle_gap_rebuilds', 'idle_gap_rebuilds_unknown',
                                    'failed_calls_left_out', 'other_attempts_left_out')},
                findings=[dict(what=f['kind'].replace('_', ' '), kind=f['kind'], count=f['count'], tokens=f['tokens'],
                               worst=f['worst'], heuristic=bool(f.get('heuristic')), fix=f['fix'], **_images(f)) for f in d['findings']])
    return incomplete(out, sources.unreadable(home, _only(only)))


def context(home, only=None, now=None):
    """Latest main chat of each ledger (fresh first, `default` = the hub chat pinned first; idle chats last) and, in
    `unread`, the ledgers that have calls but no reading. Top-level fields mirror chats[0]; an idle chat reports status
    'idle'. Caps, hand-off thresholds and the idle limit come from summary, so the page never hard-codes them. Not cached
    by the route: age moves with the clock."""
    unread = []
    chats = [dict(c, measured_at=_iso(c['started_at'])) for c in summary.context_chats(home, _only(only), now, unread=unread)]
    lim = summary.limits(home)
    first = chats[0] if chats else dict(status='unknown', context_tokens=None, pct=None, session=None, profile=None,
                                        cap=lim['cap'], handoff_soon=lim['soon'], handoff_now=lim['now'])
    return dict(stale_s=summary.STALE_S, chats=chats, unread=[dict(u, measured_at=_iso(u['started_at'])) for u in unread],
                attention=attention(chats), **{k: first[k] for k in ('status', 'context_tokens', 'pct', 'session', 'profile',
                                                                     'cap', 'handoff_soon', 'handoff_now')})


ATTENTION = ('handoff now', 'handoff soon')


def attention(chats):
    """The chat a hand-off warning is about: the most urgent non-idle chat at or past a hand-off threshold, or None.
    An idle chat (last call older than summary.STALE_S) is never a warning: its reading is old, not live."""
    hot = [c for c in chats if c['status'] in ATTENTION]
    return min(hot, key=lambda c: (ATTENTION.index(c['status']), -c['context_tokens'])) if hot else None


def _iso(epoch):
    return None if epoch is None else time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))


def windows(home, only=None, now=None):
    now = now or time.time()
    cfg = sources.load_config(home)
    d = attrib.windows_report(sources.load_attempts(home, _only(only), now - 7 * 86400), now,
                              multipliers=cfg.get('multipliers'), meta=sources.load_sessions(home, _only(only), folders=False),
                              route_limits=cfg.get('routes'))
    out = dict(label=d['label'], interactive_reserve=d['interactive_reserve'], routes=d['routes'],
               note='limit is "unknown" unless set in limits.json; account is not recorded, route = provider')
    return incomplete(out, sources.unreadable(home, _only(only)))


# Fixed priority, highest first: a rule that fires takes its slot, so a hand-off-level context (>= summary.SOON) is
# always first. Measured findings precede estimates; within a tier the order is by how directly the user can act.
# Evidence sizes are never compared with each other (they mix weighted units, tokens and re-read upper bounds).
PRIORITY = ('context', 'home_folder', 'idle_rebuilds', 'tool_reread', 'repeated_reads', 'large_results')


def context_rec(home, only=None, now=None):
    """The context recommendation, always computed from the live chat (its age moves with the clock), or None."""
    chat = (summary.context_chats(home, _only(only), now) or [None])[0]  # the chat the meter leads with
    if chat and chat['status'] in ATTENTION:  # an idle chat never drives it
        return dict(kind='context', title='Your main chat has a very large context' if chat['main'] else 'A chat has a very large context',
                    evidence={'context_tokens': chat['context_tokens'], 'cap': chat['cap'], 'pct': chat['pct'], 'status': chat['status'],
                              'profile': chat['profile']},
                    action='Write a handoff note and continue in a fresh session.', confidence='measured')


def with_context(out, home, only=None, now=None):
    """A (possibly cached) recommendations payload with a fresh context rec in front; `out` is not modified."""
    rest = [{k: v for k, v in r.items() if k != 'rank'} for r in out['recommendations'] if r['kind'] != 'context']
    c = context_rec(home, only, now)
    return dict(out, recommendations=[dict(rank=i, **r) for i, r in enumerate(([c] if c else []) + rest, 1)][:MAX_RECS])


def _ends(part):
    """The interval of a part of projects_report; an open end is UNBOUNDED."""
    lo, hi = part.get('weighted_bounds') or (part['weighted'],) * 2
    return lo, UNBOUNDED if hi is None else hi


def recommendations(home, only=None, days=7, now=None, context=True):
    now = now or time.time()
    only, since = _only(only), now - days * 86400
    every = sources.load_attempts(home, only, since)
    rows, failed, other = sources.split_answered(every)
    results, read = sources.load_outputs(home, only, since)
    cfg = sources.load_config(home)
    recs = {}

    def add(slot, kind, title, evidence, action, confidence):
        recs[slot] = dict(kind=kind, title=title, evidence=evidence, action=action, confidence=confidence)

    proj = attrib.projects_report(rows, sources.load_sessions(home, _only(only), rows=rows), top=None, multipliers=cfg.get('multipliers'))
    mine = next((p for p in proj['projects'] if p['project'] == attrib.NO_PROJECT), None)
    # "most" must hold for the least these chats used against the most every other call allows, those of no project included
    rest = [_ends(p) for p in (*proj['projects'], proj.get('unattributed')) if p and p is not mine]
    share = least_share(_ends(mine), (0, sum(hi for _, hi in rest))) if mine else 0
    if share > 0.5:
        add('home_folder', 'home_folder', 'Most usage comes from chats opened in the home folder',
            {'home_folder_share_pct': round(100 * share), 'weighted_units': _ends(mine)[0], 'label': LABEL,
             'unknown_usage_calls': proj['total']['unknown_usage_rows']},
            'Open chats inside the project folder so context and tools stay scoped to it.',
            'estimate' if proj['total']['unknown_usage_rows'] else 'measured')
    by_kind = {f['kind']: f for f in attrib.waste_report(rows, results)['findings']}
    f = by_kind.get('idle_gap_cache_rebuilds')
    if f:
        add('idle_rebuilds', f['kind'], 'Chats left idle had to rebuild their cache',
            {'rebuilds': f['count'], 'cache_write_tokens': f['tokens'], 'worst_gap': f['worst']},
            'Hand off or batch the work so a session is not left idle past the cache lifetime.', 'measured')
    f = by_kind.get('repeated_file_reads')
    if f:
        add('repeated_reads', f['kind'], 'The same files are read more than once in a session',
            {'files': f['count'], 'repeat_read_tokens': f['tokens'], 'worst': f['worst'], **_images(f)},
            'Re-use the earlier read or grep for the lines you need.', 'estimate')
    f = next((v for k, v in by_kind.items() if k.startswith('results_over_')), None)
    if f:
        add('large_results', f['kind'], 'Some tool results are very large',
            {'results': f['count'], 'result_tokens': f['tokens'], 'worst_tool': f['worst'], 'threshold': f['kind']},
            'Limit or paginate output (head, grep, offsets) before it enters context.', 'estimate')
    top = (attrib.tools_report(results, top=1)['tools'] or [None])[0]
    all_reread = sum(r['chars'] // 4 * r['later_calls'] for r in results)
    if top and all_reread and top['reread_tokens'] / all_reread > 0.4 and top['reread_tokens'] >= 100_000:
        add('tool_reread', 'tool_reread', 'One tool dominates re-read context',
            {'tool': top['tool'], 'reread_tokens': top['reread_tokens'],
             'share_pct': round(100 * top['reread_tokens'] / all_reread), 'upper_bound': top['upper_bound_calls'] > 0},
            'Ask this tool for narrower results, or move its output out of the chat.', 'estimate')
    ordered = [recs[k] for k in PRIORITY if k in recs]
    out = dict(days=days, label=LABEL, note='rule-based from measured data; no savings are promised',
               failed_calls_left_out=failed, other_attempts_left_out=other, tool_output=sources.output_coverage(every, read),
               recommendations=[dict(rank=i, **r) for i, r in enumerate(ordered[:MAX_RECS], 1)])
    lost = sources.unreadable(home, only)
    if lost:  # only named: an empty list must not read as good news
        out['unreadable_ledgers'] = lost
    return with_context(out, home, only, now) if context else out


ORDER_NOTE = ('Ordered by strength of evidence, then how directly you can act, then how many sessions are affected. '
              'The sizes measure different things and cannot be compared.')
# Plain-English headlines, by rule (or rule:association / rule:status). The engine's own title stays in `title`.
# {name} is what the finding is about, as its scope and `tokenscope optimise` name it.
PLAIN = {
    'R01': 'Output of {name} takes up a lot of context',
    'R02': 'The same file is read more than once in a session',
    'R03': 'Context is growing large in some chats',
    'R04:idle': 'Cache may be rebuilding after idle periods',
    'R04:context_rewrite': 'Cache may be rebuilding after the prompt shrank',
    'R04:unexplained': 'The cache is rebuilding without a clear trigger',
    'R05': '{name} carries most of the usage',
    'R05:half': '{name} carries about half of the usage',
    'R06': 'Delegated subagents use a large share',
    'R07': 'Some model calls keep failing',
    'R08': 'Some days or sessions look unusual',
    'R09': 'A usage budget is nearly used',
    'R10': 'Some groups use more per verified success',
    'R10:collect_evidence': 'Too few recorded outcomes to compare efficiency yet',
    'R12': 'A compression experiment met its target',
    'R13': 'Some calls mostly wait for the first output',
    'R14': 'The project {name} stands out from comparable ones',
    'R15': 'A repeated tool pattern could be simplified',
    'R16': 'Usage per verified success changed over time',
    'R16:collect_evidence': 'Too few verified outcomes to compare efficiency yet',
}
# What the observation sentence says the number is, by rule/association (else by impact metric).
OBSERVED = {
    'R04:idle': '{v} cache-write tokens followed idle gaps',
    'R04:context_rewrite': '{v} cache-write tokens followed a shorter prompt (possibly compaction or pruning)',
    'R04:unexplained': '{v} cache-write tokens were written with no idle gap, model switch or context change',
    'R13': 'In the largest affected group of comparable calls, the median wait before the first output was {v} s',
}
METRIC_WORDS = {
    'cache_write_tokens': '{v} cache-write tokens', 'weighted_units': '{v} weighted units',
    'estimated_context_exposure_tokens': '{v} tokens of tool output sent again as context', 'failed_calls': '{v} failed model calls',
    'mean_result_est_tokens': '{v} tokens per tool result on average', 'pct_of_configured_limit': '{v}% of a configured budget',
    'alerts': 'Days or sessions flagged: {v}', 'joined_tasks': '{v} recorded outcomes', 'joined_outcomes_in_comparable_strata': '{v} comparable recorded outcomes',
}
QUALIFIER = {'upper_bound': 'up to ', 'estimate': 'about ', 'simulated': 'a simulated '}
EVIDENCE = {'observed': 'Observed in your data', 'experimentally_verified': 'Verified by an experiment',
            'inferred': 'Inferred: the cause is not verified', 'simulated': 'Simulated, not measured',
            'insufficient_evidence': 'Not enough evidence yet'}


def _compact(v):
    if isinstance(v, float) and abs(v) < 1000:
        return f'{v:.2f}'.rstrip('0').rstrip('.')
    for at, suf in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if abs(v) >= at:
            x = v / at
            return f'{x:.0f}{suf}' if abs(x) >= 10 else f'{x:.1f}{suf}'
    return str(round(v))


def plain(f, days):
    """A finding as {headline, pattern, about, observation, size, evidence, measured}: short, no cause or savings claimed
    beyond the engine's evidence level. The observation restates the impact the engine measured (with its qualifier: 'up
    to', 'about') and the share of the window it is, so a small share is not read as important. `about` holds the names in
    the finding's scope (tool, model, project or ledger ids) and `size` its tokens or units (null for a count): a page
    groups and sorts by them. `pattern` is a headline that names one of them, with {name} in its place."""
    key = f"{f['rule']}:{f['scope'].get('association') or f['status']}"
    i = f['impact']
    if f['rule'] == 'R05' and i.get('share_of_window_weighted') is not None and i['share_of_window_weighted'] < 0.55:
        key = 'R05:half'
    kind = next((k for k in ('tool', 'model', 'project', 'profiles', 'models', 'routes') if f['scope'].get(k)), None)
    about = [f['scope'][kind]] if isinstance(f['scope'].get(kind), str) else list(f['scope'].get(kind) or [])
    head = (None if key == 'R10:collect_evidence' and i.get('value') is None else PLAIN.get(key) or PLAIN.get(f['rule'])) or f['title']
    pattern = head if '{name}' in head and about else None
    if '{name}' in head:
        head = head.replace('{name}', about[0]) if about else f['title']
    if i.get('value') is None:
        obs = None
    else:
        v = QUALIFIER.get(i['qualifier'], '') + _compact(i['value'])
        text = (OBSERVED.get(key) or OBSERVED.get(f['rule']) or METRIC_WORDS.get(i['metric'])
                or f"{i['metric'].replace('_', ' ')}: {{v}}").format(v=v)
        share = i.get('share_of_window_input', i.get('share_of_window_weighted'))
        of = 'input tokens' if 'share_of_window_input' in i else 'all weighted units'
        obs = (f'{text} in the last {days} day{"s" if days != 1 else ""}'
               + (f' ({max(0.1, round(100 * share, 1)) if share else 0:g}% of {of})' if share is not None else '') + '.')
    level = f['evidence_level']
    evidence = EVIDENCE.get(level, level.replace('_', ' '))
    # what was seen may be certain and its size still an estimate (tool output is characters / 4)
    sized = i.get('value') is None or i['qualifier'] == 'observed'
    if level == 'observed' and not sized:
        evidence = 'Seen in your data, its size is estimated'
    return dict(headline=head, pattern=pattern, about=about, observation=obs, size=i.get('value') if i['metric'].endswith(('_tokens', '_units')) else None, evidence=evidence,
                measured=sized and level in ('observed', 'experimentally_verified'))


def _names(all_):
    all_ = [*all_[:2], f'{len(all_) - 2} more'] if len(all_) > 3 else all_
    return ' and '.join(filter(None, (', '.join(all_[:-1]), all_[-1])))


def _headline(cards):
    """One headline for findings with the same advice, naming what each is about."""
    first, about = cards[0]['plain'], list(dict.fromkeys(c['plain']['about'][0] for c in cards if c['plain']['about']))
    return first['pattern'].replace('{name}', _names(about)) if len(about) > 1 and first['pattern'] else first['headline']


def _problem_note(g):
    """What the findings of a problem have to do with each other, for the reader; '' when there is one."""
    relations = {m['relation'] for m in g['members']}
    if not relations - {'independent'}:
        return 'The advice is the same for each. Do not add their sizes.' if relations else ''
    if 'independent' in relations:
        return 'These findings share sessions or ask for the same change, which does not show a shared cause. Their sizes can overlap, so do not add them.'
    cause = '' if 'confirmed_common_mechanism' in relations else ', which does not show a shared cause'
    return f'These findings share sessions{cause}. Their sizes overlap, so do not add them.'


def optimise(home, only=None, days=7, now=None):
    """The `tokenscope optimise` problems for the dashboard and MCP: see `problems_payload`."""
    from . import optimise as op
    # Shared outcome and experiment stores have no trusted profile ownership, even for a combined scope.
    doc = op.build(home, only, days, now, 'all', scope_sessions=True, include_shared_evidence=False)
    return problems_payload(doc, days)


def problems_payload(doc, days):
    """An `optimise` document as the pages show it: the engine's own problems, text and numbers, pre-formatted here so the
    page computes and groups nothing. Scope values are names (tool, profile, model), never paths or session ids.
    `problems` has every finding id of the problems shown; `findings` the details, in the same order."""
    from . import optimise as op
    c = doc['coverage']
    keep = lambda f, g: dict(  # noqa: E731
        problem=g['id'], relation=f['group_relation'], relation_text=op.relation_text(g, f['id']),
        priority=f['priority'], id=f['id'], rule=f['rule'], status=f['status'], evidence_level=f['evidence_level'],
        title=f['title'], scope=', '.join(f"{k} {', '.join(v) if isinstance(v, list) else v}" for k, v in f['scope'].items() if k != 'source'),
        impact=op._impact_line(f), action=f['recommendation']['action'], risk=(f['recommendation']['tradeoffs'] or [None])[0],
        verify=f['verification'].get('method', '').replace('_', ' '), limitations=f['limitations'][:2],
        overlaps_with=f['overlaps_with'], inspect=f['inspect'][0],
        # additive: a plain-English card (headline, observation, evidence wording) and the detail behind it
        plain=plain(f, days), reason=f['recommendation']['reason'], tradeoffs=f['recommendation']['tradeoffs'],
        cause=f['possible_cause'], alternatives=f['alternative_explanations'][:3])
    problems, findings = [], []
    for g, fs in op.top_problems(doc, MAX_RECS):
        cards = {f['id']: keep(f, g) for f in fs}
        problems.append(dict(priority=g['priority'], id=g['id'], title=g['title'], note=_problem_note(g),
                             findings=g['findings'], members=g['members'],
                             parts=[dict(a, headline=_headline([cards[i] for i in a['findings']])) for a in g['advice']]))
        findings += [cards[f['id']] for f in fs[:MAX_DETAILS]]
    return dict(days=days, label=LABEL, schema=doc['schema'], conclusion=doc['conclusion'], order=ORDER_NOTE,
                tool_output=c['tool_output'],
                coverage=dict(covered_days=c['covered_days'], requested_days=c['requested_days'],
                              retention_limited=c['retention_limited'], outcomes_joined=c['outcomes']['joined'], outcomes_read=False,
                              failed_calls_left_out=c['failed_calls_left_out'], not_judged=c['not_judged']),
                total=len(doc['findings']), total_problems=len(doc['groups']), problems=problems, findings=findings,
                note='impacts overlap and are not additive; nothing is changed automatically')


def data_trust(home, only=None, days=7, now=None):
    """Whether the figures of this scope and period can be trusted: the same check, over the same window, as a report's."""
    from . import health

    found = health.trust(home, _only(only), (now or time.time()) - days * 86400)
    return dict(days=days, data_trust=found, headline=health.headline(found),
                warn=found['state'] != 'no_known_gaps' and not health.short_only(found), todo=health.todo(found))


def data_health(home, only=None, days=7, now=None, shared=True):
    """Everything `tokenscope health` shows, as [(heading, lines)]. Slower than ``data_trust``, so pages fetch it apart.
    ``shared=False``: the Hermes tab, which may open the authorised profiles and nothing else."""
    from . import health

    return dict(days=days, sections=health.sections(health.view(home, _only(only), days=days, now=now, shared=shared)))


def composition(home, only=None, days=7, now=None):
    """What the largest prompt held and which parts were sent again, per source (docs/composition.md). Reads session files,
    so a page asks for it apart. Only the two parts the page draws leave here: names of tools and estimated sizes."""
    from . import composition as comp
    d = comp.build(*comp.load(home, _only(only), days, now=now), days=days)
    keep = ('source', 'profiles', 'sessions', 'components', 'unexplained', 'largest_request')
    return incomplete(dict(days=days, sources=[dict({k: s[k] for k in keep}, support=s['support']['components']) for s in d['sources']]),
                      sources.unreadable(home, _only(only)))
