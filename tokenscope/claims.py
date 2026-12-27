"""The one test behind every "cheaper" or "dearer" TokenScope prints. Rules: docs/measurement.md, "Claims".

A side of a comparison is a list of units that can be resampled independently (a session, a task, an attempt, or one call
that belongs to no session): (least cost, most cost, count), where count is what the cost is divided by (answered calls,
accepted tasks, attempts). Units whose usage was not reported stay in the list with a wide interval; leaving them out
would let missing evidence look like a saving. Standard library only.
"""

import random

from .measure import UNBOUNDED

SEED, REPS = 20260101, 2000


def _extreme(units, sign, empty):
    """The highest (sign 1) or lowest (-1) cost per count of `units`, (cost, count, sure), when each that is not sure may be
    left out. Taking them from the most extreme inwards while they still move the ratio finds it."""
    cost, n = sum(c for c, _, sure in units if sure), sum(k for _, k, sure in units if sure)
    if not n:
        return empty
    maybe = [(c, k) for c, k, sure in units if not sure]
    if sign > 0:
        cost += sum(c for c, k in maybe if not k)
    for c, k in sorted((u for u in maybe if u[1]), key=lambda u: -sign * u[0] / u[1]):
        if sign * (c * n - cost * k) <= 0:
            break
        cost, n = cost + c, n + k
    return cost / n


def worst_case(dear, cheap, seed=SEED, reps=REPS, maybe=((), ())):
    """(base, diff, lo, hi) for the claim "`cheap` costs less per count than `dear`" with every missing number against it:
    `dear` at its least, `cheap` at its most. diff = cheap - dear, with a seeded 90% interval. None = nothing can be claimed:
    a side has fewer than two units (resampling one shows no spread, so any gap would pass) or no count, `dear` may have cost
    nothing, or `cheap` holds a cost without an upper end.

    Why the ends are enough: the resampled units do not depend on what was reported, and counts are not negative. So in
    every resample the difference at these ends is at least the difference at any admissible values, and so is each
    percentile. If the claim holds here it holds for all of them (at the same seed).

    `maybe`: units of (dear, cheap) that may not belong to the comparison at all. In every resample each is left out where
    that weakens the claim, so by the same argument it holds with and without any of them."""
    if min(len(dear), len(cheap)) < 2 or any(u[1] == UNBOUNDED for u in (*cheap, *maybe[1])):
        return None
    low = [(u[0], u[2], True) for u in dear] + [(u[0], u[2], False) for u in maybe[0]]
    high = [(u[1], u[2], True) for u in cheap] + [(u[1], u[2], False) for u in maybe[1]]
    base, top = _extreme(low, -1, 0), _extreme(high, 1, UNBOUNDED)
    if top == UNBOUNDED or base <= 0:
        return None
    rng, diffs = random.Random(seed), []
    for _ in range(reps):  # a resample without any count is set against the claim, not skipped
        c, d = rng.choices(high, k=len(high)), rng.choices(low, k=len(low))
        diffs.append(_extreme(c, 1, UNBOUNDED) - _extreme(d, -1, 0.0))
    diffs.sort()
    return base, top - base, diffs[int(0.05 * reps)], diffs[int(0.95 * reps) - 1]


def cheaper(dear, cheap, threshold=0.0, seed=SEED, reps=REPS, maybe=((), ())):
    """True only if `cheap` costs at least `threshold` (a share) less per count than `dear`, and the 90% interval of the
    difference is below 0, whatever the missing numbers were (and with or without the units in `maybe`)."""
    w = worst_case(dear, cheap, seed, reps, maybe)
    return w is not None and w[3] < 0 and -w[1] / w[0] >= threshold - 1e-12
