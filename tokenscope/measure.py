"""The one place that decides what a missing number means. Specification: docs/measurement.md.

A call's weighted cost is an interval [lo, hi]. It is a point when all four counters were reported, a finite interval
when only the cache split is missing, and unbounded above (hi = inf) when input or output is missing. Sums add the ends,
so a total is exact only if every part is. Nothing here turns a missing value into 0. Standard library only.
"""

import math

UNBOUNDED = math.inf
COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens')
TRANSCRIPTS = ('cc-', 'cx-')  # how the event ids of claudecode.py and codex.py begin
CONTEXT_LIMIT, OUTPUT_LIMIT = 1_000_000, 64_000  # largest prompt and answer assumed for a failed call that reported nothing


def plural(n, noun):
    """`1 call`, `2 calls`."""
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def usage_known(row):
    """All four counters reported and consistent (cache read + write fit inside the input total)."""
    get = row.get  # spelled out, not a loop over COUNTERS: this runs several times per ledger row
    i, r, w = get('input_tokens'), get('cached_input_tokens'), get('cache_write_tokens')
    return i is not None and r is not None and w is not None and get('output_tokens') is not None and r + w <= i


def tokens_known(row):
    """Input and output were reported. Enough to count raw tokens, not to weigh them: that also needs the cache split."""
    return row.get('input_tokens') is not None and row.get('output_tokens') is not None


def cache_read_known(row):
    """The call reported its prompt size and what it read from cache, and its counters fit together."""
    i, r = row.get('input_tokens'), row.get('cached_input_tokens')
    return i is not None and r is not None and r + (row.get('cache_write_tokens') or 0) <= i


def cache_read_share(rows):
    """Cache reads / input over the calls for which cache_read_known, None when they had no input. A rate of the calls that
    reported it, never a share of a window: the caller says beside it how many did not."""
    both = [(r['cached_input_tokens'], r['input_tokens']) for r in rows if cache_read_known(r)]
    size = sum(i for _, i in both)
    return round(sum(r for r, _ in both) / size, 3) if size else None


def writer(row):
    """Who counted the call: whether cache writes are reported at all depends on this."""
    return row.get('profile'), row.get('provider'), row.get('model')


def silent_writers(rows):
    """The (profile, provider, model) groups that read from cache and never reported a cache write. Something was written,
    so a 0 from them means "not reported": Codex sends 0 with every answer. Where nothing was read either, no cache is
    seen and 0 stands. Pass every row at hand, not one session: a single write anywhere shows that the group reports."""
    read, wrote = set(), set()
    for r in rows:
        if r.get('cache_write_tokens'):
            wrote.add(writer(r))
        elif r.get('cached_input_tokens'):
            read.add(writer(r))
    return read - wrote


def cache_write(row, silent):
    """What the call wrote to cache, None when it did not report it or belongs to a group that never does (`silent`)."""
    return None if silent and writer(row) in silent else row['cache_write_tokens']


def answered(row):
    """The attempt returned a response that was observed: not a failure, nor a stream handed off before it finished."""
    return row.get('outcome', 'success') == 'success'


def from_transcript(event_id):
    """The call was read from a Claude Code or Codex transcript. Those never show a failed call."""
    return str(event_id or '').startswith(TRANSCRIPTS)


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


def failed_ceiling(weights, mult=1.0, context=None):
    """Most a failed call of unknown size is ASSUMED to have used: a full context, all written to cache, and a full answer.

    Only comparisons use it (docs/measurement.md, "Claims"); totals never do. It must not come from the calls being compared:
    hiding the usage of a large failed call would then lower the ceiling and could create a saving."""
    dearest = max(weights['uncached'], weights['cache_read'], weights['cache_write'])
    return ((context or CONTEXT_LIMIT) * dearest + OUTPUT_LIMIT * weights['output']) * mult


def claim_bounds(row, weights, mult=1.0, context=None):
    """`bounds` for use in a comparison: a FAILED call without an upper end gets the assumed ceiling. An answered call does
    not: an answer without usage is a gap in the source, and nothing limits how many of those there are."""
    lo, hi = bounds(row, weights, mult)
    if hi == UNBOUNDED and row.get('outcome') == 'failed':
        hi = max(lo, failed_ceiling(weights, mult, context))
    return lo, hi


def total(values):
    """Sum of the values that were reported: None when there are values and none was reported, 0 when there are none."""
    values = list(values)
    known = [v for v in values if v is not None]
    return sum(known) if known or not values else None


def tally(flags):
    """(count, unknown) for a yes/no property of each item, where None means the item does not say. The true count lies in
    [count, count + unknown]. count is None when there are items and none of them says, so 0 is never a guess."""
    flags = list(flags)
    unknown = sum(f is None for f in flags)
    return (None if flags and unknown == len(flags) else sum(f is True for f in flags)), unknown


def add(pairs):
    """Sum of intervals. An empty sum is an exact 0: no call was made, as opposed to a call of unknown size."""
    lo = hi = 0.0
    for a, b in pairs:
        lo, hi = lo + a, hi + b
    return lo, hi


def least_share(part, rest):
    """The least share of the whole that `part` can be: its least against the most the `rest` allows (both intervals). For a
    threshold on a share: 0 when nothing limits the rest."""
    lo, hi = part[0], rest[1]
    return lo / (lo + hi) if lo > 0 and hi != UNBOUNDED else 0.0


def change(before, after):
    """(lo, hi) of (after - before) / before over every pair of totals inside the two intervals; hi is inf when no
    ceiling is known, and the result is None when `before` could be 0 for certain (nothing to compare with)."""
    (bl, bh), (al, ah) = before, after
    if bh <= 0:
        return None
    lo = -1.0 if bh == UNBOUNDED else al / bh - 1
    return lo, (UNBOUNDED if bl <= 0 or ah == UNBOUNDED else ah / bl - 1)


