"""Offline counterfactual simulator over real ledgers + state.db. SIMULATION, proxy not billing; no model calls.

Per session, the ledger's per-call prompt sizes are replayed with one policy applied. Each simulated call keeps the
real uncached part, real output and (at most) the real cache write; what the policy removes comes out of the cache
read, except at the call where a removed result first appeared (it comes out of that call's cache write).
Assumptions favour savings (upper bound): no cache-prefix invalidation, no quality loss, no re-summarising cost.
"""

from collections import defaultdict

from .attrib import _weighted_total
from .diagnose import DEFAULT_WEIGHTS, _multiplier

CAPS, CLIPS, MASKS = (60_000, 80_000, 100_000, 120_000), (2_000, 5_000, 10_000, 20_000), (5, 10, 20)
IDLE_GAP, REBUILD_MIN, STUB, ONE_M_CAP = 3600, 30_000, 50, 160_000
LABEL = 'SIMULATION, upper bound, proxy not billing'


def _n(r, k):
    return r.get(k) or 0


def _session(calls, events, cap=None, idle=False, summary=4000, rewrite_base=False):
    """calls: one session's main calls by time. events: [(call index, tokens removed, fresh)] (fresh = the result's
    first call, so it comes out of that call's cache write). Returns [(sim call row, extra output tokens)]."""
    base = min(_n(c, 'input_tokens') for c in calls)
    cum, fresh = defaultdict(int), defaultdict(int)
    for i, tok, f in events:
        cum[i] += tok
        fresh[i] += tok if f else 0
    out, offset, run = [], 0, 0
    for k, c in enumerate(calls):
        P, R, W = _n(c, 'input_tokens'), _n(c, 'cached_input_tokens'), _n(c, 'cache_write_tokens')
        U, run = max(P - R - W, 0), run + cum[k]
        pn = max(P - run - offset, 0)
        gap = k and (c['started_at'] - (calls[k - 1]['ended_at'] or calls[k - 1]['started_at']))
        rebuilt = idle and gap > IDLE_GAP and W >= REBUILD_MIN
        reset = base + summary < pn and ((cap and pn > cap) or rebuilt)
        if reset:
            offset, pn = P - run - (base + summary), base + summary
            u = min(U, pn)
            r = 0 if rebuilt or rewrite_base else min(base, pn - u)  # compression keeps the system-prompt prefix cached; idle expired it
            out.append((dict(c, input_tokens=pn, cached_input_tokens=r, cache_write_tokens=pn - u - r), summary))
        else:
            u = min(U, pn)
            w = min(max(W - fresh[k], 0), pn - u)
            out.append((dict(c, input_tokens=pn, cached_input_tokens=pn - u - w, cache_write_tokens=w), 0))
    return out


def _delta(sessions, results, weights, mult, meta, refetch, summary, **policy):
    """{profile: weighted-unit change vs actual} (negative = saving), refetch penalty included."""
    clip, mask, only = policy.pop('clip', None), policy.pop('mask', None), policy.pop('only', None)
    by = defaultdict(float)
    for sid, calls in sessions.items():
        starts = [c['started_at'] for c in calls]
        events, pen = [], []
        for r in results.get(sid, ()):
            t = r['chars'] // 4
            j = next((i for i, s in enumerate(starts) if s > (r['ts'] or 0)), None)
            if j is None or (only and r['tool'] != only):
                continue
            if clip and t > clip:
                events.append((j, t - clip, True)), pen.append((j, t - clip))
            elif mask and t > STUB and j + mask < len(calls):
                events.append((j + mask, t - STUB, False)), pen.append((j + mask, t - STUB))
        sim = _session(calls, events, summary=summary, **policy)
        for c, (s, extra) in zip(calls, sim):
            by[c['profile']] += (_weighted_total(dict(s, output_tokens=_n(s, 'output_tokens') + extra), weights, mult, meta)
                                 - _weighted_total(c, weights, mult, meta))
        for j, x in pen:  # a share of clipped results is fetched again: one cache write + one later read
            m = calls[j]['model'] or (meta.get(sid) or {}).get('model')
            by[calls[j]['profile']] += x * refetch * (weights['cache_write'] + weights['cache_read']) * _multiplier(m, mult)
    return by


