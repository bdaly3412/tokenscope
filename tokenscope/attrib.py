"""Read-side attribution: tools, projects/delegation trees, waste, subscription windows. Estimates, not billing."""

import math
from collections import defaultdict
from pathlib import Path

from . import projects
from .diagnose import DEFAULT_WEIGHTS, LABEL, _bucket, _multiplier, usage_known
from .diagnose import weighted as _weighted
from .measure import (add, bounds, cache_write, claim_bounds, model_of, public, session_key, session_meta, shared_ids,
                      silent_writers, tally, weighted_text)
from .sources import READ_TOOLS, sid8, split_answered

TOOL_NOTE = ('result tokens = chars/4 (estimate); re-read = result tokens x later assistant turns, counted only up to '
             'a detected compression summary; where none is detectable it is an upper bound')
NO_PROJECT = projects.NO_PROJECT
# Hermes, Claude Code, Codex and OpenCode shell tools: report command families
SHELL_TOOLS = frozenset({'terminal', 'Bash', 'PowerShell', 'bash', 'shell', 'exec_command', 'shell_command', 'local_shell'})
# READ_TOOLS (whole-file reads: repeated reads of one path are waste) lives in sources; re-exported here.


def tool_group(name):
    """mcp__server__tool -> 'mcp:server'; everything else keeps its tool name."""
    parts = name.split('__')
    return f'mcp:{parts[1]}' if name.startswith('mcp__') and len(parts) > 2 else name


def least(row, key):
    """The tokens under `key` as text: the least they can be when some of the row's results held an image."""
    n = row.get('image_results')
    return f'{row[key]:,}' if not n else 'unknown' if not row[key] else f'at least {row[key]:,}'


def tool_sizes(t):
    """{field: text} of a `tools_report` row. An image has no recorded size, so with one the figures are the least it can be."""
    keys = ('result_tokens', 'reread_tokens', 'max_result_tokens')
    return {k: 'unknown' if t.get('image_results') and not t[k] else f'{t[k]:,}' for k in keys if k in t}


def images_text(t):
    n = t.get('image_results')
    return f"  (at least: {n:,} held images, size not recorded)" if n else ''


def waste_size(f):
    """The tokens of a `waste_report` finding as text: the least it can be when some of its results held an image."""
    n = f.get('image_results')
    return f"{least(f, 'tokens')} tokens" + (f' ({n:,} held images, size not recorded)' if n else '')


def tools_report(results, top=10):
    agg = defaultdict(lambda: dict(calls=0, result_tokens=0, reread_tokens=0, max_result_tokens=0, upper_bound_calls=0, image_results=0))
    for r in results:
        a, t = agg[tool_group(r['tool'])], r['chars'] // 4
        a['calls'] += 1
        a['result_tokens'] += t
        a['reread_tokens'] += t * r['later_calls']
        a['upper_bound_calls'] += not r.get('bounded')
        a['max_result_tokens'] = max(a['max_result_tokens'], t)
        a['image_results'] += bool(r.get('images'))
    fam = defaultdict(lambda: dict(calls=0, result_tokens=0, reread_tokens=0, upper_bound_calls=0))
    for r in results:
        if r['tool'] in SHELL_TOOLS:
            f, t = fam[r.get('family') or 'other'], r['chars'] // 4
            f['calls'] += 1
            f['result_tokens'] += t
            f['reread_tokens'] += t * r['later_calls']
            f['upper_bound_calls'] += not r.get('bounded')
    ranked = sorted(agg.items(), key=lambda kv: -kv[1]['reread_tokens'])
    cce_terminal, cce_mcp = fam['cce']['calls'] if 'cce' in fam else 0, agg['mcp:cce']['calls'] if 'mcp:cce' in agg else 0
    return {'cce_calls': cce_terminal + cce_mcp, 'cce_calls_terminal': cce_terminal, 'cce_calls_mcp': cce_mcp,
            'terminal_families': [dict(family=k, **v) for k, v in sorted(fam.items(), key=lambda kv: -kv[1]['reread_tokens'])[:15]],
            'terminal_note': 'family = command word from a fixed allow-list, else other (after cd, VAR=, wrapper commands such as env, bash -c); arguments are never stored',
            'note': TOOL_NOTE, 'tool_results': len(results), 'bounded_results': sum(bool(r.get('bounded')) for r in results), 'tools': [dict(tool=k, **v) for k, v in ranked[:top]]}


