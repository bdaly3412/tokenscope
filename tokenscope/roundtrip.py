"""Round trips and cumulative exposure: what tool results cost after they return (docs/round-trips.md).

Two questions that result size alone cannot answer:

1. Which model calls ran straight after a tool result, and how much context did each one re-send? The join
   (result -> next main call of the same session) and that call's tokens are OBSERVED. That the tool *caused* the
   call is not claimed.
2. How much of the later prompts can tool results have filled? ESTIMATED as chars/4 per result, retained until a
   recorded compaction boundary, and never more than the input the provider reported for that call.

A run of single small results from one tool in back-to-back calls is a batching CANDIDATE. Whether one command
depended on the previous answer is not recorded, so its figure is a ceiling for the detected runs, not a saving, and it
does not bound batching in general (mixed-tool and two-step sequences are not detected). Reads metadata only.
"""

import bisect
import heapq
from collections import defaultdict

from . import attrib, diagnose, measure
from .measure import model_of, plural, separate_sessions

SMALL_RESULT = 500  # est. tokens: at or below this, the call that carries the result costs more than the result
MIN_RUN = 3         # back-to-back single-result steps before a run is a candidate
COLUMNS = ('session_id', 'kind', 'model', 'started_at', 'ended_at', 'input_tokens', 'output_tokens',
           'cached_input_tokens', 'cache_write_tokens')
LABEL = 'weighted proxy units, not money'
NOTE = ('follow-up calls and their tokens are observed; that a tool caused the call is not claimed. Exposure is '
        'estimated (chars/4) and capped at each call\'s reported input. Batching figures cover '
        'the detected runs only, as a ceiling on their re-sent prompt (the known part when cache use went unreported): polling, retries and steps that needed the '
        'previous answer cannot be told apart from independent ones')


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _split(c):
    """(read, write, fresh) tokens of a call's prompt; None when any part was not reported."""
    i, r, w = c['input_tokens'], c['cached_input_tokens'], c['cache_write_tokens']
    if not i or r is None or w is None:
        return None
    r = min(r, i)
    w = min(w, i - r)
    return r, w, i - r - w


def resent_units(prev, call, weights, mult=1.0):
    """Weighted units `call` spent re-sending the prompt `prev` already had. New content is left out, because a batched
    command would still bring it in once; cache writes are assigned to new content first. None when unknown."""
    parts = _split(call)
    if parts is None or not prev['input_tokens']:
        return None
    read, write, _ = parts
    prefix = min(prev['input_tokens'], call['input_tokens'])
    old_read = min(read, prefix)
    old_write = min(max(write - (call['input_tokens'] - prefix), 0), prefix - old_read)
    return (old_read * weights['cache_read'] + old_write * weights['cache_write']
            + (prefix - old_read - old_write) * weights['uncached']) * mult


def _sessions(rows):
    by = defaultdict(list)
    for r in rows:
        if r.get('kind') == 'main' and r.get('session_id') and _num(r.get('started_at')):
            by[r['session_id']].append(r)
    for calls in by.values():
        calls.sort(key=lambda r: r['started_at'])
    return by


def _steps(calls, results):
    """{index of the call that first carried them: [results]}, plus how many results no recorded call followed."""
    starts, steps, unjoined = [c['started_at'] for c in calls], defaultdict(list), 0
    for r in results:
        k = bisect.bisect_right(starts, r['ts']) if _num(r.get('ts')) else 0
        if 0 < k < len(calls):
            steps[k].append(r)
        else:
            unjoined += 1
    return steps, unjoined


def _runs(steps):
    """Runs of >= MIN_RUN consecutive calls, each carrying exactly one small result of the same tool. A user turn or a
    plain answer leaves a call without a result, so it ends a run by itself. Two results of identical size in a row look
    like polling or a repeat, which batching cannot help, so they end it too."""
    out, run, tool, last = [], [], None, None
    for k in sorted(steps):
        rs = steps[k]
        t = attrib.tool_group(rs[0]['tool']) if len(rs) == 1 and rs[0]['chars'] // 4 <= SMALL_RESULT else None
        if run and (t is None or t != tool or k != run[-1] + 1 or rs[0]['chars'] == last):
            if len(run) >= MIN_RUN:
                out.append((tool, run))
            run = []
        if t is not None:
            tool, last = t, rs[0]['chars']
            run.append(k)
    if len(run) >= MIN_RUN:
        out.append((tool, run))
    return out


