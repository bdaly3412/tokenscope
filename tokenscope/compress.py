"""Measured compression events from ledger rows (read-only, no model calls). Proxy, not billing; session ids are sid8 only.

For each auxiliary row with aux_task == 'compression': the last main call before it and the next two main calls after
it, in the same session of the same profile. A compression with no later call there (the session ended, or continued
in a child session) is counted as not observed: it is not evidence that the cache survived.
"""

from collections import defaultdict
from statistics import median

from .measure import session_key

REBUILD_READ_SHARE = 0.10  # next call reads < 10% of its prompt from cache => prefix lost, a full rebuild


def events(rows):
    """[{profile, session, ts, before, after, cw_after, rebuild}]; before/after = prompt tokens of the last main call
    before / first main call after (None if absent or unreported); cw_after = cache_write tokens summed over the next two
    main calls (None if either is unreported); rebuild = True/False/None (None = no call after, its usage is unreported, or
    a failed attempt came first: the retry may be reading a cache that attempt had to rebuild)."""
    mains, failures = defaultdict(list), defaultdict(list)
    for r in rows:
        # a failed call with no usage got no response: it is neither the size before nor the call that reads the new cache
        if r['kind'] == 'main' and r['session_id']:
            lost = r.get('outcome') == 'failed' and r.get('input_tokens') is None
            (failures if lost else mains)[session_key(r)].append(r)
    for calls in mains.values():  # prev/next below assume time order; rows may arrive in any order
        calls.sort(key=lambda c: c['started_at'] or 0)
    out = []
    for r in rows:
        if r['kind'] != 'auxiliary' or r.get('aux_task') != 'compression' or not r['session_id'] or r.get('outcome') == 'failed':
            continue
        calls, t = mains.get(session_key(r), ()), r['started_at']
        prev = [c for c in calls if c['started_at'] < t]
        nxt = [c for c in calls if c['started_at'] >= t][:2]
        a = nxt[0] if nxt else None
        written = [c.get('cache_write_tokens') for c in nxt]
        read, size = (a.get('cached_input_tokens'), a.get('input_tokens')) if a else (None, None)
        rebuild = None if read is None or size is None else read < REBUILD_READ_SHARE * size
        if rebuild is False and any(t <= f['started_at'] <= a['started_at'] for f in failures.get(session_key(r), ())):
            rebuild = None
        out.append(dict(profile=r['profile'], session=r['session_id'], ts=t,
                        before=prev[-1].get('input_tokens') if prev else None,
                        after=size,
                        cw_after=sum(written) if written and None not in written else None,  # unknown is not zero
                        rebuild=rebuild, unreported=a is not None and rebuild is None))  # a later call, but no evidence
    return out


def summarize(evs):
    """Aggregate events; every figure carries n. Medians are None when there is nothing to take a median of."""
    med = lambda k: (round(median(v)) if (v := [e[k] for e in evs if e[k] is not None]) else None)
    seen = [e for e in evs if e['rebuild'] is not None]
    return dict(n=len(evs), n_with_after=len(seen), n_unobserved=len(evs) - len(seen), median_before=med('before'), median_after=med('after'),
                median_cache_write_after=med('cw_after'),
                rebuild_share=round(sum(e['rebuild'] for e in seen) / len(seen), 3) if seen else None)


def audit(rows):
    """{profile: summary} over the given rows."""
    by = defaultdict(list)
    for e in events(rows):
        by[e['profile']].append(e)
    return dict(label='measured, proxy not billing', profiles={p: summarize(v) for p, v in sorted(by.items())})


def render(d):
    f = lambda v: '-' if v is None else f'{v:,}'
    lines = [f"tokenscope compress-audit ({d['label']}): compression = aux_task 'compression'; before = last main call before, "
             'after = next main call, rebuild = next call reads <10% of its prompt from cache',
             f"{'profile':<24}{'n':>5}{'before':>10}{'after':>10}{'cw next2':>10}{'rebuild':>9}{'n_after':>8}"]
    for p, s in d['profiles'].items():
        rb = '-' if s['rebuild_share'] is None else f"{s['rebuild_share']:.0%}"
        lines.append(f"{p:<24}{s['n']:>5}{f(s['median_before']):>10}{f(s['median_after']):>10}"
                     f"{f(s['median_cache_write_after']):>10}{rb:>9}{s['n_with_after']:>8}")
        if s['n_unobserved']:
            lines.append(f"{'':<24}  {s['n_unobserved']} of {s['n']} have no usable later call: whether they rebuilt the cache is unknown")
    if not d['profiles']:
        lines.append('no compression events in the window')
    return '\n'.join(lines)