def _weighted_total(row, weights, multipliers=None, meta=None):
    """Weighted units of one ledger row; model (ledger, else state.db session) picks the multiplier."""
    return sum(_weighted(row, weights, _multiplier(model_of(row, meta), multipliers)).values())


def weighted_or_none(row, weights, multipliers=None, meta=None):
    """The row's weighted units, or None when measure.usage_known says its usage is unknown. A known row's interval is one
    point, so either end is the figure."""
    return weighted_bounds(row, weights, multipliers, meta)[0] if usage_known(row) else None


def weighted_bounds(row, weights, multipliers=None, meta=None):
    """(lo, hi) weighted units the row's counters allow (measure.bounds) with the row's model multiplier."""
    return bounds(row, weights, _multiplier(model_of(row, meta), multipliers))


def task_bounds(row, weights, multipliers=None, meta=None):
    """(lo, hi, hi in a claim) of the row: measure.bounds, plus the upper end measure.claim_bounds assumes for a failed call."""
    mult = _multiplier(model_of(row, meta), multipliers)
    lo, hi = bounds(row, weights, mult)
    return lo, hi, claim_bounds(row, weights, mult)[1]


def tree_ids(keys, meta):
    """{session key: delegation-tree id} for (profile, session id) keys. The id of a tree is the bare id of its first session, or
    (profile, id) where several profiles have a session of that id. Then a parent is the one in the state.db that names it, and
    a session whose own state.db says nothing of it stays a tree of its own: work of two profiles is never put together by an id."""
    shared = shared_ids(keys)
    several = shared | shared_ids(k for k in meta if isinstance(k, tuple))
    name = lambda key: key if key[1] in several else key[1]  # noqa: E731
    out = {}
    for start in keys:
        key, m, seen = start, session_meta(meta, start, shared), set()
        while m and m.get('parent') and name(key) not in seen:
            seen.add(name(key))
            up = m.get('profile'), m['parent']
            if up[0] is None and up[1] in several:  # the entry was merged from two profiles: whose parent it is, is not known
                break
            key, m = up, session_meta(meta, up, several)
        out[start] = name(key)
    return out


