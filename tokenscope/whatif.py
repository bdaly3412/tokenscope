"""Offline counterfactual simulator over real ledgers + state.db. SIMULATION, proxy not billing; no model calls.

Per session, the ledger's per-call prompt sizes are replayed with one policy applied. Each simulated call keeps the
real uncached part, real output and (at most) the real cache write; what the policy removes comes out of the cache
read, except at the call where a removed result first appeared (it comes out of that call's cache write).
Assumptions bias toward lower simulated use (upper bound on savings): no cache-prefix invalidation, no quality loss, no re-summarising cost.
"""

import bisect
from collections import defaultdict
from statistics import median

from .attrib import _weighted_total
from .diagnose import DEFAULT_WEIGHTS, _multiplier, usage_known
from .measure import cache_write, model_of, plural, session_key, share_text, silent_writers
from .sources import left_out_text, not_checked_text, output_coverage

BASE_CUTS = (5_000, 10_000, 15_000)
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
        gap = k and ((c['started_at'] or 0) - (calls[k - 1]['ended_at'] or calls[k - 1]['started_at'] or 0))
        rebuilt = idle and gap > IDLE_GAP and W >= REBUILD_MIN
        reset = base + summary < pn and ((cap and pn > cap) or rebuilt)
        if reset:
            offset, pn = P - run - (base + summary), base + summary
            u = min(U, pn)
            r = 0 if rebuilt or rewrite_base else min(base, pn - u)  # compression keeps the system-prompt prefix cached; idle expired it
            out.append((dict(c, input_tokens=pn, cached_input_tokens=r, cache_write_tokens=pn - u - r), summary))
        else:
            # a removed result comes out of what the call wrote; a provider that does not report writes sent it as uncached input
            u = min(max(U - max(fresh[k] - W, 0), 0), pn)
            w = min(max(W - fresh[k], 0), pn - u)
            out.append((dict(c, input_tokens=pn, cached_input_tokens=pn - u - w, cache_write_tokens=w), 0))
    return out


def _one_m(calls, meta):
    """The calls of one session that ran on a 1M-context variant (`[1m]`). The ledger may name it call by call. state.db names one
    model for the whole session: it stands for every call, or in a session of several models for the calls of that model."""
    big = lambda name: '[1m]' in (name or '').lower()
    said = model_of(dict(calls[0], model=None), meta) or ''
    named = {c['model'] for c in calls if c['model']}
    if not big(said):
        return [c for c in calls if big(c['model'])]
    if len(named) < 2:
        return calls
    same = lambda name: name.lower().rsplit('/', 1)[-1].replace('.', '-')
    return [c for c in calls if not c['model'] or big(c['model']) or same(c['model']) == same(said).replace('[1m]', '')]


def _results_of(results, key):
    """Tool results of one (profile, session id): a result that names another profile belongs to another session."""
    return [r for r in results.get(key[1], ()) if r.get('profile') in (None, key[0])]


def _delta(sessions, results, weights, mult, meta, refetch, summary, **policy):
    """{profile: weighted-unit change vs actual} (negative = saving), refetch penalty included."""
    clip, mask, only = policy.pop('clip', None), policy.pop('mask', None), policy.pop('only', None)
    by = defaultdict(float)
    for key, calls in sessions.items():
        starts = [c['started_at'] or 0 for c in calls]
        events, pen = [], []
        for r in _results_of(results, key):
            t = (r['chars'] or 0) // 4
            j = bisect.bisect_right(starts, r['ts'] or 0)  # the first call after it; whatif() has sorted them
            if j == len(starts) or (only and r['tool'] != only):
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
            by[calls[j]['profile']] += x * refetch * (weights['cache_write'] + weights['cache_read']) * _multiplier(model_of(calls[j], meta), mult)
    return by