def _expose(calls, steps, groups, totals):
    """Add each group's estimated exposure over one session. `live` holds retained tokens per group. When the retained
    estimate exceeds a call's reported input, something was removed (or chars/4 ran high): everything retained is scaled
    down to fit, for good, since dropped text does not come back by itself. A result's first call cannot have read it from
    cache: new results take the call's uncached part first, older ones share what is left."""
    live, scale, expiry, seq = defaultdict(float), 1.0, [], 0
    for k, c in enumerate(calls):
        while expiry and expiry[0][0] <= k:
            _, _, g, n, at = heapq.heappop(expiry)
            live[g] = max(live[g] - n * scale / at, 0.0)
        new = defaultdict(float)
        for r in steps.get(k, ()):
            g, n = attrib.tool_group(r['tool']), r['chars'] // 4
            live[g] += n
            new[g] += n
            if r.get('bounded'):
                seq += 1
                heapq.heappush(expiry, (k + max(r['later_calls'], 1), seq, g, n, scale))
        held = sum(live.values())
        if held <= 0:
            continue
        inp = c['input_tokens']
        if not inp:
            totals['calls_without_input'] += 1
            continue
        if held > inp:
            f = inp / held
            scale *= f
            for g in live:
                live[g] *= f
            for g in new:
                new[g] *= f
            totals['calls_capped'] += 1
        parts = _split(c)
        totals['input_tokens'] += inp
        if parts is not None:
            fresh_new = sum(new.values())
            uncached = parts[1] + parts[2]
            new_share = min(uncached / fresh_new, 1.0) if fresh_new else 0.0  # part of the new results that was not read from cache
            rest = inp - fresh_new
            old_share = min(max(uncached - fresh_new, 0.0) / rest, 1.0) if rest > 0 else 0.0
            write = parts[1] / uncached if uncached else 0.0
        for g, n in live.items():
            e = groups[g]
            e['exposure_tokens'] += n
            if parts is None:
                e['exposure_split_unknown'] += n
            else:
                out = new[g] * new_share + max(n - new[g], 0.0) * old_share
                e['exposure_cache_read'] += n - out
                e['exposure_cache_write'] += out * write
                e['exposure_fresh'] += out * (1 - write)


def _group():
    return dict(results=0, result_tokens=0, follow_up_calls=0.0, follow_up_input=0.0, follow_up_known=0.0,
                follow_up_result_tokens=0, exposure_tokens=0.0, exposure_cache_read=0.0, exposure_cache_write=0.0,
                exposure_fresh=0.0, exposure_split_unknown=0.0, runs=0, run_steps=0, avoidable_calls=0,
                resent_units=0.0, resent_unknown=0)


def _add_run(e, n, units):
    e['runs'] += 1
    e['run_steps'] += n
    e['avoidable_calls'] += n - 1
    for u in units:
        if u is None:
            e['resent_unknown'] += 1
        else:
            e['resent_units'] += u