def pct_range(before, after):
    """`change` as whole percentages [lo, hi] rounded outwards, hi None when it has no ceiling; None when undefined."""
    both = change(before, after)
    return both and [math.floor(100 * both[0] + 1e-9), None if both[1] == UNBOUNDED else math.ceil(100 * both[1] - 1e-9)]


def pct_range_text(pair):
    lo, hi = pair
    return f'at least {lo:+d}%' if hi is None else f'between {lo:+d}% and {hi:+d}%'


def public(pair):
    """[lo, hi] for JSON: rounded outwards, None for an end that is not known (JSON has no infinity)."""
    lo, hi = pair
    return [math.floor(lo + 1e-6), None if hi == UNBOUNDED else math.ceil(hi - 1e-6)]


def _open_ended(v):
    if isinstance(v, list):
        return [_open_ended(x) for x in v]
    if not isinstance(v, dict):
        return v
    out = {}
    for k, x in v.items():
        if k in ('weighted_bounds', 'used_bounds'):
            out[k] = x and [x[0], None]
        elif k in ('change_pct', 'change_pct_bounds'):
            out[k] = None
        elif k == 'share_basis':
            out[k] = 'known usage'
        else:  # a session belongs to one profile, so one that was read is whole
            out[k] = x if k == 'sessions' else _open_ended(x)
    if 'used_bounds' in v:
        out['lower_bound'] = True
    return out


def incomplete(data, ledgers):
    """A usage report from which the `ledgers` are missing: they are named, and no total in it, however deep, keeps an
    upper end or a percentage change. The missing calls could belong to any day, model, project or route."""
    return dict(_open_ended(data), unreadable_ledgers=list(ledgers)) if ledgers else data


def figure(n, missing):
    """A sum for text output, where `missing` calls did not report what is being summed: 'unknown', 'at least N' or 'N'."""
    return 'unknown' if n is None else ('at least ' if missing else '') + f'{n:,}'


def span_text(pair):
    """A public() interval for text output: 'N', 'between N and M', 'at least N' or 'unknown'."""
    lo, hi = pair
    if hi is None and not lo:
        return 'unknown'
    return f'at least {lo:,}' if hi is None else f'{lo:,}' if lo == hi else f'between {lo:,} and {hi:,}'


def percent(part, whole, places=None):
    """100 * part / whole rounded to `places`, but 0 only for nothing and 100 only for all of it: what would round to
    either keeps two digits instead."""
    if not 0 < part < whole:
        return round(100 * part / (whole or 1), places)
    pct = 100 * part / whole
    if round(pct, places) in (0, 100):
        rest = float(f'{min(pct, 100 - pct):.2g}')
        return rest if pct < 50 else round(100 - rest, 9)
    return round(pct, places)


def share_text(v, places=0):
    """A share (0 to 1) as a percentage: 0% only for nothing and 100% only for all of it, so a small part never reads as none."""
    if v is None:
        return 'unknown'
    text, step = f'{100 * v:z.{places}f}', 10 ** -places  # z: no "-0"
    return (f'<{step:g}%' if v > 0 and not float(text) else f'>{100 - step:g}%' if v < 1 and float(text) >= 100 else f'{text}%')


def weighted_text(n, missing, pair):
    """A weighted total for text output, where `missing` calls did not report all of their usage. What those calls did
    report counts too: `pair` is the public() interval of all calls, without an upper end when a ledger is missing."""
    return span_text(pair) if pair and (missing or pair[1] is None) else figure(n, missing)


def compliance(pair, limit):
    """'ok' only if the whole interval is within the limit, 'breach' only if the whole interval is above it."""
    lo, hi = pair
    return 'breach' if lo > limit else 'ok' if hi <= limit else 'unknown'


def _named(result):
    return isinstance(result, dict) and isinstance(result.get('session'), str) and isinstance(result.get('profile'), str)


def separate_sessions(rows, results=()):
    """(rows, results) in which a session id used by several profiles is made distinct ('id@profile'), so code that groups
    by the bare id cannot mix them. Results carry 'session' and, when known, 'profile'. Unshared ids are untouched. What is
    renamed keeps its id as 'recorded_id': the session metadata knows no other (model_of)."""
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
    return ([dict(r, session_id=f"{r['session_id']}@{r.get('profile')}", recorded_id=r['session_id']) if r.get('session_id') in shared and r.get('profile') is not None
             else r for r in rows],
            [dict(r, session=f"{r['session']}@{r['profile']}", recorded_id=r['session']) if _named(r) and r['session'] in shared else r for r in results])


def shared_ids(keys):
    """Session ids used by more than one profile, from (profile, session id) keys."""
    owners = {}
    for profile, sid in keys:
        owners.setdefault(sid, set()).add(profile)
    return {sid for sid, p in owners.items() if len(p) > 1}


def session_meta(meta, key, shared):
    """state.db metadata of one (profile, session id), or None. A session's metadata may sit in another profile's state.db
    (delegation does that), so the bare id is enough unless several profiles use it: then only the owner's counts."""
    m = meta.get(key) or meta.get(key[1])
    return m if m and (key[1] not in shared or m.get('profile') == key[0]) else None


def model_of(row, meta):
    """The row's model, else the one state.db recorded for its session (its own profile's entry when several exist)."""
    if row.get('model'):
        return row['model']
    meta, sid = meta or {}, row.get('recorded_id') or row.get('session_id')
    return (meta.get((row.get('profile'), sid)) or meta.get(sid) or {}).get('model')


def session_key(row):
    """Identity of a session in a ledger row. Session ids are unique per profile, not across profiles."""
    return row.get('profile'), row['session_id']