def whatif(rows, results, meta, days, weights=None, multipliers=None, summary=4000, refetch=0.10, rewrite_base=False,
           read=None, recorded=True):
    """Unknown usage is never summed as 0: a row whose usage is unknown (diagnose.usage_known) is left out and counted,
    and a main session with any such call is left out whole (the replay needs every prompt size in order). A profile
    with no row left has weighted units None (unknown). `read` (``sources.load_outputs``) says whose tool output was read: a
    profile with none has no result of the clip and mask policies, and neither has the total. The same holds for the
    idle hand-off where the call after such a gap is of a provider that never reports cache writes."""
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    cov = output_coverage(rows, read) if read else dict(status='checked', not_checked=[])
    blind = {p for p in cov['not_checked'] if output_coverage([r for r in rows if r['profile'] == p], read)['status'] == 'not_checked'}
    profiles = {r['profile'] for r in rows}
    quiet = recorded and not rows  # no call in a ledger is 0; without a ledger (`recorded`) the use is unknown
    unknown = [r for r in rows if not usage_known(r)]
    lost = [r for r in unknown if r['kind'] == 'main' and r['session_id']]
    gone = {session_key(r) for r in lost}
    kept = [r for r in rows if usage_known(r) and not (r['kind'] == 'main' and session_key(r) in gone)]
    left_out = dict(unknown_usage_rows=len(unknown), unknown_usage_sessions=len(gone),
                    known_rows_in_those_sessions=len(rows) - len(unknown) - len(kept),
                    session_profiles=sorted({r['profile'] for r in lost}))
    every, rows = rows, kept
    mains = defaultdict(list)
    for r in rows:
        if r['kind'] == 'main' and r['session_id']:
            mains[session_key(r)].append(r)
    for calls in mains.values():  # _session and the result alignment assume time order
        calls.sort(key=lambda c: c['started_at'] or 0)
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
    silent = silent_writers(rows)  # a rebuild shows only in a write: with none reported, that policy has no known effect
    unseen = {b['profile'] for calls in mains.values() for a, b in zip(calls, calls[1:]) if cache_write(b, silent) is None
              and (b['started_at'] or 0) - (a['ended_at'] or a['started_at'] or 0) > IDLE_GAP}
    out = []
    for name, kw in pol:
        # clip and mask act on tool results, a hand-off on a cache write: where that was not read or reported, no answer
        dark = blind if 'clip' in kw or 'mask' in kw else unseen if 'idle' in kw else set()
        d = _delta(mains, res, weights, multipliers, meta, refetch, summary, rewrite_base=rewrite_base, **kw)
        out.append(dict(policy=name, by_profile={p: round(d.get(p, 0)) if p in base and p not in dark else None
                                                 for p in sorted(profiles)},
                        total=round(sum(d.values())) if (base or quiet) and not dark else None))
    one_m, unnamed = defaultdict(float), set()
    for calls in mains.values():
        big = _one_m(calls, meta)
        if max(_n(c, 'input_tokens') for c in calls) < ONE_M_CAP:
            if big:
                one_m[calls[0]['profile']] += sum(_weighted_total(c, weights, multipliers, meta) for c in big)
            elif any(str(c.get('event_id') or '').startswith('cc-') for c in calls):
                unnamed.add(calls[0]['profile'])  # a Claude Code transcript never names the variant
    dark = defaultdict(list)
    for r in every:
        if r['kind'] == 'main' and session_key(r) in gone:
            dark[session_key(r)].append(r)
    for calls in dark.values():  # left out whole, but one of them may be such a session: then the size is unknown, not 0
        if max(_n(c, 'input_tokens') for c in calls) < ONE_M_CAP and (
                _one_m(calls, meta) or any(str(c.get('event_id') or '').startswith('cc-') for c in calls)):
            unnamed.add(calls[0]['profile'])
    bases, cut = defaultdict(list), defaultdict(lambda: defaultdict(float))
    for calls in mains.values():
        p = calls[0]['profile']
        # nothing cached in one of them: the size of the base does not show there (Codex reports no writes), it is not 0
        bases[p].append(min(_n(c, 'cached_input_tokens') + _n(c, 'cache_write_tokens') for c in calls[:5]) or None)
        most = min(_n(c, 'input_tokens') for c in calls)  # every prompt holds the base, so it is no larger than the smallest one
        for c in calls:
            m = _multiplier(model_of(c, meta), multipliers)
            R, W = _n(c, 'cached_input_tokens'), _n(c, 'cache_write_tokens')
            for x in BASE_CUTS:  # the base is the start of the prompt: read from cache first, else written, else sent uncached
                r = min(x, most, R)
                w = min(min(x, most) - r, W)
                u = min(x, most) - r - w
                cut[p][x] -= (r * weights['cache_read'] + w * weights['cache_write'] + u * weights['uncached']) * m
    base_prompt = {p: dict(sessions=len(v), median_base=round(median(b)) if (b := [y for y in v if y]) else None, delta={str(x): round(cut[p][x]) for x in BASE_CUTS})
                   for p, v in sorted(bases.items())}
    return dict(label=LABEL, days=days, tool_output=cov, base_prompt=base_prompt, summary_tokens=summary, refetch_share=refetch,
                assumptions=(f'compress/idle reset context to session base + {summary:,}-token summary (summary written once; base '
                             f'{"rewritten too" if rewrite_base else "stays cached for compress, rewritten after idle"}; summary output charged); '
                             f'clip/mask refetch penalty = {refetch:.0%} of removed tokens written + read once; no cache-prefix '
                             'invalidation or quality effect modelled (biases toward lower simulated use); only main calls change'),
                baseline=dict(by_profile={p: round(base[p]) if p in base else None for p in sorted(profiles)},
                              total=round(sum(base.values())) if base or quiet else None),
                left_out=left_out,
                policies=out,
                one_m_below_160k=dict(by_profile={p: None if p in unnamed else round(one_m[p]) for p in sorted({*one_m, *unnamed})},
                                      total=None if unnamed else round(sum(one_m.values()))))


