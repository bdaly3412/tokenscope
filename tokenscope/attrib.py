"""Read-side attribution: tools, projects/delegation trees, waste, subscription windows. Estimates, not billing."""

from collections import defaultdict
from pathlib import Path

from .diagnose import DEFAULT_WEIGHTS, LABEL, _bucket
from .diagnose import weighted as _weighted
from .sources import sid8

TOOL_NOTE = ('result tokens = chars/4 (estimate); re-read = result tokens x later assistant turns in the '
             'session (upper bound: ignores compression)')
NO_PROJECT = 'no project (home folder)'


def tool_group(name):
    """mcp__server__tool -> 'mcp:server'; everything else keeps its tool name."""
    parts = name.split('__')
    return f'mcp:{parts[1]}' if name.startswith('mcp__') and len(parts) > 2 else name


def tools_report(results, top=10):
    agg = defaultdict(lambda: dict(calls=0, result_tokens=0, reread_tokens=0, max_result_tokens=0))
    for r in results:
        a, t = agg[tool_group(r['tool'])], r['chars'] // 4
        a['calls'] += 1
        a['result_tokens'] += t
        a['reread_tokens'] += t * r['later_calls']
        a['max_result_tokens'] = max(a['max_result_tokens'], t)
    ranked = sorted(agg.items(), key=lambda kv: -kv[1]['reread_tokens'])
    return {'note': TOOL_NOTE, 'tool_results': len(results), 'tools': [dict(tool=k, **v) for k, v in ranked[:top]]}


def _weighted_total(row, weights):
    return sum(_weighted(row, weights).values())


def project_key(meta, home_dir):
    if meta is None:
        return 'unmatched (session not in state.db)'
    if meta['root']:
        return Path(meta['root'].replace('\\', '/')).name or meta['root']
    cwd = (meta['cwd'] or '').replace('\\', '/').rstrip('/').lower()
    if not cwd or cwd == str(home_dir).replace('\\', '/').rstrip('/').lower():
        return NO_PROJECT
    return Path(cwd).name


def _root(sid, meta):
    seen = set()
    while sid not in seen and meta.get(sid) and meta[sid]['parent']:
        seen.add(sid)
        sid = meta[sid]['parent']
    return sid


def projects_report(rows, meta, weights=None, home_dir=None, top=8):
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    home_dir = home_dir or Path.home()
    per_session = defaultdict(lambda: [0, 0.0])
    for r in rows:
        if r['session_id']:
            s = per_session[r['session_id']]
            s[0] += (r['input_tokens'] or 0) + (r['output_tokens'] or 0)
            s[1] += _weighted_total(r, weights)
    proj, trees = defaultdict(lambda: dict(sessions=0, raw_tokens=0, weighted=0.0)), {}
    for sid, (raw, w) in per_session.items():
        p = proj[project_key(meta.get(sid), home_dir)]
        p['sessions'] += 1
        p['raw_tokens'] += raw
        p['weighted'] += w
        t = trees.setdefault(_root(sid, meta), dict(sessions=0, raw_tokens=0, weighted=0.0, children=0))
        t['sessions'] += 1
        t['raw_tokens'] += raw
        t['weighted'] += w
    for root, t in trees.items():
        t['children'] = t['sessions'] - (root in per_session)
    fmt = lambda d: {k: round(v) if isinstance(v, float) else v for k, v in d.items()}
    return {'label': LABEL,
            'projects': [dict(project=k, **fmt(v)) for k, v in sorted(proj.items(), key=lambda kv: -kv[1]['weighted'])[:top]],
            'delegation_trees': [dict(tree=sid8(k), **fmt(v)) for k, v in
                                 sorted(trees.items(), key=lambda kv: -kv[1]['weighted'])[:top] if v['sessions'] > 1]}


def waste_report(rows, results, threshold_tokens=20_000, rebuild_min=30_000):
    findings = []
    reads = defaultdict(list)
    for r in results:
        if r['tool'] == 'read_file' and r['path']:
            reads[(r['session'], r['path'])].append(r['chars'] // 4)
    rep = [(Path(p).name, len(v), sum(v[1:])) for (_, p), v in reads.items() if len(v) > 1]
    if rep:
        worst = max(rep, key=lambda x: x[2])
        findings.append(dict(kind='repeated_file_reads', count=len(rep), tokens=sum(x[2] for x in rep),
                             worst=f'{worst[0]} x{worst[1]}', fix='re-use earlier read / grep the needed lines instead of re-reading'))
    big = [r for r in results if r['chars'] // 4 > threshold_tokens]
    if big:
        by = defaultdict(int)
        for r in big:
            by[tool_group(r['tool'])] += r['chars'] // 4
        findings.append(dict(kind=f'results_over_{threshold_tokens // 1000}k_tokens', count=len(big),
                             tokens=sum(by.values()), worst=max(by, key=by.get),
                             fix='limit/paginate output (head, grep, offsets) before it enters context'))
    idle = defaultdict(lambda: [0, 0])
    sessions = defaultdict(list)
    for r in rows:
        if r['kind'] == 'main' and r['session_id']:
            sessions[r['session_id']].append(r)
    for calls in sessions.values():
        for a, b in zip(calls, calls[1:]):
            if (b['cache_write_tokens'] or 0) >= rebuild_min and a['ended_at'] and b['started_at']:
                gap = _bucket(b['started_at'] - a['ended_at'])
                if gap != '<=5min':
                    idle[gap][0] += 1
                    idle[gap][1] += b['cache_write_tokens']
    if idle:
        findings.append(dict(kind='idle_gap_cache_rebuilds', count=sum(v[0] for v in idle.values()),
                             tokens=sum(v[1] for v in idle.values()), worst=max(idle, key=lambda k: idle[k][1]),
                             fix='hand off / batch work so the session does not sit idle past the cache lifetime'))
    findings.sort(key=lambda f: -f['tokens'])
    return {'findings': findings,
            'not_detectable': 'large results never referenced again (needs content analysis; not attempted)'}


def windows_report(rows, now, limits=None, reserve=0.25, weights=None):
    """Weighted units in rolling 5h / 7d windows per route (ledger provider). Account is not recorded.
    limits: {'5h': units, 'week': units}; None => unknown (never guessed)."""
    weights, limits = {**DEFAULT_WEIGHTS, **(weights or {})}, limits or {}
    spans, out = {'5h': 5 * 3600, 'week': 7 * 86400}, {}
    for route in sorted({r['provider'] or 'unknown' for r in rows}):
        pts = [(r['started_at'], _weighted_total(r, weights)) for r in rows
               if (r['provider'] or 'unknown') == route and r['started_at']]
        entry = {}
        for name, span in spans.items():
            used = sum(w for t, w in pts if now - span < t <= now)
            peak, lo, cur = 0.0, 0, 0.0
            for hi, (t, w) in enumerate(pts):
                cur += w
                while pts[lo][0] <= t - span:
                    cur -= pts[lo][1]
                    lo += 1
                peak = max(peak, cur)
            lim = limits.get(name)
            entry[name] = dict(used=round(used), peak_in_data=round(peak),
                               limit=lim if lim else 'unknown',
                               pct_of_limit=round(100 * used / lim, 1) if lim else 'unknown',
                               background_budget_pct=round(100 * used / (lim * (1 - reserve)), 1) if lim else 'unknown')
        out[route] = entry
    return {'label': LABEL, 'interactive_reserve': reserve, 'routes': out}
