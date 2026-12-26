"""The one place that decides what a missing number means. Specification: docs/measurement.md.

A call's weighted cost is an interval [lo, hi]. It is a point when all four counters were reported, a finite interval
when only the cache split is missing, and unbounded above (hi = inf) when input or output is missing. Sums add the ends,
so a total is exact only if every part is. Nothing here turns a missing value into 0. Standard library only.
"""

import math

UNBOUNDED = math.inf
COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens')


def usage_known(row):
    """All four counters reported and consistent (cache read + write fit inside the input total)."""
    get = row.get  # spelled out, not a loop over COUNTERS: this runs several times per ledger row
    i, r, w = get('input_tokens'), get('cached_input_tokens'), get('cache_write_tokens')
    return i is not None and r is not None and w is not None and get('output_tokens') is not None and r + w <= i


def tokens_known(row):
    """Input and output were reported. Enough to count raw tokens, not to weigh them: that also needs the cache split."""
    return row.get('input_tokens') is not None and row.get('output_tokens') is not None


def answered(row):
    """The attempt returned a response that was observed: not a failure, nor a stream handed off before it finished."""
    return row.get('outcome', 'success') == 'success'


def bounds(row, weights, mult=1.0):
    """(lo, hi) weighted units consistent with the counters the row did report.

    With input I known, the I - (known cache parts) tokens left over were each uncached or in a cache bucket whose
    counter is missing. The cost is linear in that split, so its extremes put all of them in the cheapest or dearest
    allowed bucket. Contradictory counters (cache parts above the total) support no statement: [0, inf)."""
    get = row.get
    i, o, r, w = get('input_tokens'), get('output_tokens'), get('cached_input_tokens'), get('cache_write_tokens')
    if i is not None and o is not None and r is not None and w is not None and r + w <= i:  # nearly every row: a point
        lo = ((i - r - w) * weights['uncached'] + r * weights['cache_read'] + w * weights['cache_write']
              + o * weights['output']) * mult
        return lo, lo
    lo = (r or 0) * weights['cache_read'] + (w or 0) * weights['cache_write'] + (o or 0) * weights['output']
    if i is None:
        return lo * mult, UNBOUNDED
    rest = i - (r or 0) - (w or 0)
    if rest < 0:
        return 0.0, UNBOUNDED
    prices = [weights['uncached']] + [weights[k] for k, v in (('cache_read', r), ('cache_write', w)) if v is None]
    hi = UNBOUNDED if o is None else (lo + rest * max(prices)) * mult
    return (lo + rest * min(prices)) * mult, hi


def add(pairs):
    """Sum of intervals. An empty sum is an exact 0: no call was made, as opposed to a call of unknown size."""
    lo = hi = 0.0
    for a, b in pairs:
        lo, hi = lo + a, hi + b
    return lo, hi


def change(before, after):
    """(lo, hi) of (after - before) / before over every pair of totals inside the two intervals; hi is inf when no
    ceiling is known, and the result is None when `before` could be 0 for certain (nothing to compare with)."""
    (bl, bh), (al, ah) = before, after
    if bh <= 0:
        return None
    lo = -1.0 if bh == UNBOUNDED else al / bh - 1
    return lo, (UNBOUNDED if bl <= 0 or ah == UNBOUNDED else ah / bl - 1)


def public(pair):
    """[lo, hi] for JSON: rounded outwards, None for an end that is not known (JSON has no infinity)."""
    lo, hi = pair
    return [math.floor(lo + 1e-6), None if hi == UNBOUNDED else math.ceil(hi - 1e-6)]


def span_text(pair):
    """A public() interval for text output: 'N', 'between N and M', 'at least N' or 'unknown'."""
    lo, hi = pair
    if hi is None and not lo:
        return 'unknown'
    return f'at least {lo:,}' if hi is None else f'{lo:,}' if lo == hi else f'between {lo:,} and {hi:,}'


def compliance(pair, limit):
    """'ok' only if the whole interval is within the limit, 'breach' only if the whole interval is above it."""
    lo, hi = pair
    return 'breach' if lo > limit else 'ok' if hi <= limit else 'unknown'


def _named(result):
    return isinstance(result, dict) and isinstance(result.get('session'), str) and isinstance(result.get('profile'), str)


def separate_sessions(rows, results=()):
    """(rows, results) in which a session id used by several profiles is made distinct ('id@profile'), so code that groups
    by the bare id cannot mix them. Results carry 'session' and, when known, 'profile'. Unshared ids are untouched."""
    rows, results = list(rows), list(results)  # read twice below; malformed results pass through for the caller to count
    owners = {}
    for r in rows:
        if r.get('session_id') and r.get('profile') is not None:
            owners.setdefault(r['session_id'], set()).add(r.get('profile'))
    for r in results:
        if _named(r):
            owners.setdefault(r['session'], set()).add(r['profile'])
    shared = {sid for sid, p in owners.items() if len(p) > 1}
    if not shared:
        return rows, results
    return ([dict(r, session_id=f"{r['session_id']}@{r.get('profile')}") if r.get('session_id') in shared and r.get('profile') is not None
             else r for r in rows],
            [dict(r, session=f"{r['session']}@{r['profile']}") if _named(r) and r['session'] in shared else r for r in results])


def session_key(row):
    """Identity of a session in a ledger row. Session ids are unique per profile, not across profiles."""
    return row.get('profile'), row['session_id']