def projects_report(rows, meta, weights=None, home_dir=None, top=8, multipliers=None):
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    home_dir = home_dir or Path.home()
    # unknown is not zero: only rows with known usage are summed; the others are counted and reported, and a project
    # or tree with no known row has weighted/raw_tokens None
    # Conservation: every row lands in exactly one session, or in `loose` (no session id), which is reported, not dropped.
    new_sum = lambda: [0, 0.0, 0, 0, (0.0, 0.0)]  # raw, weighted, known rows, unknown rows, weighted interval
    per_session, loose, everything = defaultdict(new_sum), new_sum(), new_sum()
    for r in rows:
        span, known = weighted_bounds(r, weights, multipliers, meta), usage_known(r)
        for s in (per_session[session_key(r)] if r['session_id'] else loose, everything):
            s[4] = s[4][0] + span[0], s[4][1] + span[1]
            if known:
                s[0] += r['input_tokens'] + r['output_tokens']
                s[1] += span[0]  # a known row's interval is one point
                s[2] += 1
            else:
                s[3] += 1
    folders = projects.of(meta)
    new = lambda **kw: dict(sessions=0, raw_tokens=0, weighted=0.0, known_rows=0, unknown_usage_rows=0,
                            weighted_bounds=(0.0, 0.0), **kw)
    proj, trees = defaultdict(lambda: new(path_only_sessions=0)), {}
    tree_of, shared = tree_ids(per_session, meta), shared_ids(per_session)
    for key, (raw, w, known, unknown, span) in per_session.items():
        p = folders.project(session_meta(meta, key, shared), home_dir)
        mine = proj[p.id or p.name]
        mine['project'] = min(p, mine.get('project') or p, key=lambda x: x.sort)  # one folder can be recorded in two spellings
        mine['path_only_sessions'] += not p.found
        for d in (mine, trees.setdefault(tree_of[key], new(children=0))):
            d['sessions'] += 1
            d['raw_tokens'] += raw
            d['weighted'] += w
            d['known_rows'] += known
            d['unknown_usage_rows'] += unknown
            d['weighted_bounds'] = add((d['weighted_bounds'], span))
    with_rows = {k[1] for k in per_session} | set(per_session)
    for root, t in trees.items():
        t['children'] = t['sessions'] - (root in with_rows)

    def fmt(d):
        out = {k: round(v) if isinstance(v, float) else v for k, v in d.items() if k not in ('known_rows', 'project')}
        if not d['known_rows']:
            out['raw_tokens'] = out['weighted'] = None
        out['weighted_bounds'] = public(d['weighted_bounds'])
        if d.get('project') == projects.MISSING:
            out['path_only_sessions'] = None  # nothing is known of their folders
        return out

    def part(s):
        return dict(calls=s[2] + s[3], unknown_usage_rows=s[3], weighted=round(s[1]) if s[2] or not s[3] else None,
                    weighted_bounds=public(s[4]))

    # by the least it can have used: a sum of known usage would put a project whose cache split went unreported last
    key = lambda kv: (-kv[1]['weighted_bounds'][0], -kv[1]['weighted'])
    unmatched = proj.get(projects.UNMATCHED, {}).get('sessions', 0)
    shown = projects.labels(v['project'] for v in proj.values())
    return {'label': LABEL, 'unmatched_sessions': unmatched,
            'unknown_usage_rows': everything[3],
            # total = all projects (also those below `top`) + unattributed
            'total': part(everything), 'unattributed': part(loose),
            'total_projects': len(proj),  # `projects` lists the `top` largest
            'path_only_sessions': sum(v['path_only_sessions'] for v in proj.values()),
            'projects': [dict(project=shown.get(k, k), project_id=folders.public(v['project']), **fmt(v))
                         for k, v in sorted(proj.items(), key=key)[:top]],
            'delegation_trees': [dict(tree=sid8(k if isinstance(k, str) else k[1]), **fmt(v)) for k, v in
                                 sorted(trees.items(), key=key)[:top] if v['sessions'] > 1]}


HEURISTIC_NOTE = ('unreferenced large results are a heuristic: no later assistant text or tool arguments in the session '
                  'shared a file name or id-like token with the result; results without such tokens are not judged')


# the only ledger columns waste_report reads: callers can load just these (sources.load_attempts(columns=...))
WASTE_COLUMNS = ('kind', 'outcome', 'session_id', 'provider', 'model', 'cached_input_tokens', 'cache_write_tokens', 'started_at',
                 'ended_at')


def after_idle(rows, silent):
    """(gap bucket, cache write) of each main call that may have come more than 5 minutes after the one before it in its session.
    Calls after a short gap are left out: they are no idle rebuild whatever they wrote, and no evidence about the others."""
    sessions = defaultdict(list)
    for r in rows:
        if r['kind'] == 'main' and r['session_id']:
            sessions[session_key(r)].append(r)
    for calls in sessions.values():
        for a, b in zip(calls, calls[1:]):
            gap = _bucket(b['started_at'] - a['ended_at']) if a['ended_at'] and b['started_at'] else 'unknown'
            if gap == 'unknown' and a['started_at'] and b['started_at'] and 0 <= b['started_at'] - a['started_at'] <= 300:
                gap = '<=5min'  # Codex records no end: the gap is no longer than from one start to the next
            if gap != '<=5min':
                yield gap, cache_write(b, silent)