def labels(profiles):
    """Column names: an agent ledger goes without `agent:`, unless a Hermes profile has that name. Never cut short."""
    return [p.removeprefix('agent:') if p.removeprefix('agent:') == p or p.removeprefix('agent:') not in profiles else p
            for p in profiles]


def render(d):
    profs, tot = list(d['baseline']['by_profile']), d['baseline']['total']
    pct = lambda v, b: 'unknown' if v is None or b is None else f'{100 * v / b:+z.1f}%' if b else 'n/a'
    num = lambda v: 'unknown' if v is None else f'{v:,}'
    lo, failed, other = d['left_out'], d.get('failed_calls_left_out'), d.get('other_attempts_left_out')
    lines = [f"tokenscope whatif: last {d['days']}d, weighted-unit change vs actual ({d['label']})", 'assumptions: ' + d['assumptions'],
             f"baseline weighted units: total {num(d['baseline']['total'])}; " +
             ', '.join(f"{p} {num(v)}" for p, v in d['baseline']['by_profile'].items())]
    if failed or other:
        lines.append(left_out_text(failed, other))
    if lo['unknown_usage_rows']:
        lines.append(f"left out: {plural(lo['unknown_usage_rows'], 'call')} with unknown usage, never counted as 0; "
                     f"{lo['unknown_usage_sessions']:,} main sessions with such a call left out whole "
                     f"(+{lo['known_rows_in_those_sessions']:,} known calls"
                     + (f"; profiles {', '.join(lo['session_profiles'])}: partial" if lo['session_profiles'] else '') + ')')
    cov = d['tool_output']
    if cov['not_checked']:
        lines.append(not_checked_text(cov) + ' Clip and mask policies cover what was read only.')
    lines.append(f"{'policy':<34}{'total':>14}{'%':>8}  by profile (%)")
    for p in d['policies']:
        gap = 'not checked' if cov['not_checked'] and p['policy'].startswith(('clip', 'mask')) else 'unknown'
        by = (gap if p['by_profile'][n] is None and n in cov['not_checked'] else pct(p['by_profile'][n], d['baseline']['by_profile'][n])
              for n in profs)
        lines.append(f"{p['policy']:<34}{gap if p['total'] is None else format(p['total'], '+,'):>14}"
                     f"{'' if p['total'] is None else pct(p['total'], tot):>8}  " + ' '.join(f'{n} {v}' for n, v in zip(labels(profs), by)))
    m = d['one_m_below_160k']
    share = 'unknown' if tot is None or m['total'] is None else share_text(m["total"] / tot, 1) if tot else 'n/a'
    lines.append(f"1M-variant sessions with no call of 160K or more in this period: {num(m['total'])} weighted units ({share} of total; "
                 'standard-model candidates, no price claim) ' + ', '.join(f"{p} {num(v)}" for p, v in m['by_profile'].items())
                 + ('; unknown where Claude Code transcripts do not name the variant or a session was left out' if m['total'] is None else ''))
    lines.append('(g) smaller base prompt, UPPER BOUND: every main call carries X fewer tokens, each priced as that call paid for the start '
                 'of its prompt')
    lines.append(f"{'profile':<24}{'sessions':>9}{'median base':>12}" + ''.join(f'{x // 1000}K %'.rjust(10) for x in BASE_CUTS))
    for p, b in sorted(d['base_prompt'].items(), key=lambda kv: -d['baseline']['by_profile'].get(kv[0], 0))[:8]:
        pb = d['baseline']['by_profile'].get(p) or 1
        lines.append(f"{p[:23]:<24}{b['sessions']:>9}{num(b['median_base']):>12}" + ''.join(f"{100 * b['delta'][str(x)] / pb:>+z10.1f}" for x in BASE_CUTS))
    lines.append('(h) 1M-variant sessions with no call of 160K or more in this period, per profile (weighted units, % of profile; no price claim)')
    for p, v in sorted(m['by_profile'].items(), key=lambda kv: -(kv[1] or 0))[:8]:
        lines.append(f"{p[:23]:<24}{num(v):>12}" + ('' if v is None else f"{share_text(v / (d['baseline']['by_profile'].get(p) or 1), 1):>9}"))
    return '\n'.join(lines)
