"""The one test behind every "cheaper" or "dearer" TokenScope prints. Rules: docs/measurement.md, "Claims".

A side of a comparison is a list of units that can be resampled independently (a session, a task, an attempt, or one call
that belongs to no session): (least cost, most cost, count), where count is what the cost is divided by (answered calls,
accepted tasks, attempts). Units whose usage was not reported stay in the list with a wide interval; leaving them out
would let missing evidence look like a saving. Standard library only.
"""

import random

from .measure import UNBOUNDED

SEED, REPS = 20260101, 2000


def _ratio(costs, counts, empty):
    n = sum(counts)
    return sum(costs) / n if n else empty


def worst_case(dear, cheap, seed=SEED, reps=REPS):
    """(base, diff, lo, hi) for the claim "`cheap` costs less per count than `dear`" with every missing number against it:
    `dear` at its least, `cheap` at its most. diff = cheap - dear, with a seeded 90% interval. None = nothing can be claimed:
    a side has fewer than two units (resampling one shows no spread, so any gap would pass) or no count, `dear` may have cost
    nothing, or `cheap` holds a cost without an upper end.

    Why the ends are enough: the resampled units do not depend on what was reported, and counts are not negative. So in
    every resample the difference at these ends is at least the difference at any admissible values, and so is each
    percentile. If the claim holds here it holds for all of them (at the same seed)."""
    if min(len(dear), len(cheap)) < 2 or any(u[1] == UNBOUNDED for u in cheap):
        return None
    low, high = [(u[0], u[2]) for u in dear], [(u[1], u[2]) for u in cheap]
    nd, nc = sum(n for _, n in low), sum(n for _, n in high)
    base = sum(c for c, _ in low) / nd if nd else 0
    if not nc or base <= 0:
        return None
    rng, diffs = random.Random(seed), []
    for _ in range(reps):  # a resample without any count is set against the claim, not skipped
        c, d = rng.choices(high, k=len(high)), rng.choices(low, k=len(low))
        diffs.append(_ratio([x for x, _ in c], [n for _, n in c], UNBOUNDED) - _ratio([x for x, _ in d], [n for _, n in d], 0.0))
    diffs.sort()
    return base, sum(c for c, _ in high) / nc - base, diffs[int(0.05 * reps)], diffs[int(0.95 * reps) - 1]


def cheaper(dear, cheap, threshold=0.0, seed=SEED, reps=REPS):
    """True only if `cheap` costs at least `threshold` (a share) less per count than `dear`, and the 90% interval of the
    difference is below 0, whatever the missing numbers were."""
    w = worst_case(dear, cheap, seed, reps)
    return w is not None and w[3] < 0 and -w[1] / w[0] >= threshold - 1e-12