def analyse(rows, results, weights=None, multipliers=None, top=20, meta=None):
    """The report dict. `rows` are successful ledger calls, `results` come from sources/claudecode.load_tool_results, `meta` from
    sources.load_sessions: the model of a call that names none."""
    weights = {**diagnose.DEFAULT_WEIGHTS, **(weights or {})}
    rows, results = separate_sessions(rows, results)
    sessions, by = _sessions(rows), defaultdict(list)
    for r in results:
        by[r['session']].append(r)
    groups, profiles = defaultdict(_group), {}
    totals = dict(input_tokens=0, calls_capped=0, calls_without_input=0)
    follow = results_joined = unjoined = no_session = covered = 0
    run_sessions, run_list = set(), []
    for sid, rs in by.items():
        for r in rs:
            e = groups[attrib.tool_group(r['tool'])]
            e['results'] += 1
            e['result_tokens'] += r['chars'] // 4
        if sid not in sessions:
            no_session += len(rs)
    for sid, calls in sessions.items():
        for c in calls:
            p = profiles.setdefault(c.get('profile') or 'unknown', dict(_group(), calls=0, units=0.0, units_unknown=0,
                                                                       least=0.0, most=0.0))
            p['calls'] += 1
            mult = diagnose._multiplier(model_of(c, meta), multipliers)
            lo, hi = measure.bounds(c, weights, mult)
            p['least'], p['most'] = p['least'] + lo, p['most'] + hi
            if diagnose.usage_known(c):
                p['units'] += sum(diagnose.weighted(c, weights, mult).values())
            else:
                p['units_unknown'] += 1
        if sid not in by:
            continue
        covered += len(calls)
        steps, lost = _steps(calls, by[sid])
        unjoined += lost
        follow += len(steps)
        for k, rs in steps.items():
            c = calls[k]
            results_joined += len(rs)
            profiles[c.get('profile') or 'unknown']['follow_up_calls'] += 1
            for r in rs:  # one call, shared equally by the results it carried: the parts add up to the calls
                e = groups[attrib.tool_group(r['tool'])]
                e['follow_up_calls'] += 1 / len(rs)
                if c['input_tokens']:
                    e['follow_up_input'] += c['input_tokens'] / len(rs)
                    e['follow_up_known'] += 1 / len(rs)
                    e['follow_up_result_tokens'] += r['chars'] // 4
        _expose(calls, steps, groups, totals)
        for tool, ks in _runs(steps):
            # the last call of a run acts on the final answer, so it stays; the ones before it only issued the next step
            units = [resent_units(calls[k - 1], calls[k], weights, diagnose._multiplier(model_of(calls[k], meta), multipliers))
                     for k in ks[:-1]]
            _add_run(groups[tool], len(ks), units)
            _add_run(profiles[calls[ks[0]].get('profile') or 'unknown'], len(ks), units)
            run_sessions.add(sid)
            run_list.append((tool, sid, len(ks)))
    window = sum(p['units'] for p in profiles.values())
    least, most = (sum(p[k] for p in profiles.values()) for k in ('least', 'most'))
    main_calls = sum(p['calls'] for p in profiles.values())
    unknown = sum(p['units_unknown'] for p in profiles.values())
    exposure = sum(e['exposure_tokens'] for e in groups.values())
    share = lambda a, b: round(a / b, 4) if b else None
    tools = []
    for g, e in groups.items():
        tools.append(dict(
            tool=g, results=e['results'], result_tokens=e['result_tokens'], follow_up_calls=round(e['follow_up_calls'], 1),
            mean_result_tokens=round(e['result_tokens'] / e['results']),
            mean_follow_up_input=round(e['follow_up_input'] / e['follow_up_known']) if e['follow_up_known'] else None,
            context_per_result_token=round(e['follow_up_input'] / e['follow_up_result_tokens'], 1) if e['follow_up_result_tokens'] else None,
            exposure=dict(tokens=round(e['exposure_tokens']), cache_read=round(e['exposure_cache_read']),
                          cache_write=round(e['exposure_cache_write']), fresh=round(e['exposure_fresh']),
                          split_unknown=round(e['exposure_split_unknown'])),
            batching=_batching(e, least, most)))
    tools.sort(key=lambda t: (-(t['batching']['known_units'] or 0), -t['follow_up_calls'], t['tool']))
    total = _group()
    for e in groups.values():
        for k in ('runs', 'run_steps', 'avoidable_calls', 'resent_units', 'resent_unknown'):
            total[k] += e[k]
    return dict(
        label=LABEL, note=NOTE, main_calls=main_calls, calls_in_sessions_with_results=covered, follow_up_calls=follow, follow_up_share=share(follow, covered),
        results=len(results), results_joined=results_joined, results_without_later_call=unjoined, results_without_session=no_session,
        join_coverage=share(results_joined, len(results)), results_per_step=round(results_joined / follow, 2) if follow else None,
        window_units=round(window), calls_unknown_usage=unknown,
        exposure=dict(tokens=round(exposure), input_tokens=totals['input_tokens'], share_of_input=share(exposure, totals['input_tokens']),
                      calls_capped=totals['calls_capped'], calls_without_input=totals['calls_without_input']),
        batching=dict(_batching(total, least, most), sessions=len(run_sessions), small_result_tokens=SMALL_RESULT, min_run=MIN_RUN),
        tools=tools[:top], tools_not_listed=max(len(tools) - top, 0),
        profiles=[dict(profile=n, main_calls=p['calls'], follow_up_calls=round(p['follow_up_calls']), units=round(p['units']),
                       calls_unknown_usage=p['units_unknown'], batching=_batching(p, p['least'], p['most']))
                  for n, p in sorted(profiles.items(), key=lambda kv: (-kv[1]['resent_units'], kv[0]))],
        _runs=run_list)