def repeated_reads(results):
    """[(file name, reads, tokens of the reads after the first, how many of those held an image)] of each file that was read more
    than once in one session."""
    reads = defaultdict(list)
    for r in results:
        if r['tool'] in READ_TOOLS and r['path']:
            reads[(r.get('profile'), r['session'], r['path'])].append((r['chars'] // 4, bool(r.get('images'))))
    return [(Path(p).name, len(v), sum(t for t, _ in v[1:]), sum(i for _, i in v[1:])) for (*_, p), v in reads.items() if len(v) > 1]


def waste_report(rows, results, threshold_tokens=20_000, rebuild_min=30_000, silent=None):
    """A report about answered calls: pass every attempt and the others are counted as left out. `silent`: measure.silent_writers
    of a longer record, if the caller has one."""
    rows, failed, other = split_answered(rows)
    silent = silent_writers(rows) if silent is None else silent
    findings = []
    rep = repeated_reads(results)
    if rep:
        worst = max(rep, key=lambda x: x[2])
        findings.append(dict(kind='repeated_file_reads', count=len(rep), tokens=sum(x[2] for x in rep),
                             worst=f'{worst[0]} x{worst[1]}', **({'image_results': n} if (n := sum(x[3] for x in rep)) else {}), fix='re-use earlier read / grep the needed lines instead of re-reading'))
    big = [r for r in results if r['chars'] // 4 >= threshold_tokens]  # same >= as the unreferenced heuristic
    if big:
        by = defaultdict(int)
        for r in big:
            by[tool_group(r['tool'])] += r['chars'] // 4
        findings.append(dict(kind=f'results_over_{threshold_tokens // 1000}k_tokens', count=len(big),
                             tokens=sum(by.values()), worst=max(by, key=by.get),
                             fix='limit/paginate output (head, grep, offsets) before it enters context'))
    unref = [r for r in big if r.get('unreferenced')]
    if unref:
        by = defaultdict(int)
        for r in unref:
            by[tool_group(r['tool'])] += r['chars'] // 4
        findings.append(dict(kind='unreferenced_large_results_heuristic', count=len(unref), tokens=sum(by.values()),
                             worst=max(by, key=by.get), heuristic=True,
                             fix='do not fetch whole large outputs speculatively; narrow the query first'))
    idle = defaultdict(lambda: [0, 0])
    rebuilt = []  # per call that may have come after an idle gap: a rebuild, not one, or None = it does not say
    sessions = defaultdict(list)
    for r in rows:
        if r['kind'] == 'main' and r['session_id']:
            sessions[session_key(r)].append(r)
    unknown_writes = 0  # a missing cache-write count could be a rebuild: counted, never read as "no rebuild"
    for calls in sessions.values():
        for b in calls[1:]:
            unknown_writes += cache_write(b, silent) is None
    for gap, write in after_idle(rows, silent):
        flag = None if write is None else False if write < rebuild_min else None if gap == 'unknown' else True
        rebuilt.append(flag)
        if flag:
            idle[gap][0] += 1
            idle[gap][1] += write
    if idle:
        findings.append(dict(kind='idle_gap_cache_rebuilds', count=sum(v[0] for v in idle.values()),
                             tokens=sum(v[1] for v in idle.values()), worst=max(idle, key=lambda k: idle[k][1]),
                             fix='hand off / batch work so the session does not sit idle past the cache lifetime'))
    findings.sort(key=lambda f: -f['tokens'])
    idle_rebuilds, idle_unknown = tally(rebuilt)
    return {'findings': findings, 'unknown_cache_write_calls': unknown_writes,
            'idle_gap_rebuilds': idle_rebuilds, 'idle_gap_rebuilds_unknown': idle_unknown,
            'failed_calls_left_out': failed, 'other_attempts_left_out': other,
            'heuristic_note': HEURISTIC_NOTE}


def period_text(n, missing, pair):
    """The use of a period or window: weighted_text, but 'unknown' when no call can be weighed and nothing limits them. The
    little that such calls did report says next to nothing about a whole period."""
    return 'unknown' if n is None and pair[1] is None else weighted_text(n, missing, pair)


def used_text(w):
    """A window's `used` for text output: 'N', or what the calls that did not report everything leave possible."""
    return period_text(w['used'], w['unknown_usage_calls'], w['used_bounds'])


def pct_text(w, key, reserve=0.25):
    """A percentage of a window: 'unknown' as is, 'at least N%', rounded down, when some calls did not report everything.
    `reserve` is the report's `interactive_reserve`, for the background budget."""
    if not (w['unknown_usage_calls'] or w.get('lower_bound')) or w['limit'] == 'unknown' or key == 'pct_of_peak':
        return 'unknown' if w[key] == 'unknown' or w[key] is None else f'{w[key]}%'
    if w['used'] is None and w['used_bounds'][1] is None:  # as period_text
        return 'unknown'
    least = math.floor(1000 * w['used_bounds'][0] / (w['limit'] * (1 - reserve if key == 'background_budget_pct' else 1))) / 10
    return f'at least {least}%' if least else 'unknown'


def windows_report(rows, now, limits=None, reserve=0.25, weights=None, multipliers=None, meta=None, route_limits=None):
    """Weighted units in rolling 5h / 7d windows per route (ledger provider). Account is not recorded.
    limits: {'5h': units, 'week': units} for every route (CLI); route_limits: {route: {...}} (config file) is the
    fallback; absent => unknown (never guessed)."""
    weights, limits, route_limits = {**DEFAULT_WEIGHTS, **(weights or {})}, limits or {}, route_limits or {}
    spans, out = {'5h': 5 * 3600, 'week': 7 * 86400}, {}
    for route in sorted({r['provider'] or 'unknown' for r in rows}):
        mine = [r for r in rows if (r['provider'] or 'unknown') == route and r['started_at']]
        # unknown is not zero: rows with unknown usage are left out of every sum and counted per window
        pts, unknown_ts, spans_known = [], [], []
        for r in mine:
            t, mult = r['started_at'], _multiplier(model_of(r, meta), multipliers)
            spans_known.append((t, bounds(r, weights, mult)))
            if usage_known(r):
                pts.append((t, sum(_weighted(r, weights, mult).values())))
            else:
                unknown_ts.append(t)
        # the peak: with calls that did not report all they used, each counts what it did report, as in `used_bounds`
        sizes = [(t, b[0]) for t, b in spans_known] if unknown_ts else pts
        blank = bool(unknown_ts) and not pts and public(add(b for _, b in spans_known))[1] is None  # as period_text: unknown, not 0
        entry = {}
        for name, span in spans.items():
            known = [w for t, w in pts if now - span < t <= now]
            left_out = sum(now - span < t <= now for t in unknown_ts)
            used = None if left_out and not known else sum(known)  # only unknown calls: unknown, never 0
            span_sum = add(b for t, b in spans_known if now - span < t <= now)
            peak, lo, cur = 0.0, 0, 0.0
            for t, w in sizes:
                cur += w
                while sizes[lo][0] <= t - span:
                    cur -= sizes[lo][1]
                    lo += 1
                peak = max(peak, cur)
            lim = limits.get(name) or (route_limits.get(route) or {}).get(name)
            ok = used is not None
            entry[name] = dict(used=round(used) if ok else None, unknown_usage_calls=left_out, lower_bound=bool(known and left_out),
                               used_bounds=public(span_sum),
                               peak_in_data=None if blank else math.floor(peak) if unknown_ts else round(peak), peak_lower_bound=bool(unknown_ts) and not blank, limit=lim if lim else 'unknown',
                               # with calls of unknown size in the data, used and peak are both lower bounds: no ratio
                               pct_of_peak=round(100 * used / peak, 1) if ok and peak and not unknown_ts else 'unknown',
                               pct_of_limit=round(100 * used / lim, 1) if ok and lim else 'unknown',
                               background_budget_pct=round(100 * used / (lim * (1 - reserve)), 1) if ok and lim else 'unknown')
        out[route] = entry
    return {'label': LABEL, 'interactive_reserve': reserve, 'routes': out}
