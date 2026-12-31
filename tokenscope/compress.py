"""Measured compression events from ledger rows (read-only, no model calls). Proxy, not billing; session ids are sid8 only.

For each auxiliary row with aux_task == 'compression': the last answered main call before it and the next two after it, in
the same session of the same profile. A compression with no later answer there (the session ended, or continued in a child
session) is counted as not observed: it is not evidence that the cache survived. Child sessions are not searched: the
recorded parent is the same for a continuation, a delegated subagent and a branch, so it does not say which one came next.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import accumulate
from statistics import median

from .measure import answered, cache_write, session_key, silent_writers

REBUILD_READ_SHARE = 0.10  # next call reads < 10% of its prompt from cache => prefix lost, a full rebuild


def _low(c):
    """Did this call read almost nothing from cache? None if it does not say."""
    read, size = c.get('cached_input_tokens'), c.get('input_tokens')
    return None if read is None or size is None else read < REBUILD_READ_SHARE * size


def events(rows):
    """[{profile, session, ts, before, after, cw_after, rebuild, unreported}]; before/after = prompt tokens of the last
    answered main call before / the first after (None if absent or unreported); cw_after = cache_write tokens summed over the
    next two (None if either is unreported, also by a provider that never reports a write). rebuild is inferred: True if that first call, or an attempt before it that got no
    answer (the retry then reads the cache it rebuilt), read almost nothing from cache; None if one of them does not say.
    unreported = there was a later answer, or a call that may have been one (no recorded outcome, or no session id and the same
    profile), but rebuild is None; or the row does not name its session. A call without a session id that may have come first
    leaves rebuild as it is only if it says the same. Which compressions can be assessed never depends on what usage was reported."""
    mains, failures, nobody = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        if r['kind'] == 'main':
            if r['session_id']:
                (mains if answered(r) else failures)[session_key(r)].append(r)
            else:
                nobody[r['profile']].append(r)
    # Both lists are searched by time, and the unanswered attempts are counted once, so a long session costs no more per
    # compression than a short one.
    start = lambda c: c['started_at'] or 0
    for calls in (*mains.values(), *failures.values(), *nobody.values()):  # rows may arrive in any order
        calls.sort(key=start)
    times = {k: [start(c) for c in v] for k, v in mains.items()}
    lost = {k: ([start(f) for f in v],
                *(list(accumulate(map(test, v), initial=0)) for test in (
                    lambda f: f.get('outcome') not in ('failed', 'stream_handoff'),  # it may have been the answer
                    lambda f: _low(f) is True,
                    lambda f: _low(f) is None)))
            for k, v in failures.items()}
    anyone = {p: ([start(c) for c in v], *(list(accumulate((_low(c) is x for c in v), initial=0)) for x in (True, False, None)))
              for p, v in nobody.items()}
    out, mute = [], silent_writers(rows)
    for r in rows:
        if r['kind'] != 'auxiliary' or r.get('aux_task') != 'compression' or r.get('outcome') == 'failed':
            continue
        key, t = session_key(r) if r['session_id'] else None, r['started_at']
        calls = mains.get(key, [])
        i = bisect_left(times.get(key, []), t)
        nxt = calls[i:i + 2]
        a = nxt[0] if nxt else None
        written = [cache_write(c, mute) for c in nxt]
        unsure = low = silent = 0  # over the unanswered attempts between the compression and the next answer
        if key in lost:
            when, maybe, yes, none = lost[key]
            lo = bisect_left(when, t)
            hi = len(when) if a is None else max(lo, bisect_right(when, start(a)))
            unsure, low, silent = (n[hi] - n[lo] for n in (maybe, yes, none))
        first = _low(a) if a else None
        rebuild = None if a is None or unsure else True if low or first is True else None if silent or first is None else False
        if r['profile'] in anyone:
            when, *says = anyone[r['profile']]
            lo = bisect_left(when, t)
            hi = len(when) if a is None else max(lo, bisect_right(when, start(a)))
            if any(n[hi] > n[lo] and (x is None or x is not rebuild) for x, n in zip((True, False, None), says)):
                unsure, rebuild = unsure + 1, None
        out.append(dict(profile=r['profile'], session=r['session_id'], ts=t,
                        before=calls[i - 1].get('input_tokens') if i else None,
                        after=a.get('input_tokens') if a else None,
                        cw_after=sum(written) if written and None not in written else None,  # unknown is not zero
                        rebuild=rebuild, unreported=rebuild is None and (a is not None or unsure > 0 or not r['session_id'])))
    return out


def summarize(evs):
    """Aggregate events; every figure carries n. Medians are None when there is nothing to take a median of."""
    med = lambda k: (round(median(v)) if (v := [e[k] for e in evs if e[k] is not None]) else None)
    seen = [e for e in evs if e['rebuild'] is not None]
    rebuilt, share = sum(e['rebuild'] for e in seen), lambda n: round(n / len(evs), 3)
    return dict(n=len(evs), n_with_after=len(seen), n_unobserved=len(evs) - len(seen), median_before=med('before'), median_after=med('after'),
                median_cache_write_after=med('cw_after'),
                rebuild_share=round(rebuilt / len(seen), 3) if seen else None,
                # of all n: each one that cannot be assessed may have rebuilt or not
                rebuild_share_bounds=[share(rebuilt), share(rebuilt + len(evs) - len(seen))] if evs else None)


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
            lines.append(f"{'':<24}  {s['n_unobserved']} of {s['n']} have no usable later call: whether they rebuilt the cache is unknown"
                         + ('; between {:.0%} and {:.0%} of all did'.format(*s['rebuild_share_bounds']) if s['n_with_after'] else ''))
    if not d['profiles']:
        lines.append('no compression events in the window')
    return '\n'.join(lines)