def _batching(e, least, most):
    """Candidate runs. `known_units` sums the calls that reported cache fields; `ceiling_units` is the same figure only
    when every one did, because a sum with parts missing is not an upper bound. The window used between `least` and
    `most` (measure.bounds): `known_share` is of the most, so unreported usage cannot raise it, and None when the most has no
    end; `ceiling_share` is of the least."""
    known = e['avoidable_calls'] - e['resent_unknown']
    units = e['resent_units'] if known or not e['avoidable_calls'] else None
    of = lambda total: round(units / total, 4) if units is not None and total else None
    return dict(runs=e['runs'], steps=e['run_steps'], avoidable_calls=e['avoidable_calls'], calls_unknown=e['resent_unknown'],
                known_units=None if units is None else round(units), known_share=None if most == measure.UNBOUNDED else of(most),
                ceiling_units=None if units is None or e['resent_unknown'] else round(units),
                ceiling_share=None if e['resent_unknown'] else of(least))


def public(report):
    return {k: v for k, v in report.items() if not k.startswith('_')}


def _ceiling(b):
    if b['known_units'] is None:
        return 'an unknown amount re-sent in those runs'
    s = f"{b['known_units']:,} units re-sent in those runs, {'an unknown share' if b['known_share'] is None else format(100 * b['known_share'], '.1f') + '%'} of the window"
    return s + (f" (not counting {plural(b['calls_unknown'], 'call')} with unreported cache fields)" if b['calls_unknown'] else '')


def render(d, top=12):
    n = lambda v: 'unknown' if v is None else f'{v:,}'
    pct = lambda v: 'unknown' if v is None else f'{100 * v:.1f}%'
    b, x = d['batching'], d['exposure']
    if not d['results']:
        return 'round trips: no tool results recorded in this window'
    lines = [f"round trips ({d['label']})",
             f"  {d['follow_up_calls']:,} of {d['calls_in_sessions_with_results']:,} main calls ({pct(d['follow_up_share'])}) were the next call after a tool result "
             f"[observed, sessions with recorded results; {d['main_calls']:,} main calls in all]",
             f"  {n(d['results_per_step'])} results per such call; {pct(d['join_coverage'])} of {d['results']:,} results matched to a call",
             f"  tool results filled about {pct(x['share_of_input'])} of the input of every call sent while one was retained [estimated, capped at "
             f"reported input on {x['calls_capped']:,} calls"
             + (f"; {x['calls_without_input']:,} calls that reported no input are left out" if x['calls_without_input'] else '') + ']',
             f"  batching candidates: {b['runs']:,} runs of {b['min_run']}+ small single results; at most {b['avoidable_calls']:,} calls and "
             f"{_ceiling(b)} [inferred, not a saving]",
             '', f"  {'tool':<28} {'follow-ups':>10} {'mean result':>11} {'mean input':>10} {'exposure~':>13} {'runs':>5} {'ceiling':>10}"]
    for t in d['tools'][:top]:
        lines.append(f"  {t['tool'][:28]:<28} {t['follow_up_calls']:>10,.0f} {t['mean_result_tokens']:>11,} {n(t['mean_follow_up_input']):>10} "
                     f"{t['exposure']['tokens']:>13,} {t['batching']['runs']:>5,} {n(t['batching']['ceiling_units']):>10}")
    lines += ['', f"  {'profile':<28} {'main calls':>10} {'follow-ups':>10} {'runs':>5} {'ceiling share of own units':>27}"]
    for p in d['profiles'][:top]:
        lines.append(f"  {p['profile'][:28]:<28} {p['main_calls']:>10,} {p['follow_up_calls']:>10,} {p['batching']['runs']:>5,} "
                     f"{pct(p['batching']['ceiling_share']):>27}")
    return '\n'.join(lines + ['', '  ' + d['note']])