def whatif(rows, results, meta, days, weights=None, multipliers=None, summary=4000, refetch=0.10, rewrite_base=False):
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    mains = defaultdict(list)
    for r in rows:
        if r['kind'] == 'main' and r['session_id']:
            mains[r['session_id']].append(r)
    res = defaultdict(list)
    for r in results:
        res[r['session']].append(r)
    base = defaultdict(float)
    for r in rows:
        base[r['profile']] += _weighted_total(r, weights, multipliers, meta)
    pol = [(f'compress at {c // 1000}K', dict(cap=c)) for c in CAPS]
    pol += [(f'clip results to {k // 1000}K', dict(clip=k)) for k in CLIPS]
    pol += [(f'mask results older than {m} turns', dict(mask=m)) for m in MASKS]
    pol += [('hand off after >1h idle rebuild', dict(idle=True))]
    pol += [(f'clip terminal only to {k // 1000}K', dict(clip=k, only='terminal')) for k in CLIPS]
    out = []
    for name, kw in pol:
        d = _delta(mains, res, weights, multipliers, meta, refetch, summary, rewrite_base=rewrite_base, **kw)
        out.append(dict(policy=name, by_profile={p: round(d.get(p, 0)) for p in sorted(base)}, total=round(sum(d.values()))))
    one_m = defaultdict(float)
    for sid, calls in mains.items():
        model = (meta.get(sid) or {}).get('model') or calls[0]['model'] or ''
        if '[1m]' in model.lower() and max(_n(c, 'input_tokens') for c in calls) < ONE_M_CAP:
            for c in calls:
                one_m[c['profile']] += _weighted_total(c, weights, multipliers, meta)
    return dict(label=LABEL, days=days, summary_tokens=summary, refetch_share=refetch,
                assumptions=(f'compress/idle reset context to session base + {summary:,}-token summary (summary written once; base '
                             f'{"rewritten too" if rewrite_base else "stays cached for compress, rewritten after idle"}; summary output charged); '
                             f'clip/mask refetch penalty = {refetch:.0%} of removed tokens written + read once; no cache-prefix '
                             'invalidation or quality effect modelled (favours savings); only main calls change'),
                baseline=dict(by_profile={p: round(v) for p, v in sorted(base.items())}, total=round(sum(base.values()))),
                policies=out,
                one_m_below_160k=dict(by_profile={p: round(v) for p, v in sorted(one_m.items())}, total=round(sum(one_m.values()))))


def render(d):
    profs, tot = list(d['baseline']['by_profile']), d['baseline']['total'] or 1
    pct = lambda v, b: f'{100 * v / b:+.1f}%' if b else 'n/a'
    lines = [f"tokenscope whatif: last {d['days']}d, weighted-unit change vs actual ({d['label']})", 'assumptions: ' + d['assumptions'],
             f"baseline weighted units: total {d['baseline']['total']:,}; " +
             ', '.join(f"{p} {v:,}" for p, v in d['baseline']['by_profile'].items()),
             f"{'policy':<34}{'total':>14}{'%':>8}  by profile (%)"]
    for p in d['policies']:
        lines.append(f"{p['policy']:<34}{p['total']:>+14,}{pct(p['total'], tot):>8}  " +
                     ' '.join(f"{n[:6]} {pct(p['by_profile'][n], d['baseline']['by_profile'][n])}" for n in profs))
    m = d['one_m_below_160k']
    lines.append(f"1M-variant sessions that never exceeded 160K: {m['total']:,} weighted units ({100 * m['total'] / tot:.1f}% of total; "
                 'standard-model candidates, no price claim) ' + ', '.join(f"{p} {v:,}" for p, v in m['by_profile'].items()))
    return '\n'.join(lines)
