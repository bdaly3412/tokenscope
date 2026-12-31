"""Paired cost statistics for experiments where the same task runs under two arms (stdlib only).

Cost of an agent run is multiplicative and heavy-tailed: tasks differ several-fold in size and a run's length varies by
about 30% between repeats (σ of ln(cost ratio) ≈ 0.32 in the 2026-12 CCE pilot). The analysis unit is therefore the
paired log ratio d_i = ln(cost_arm_i / cost_base_i), summarised as a geometric-mean ratio exp(mean d) with a Student-t
interval. `benchmarks/paired_intervals.py` measured the alternatives on simulated pairs with that noise (4000 replicates
per cell, normal, heavy-tailed and skewed noise): the t interval covered 94.5-96.1% from n = 4 to 30, while percentile
bootstraps, of the log ratio or of the additive cost difference, covered about 80% at n = 4, 89-91% at n = 12 and
92-93% at n = 30. Their apparent extra power is that false-claim rate. When the arm itself adds variance (occasional
long runs, or a task-by-arm effect) the t interval held 92.6-95.2%, a little under nominal, and power for a true 20% saving
fell from about 95% to 65-73% at 30 tasks. See docs/experiment-design.md.

Also here: sample-size planning from a measured σ, an exact sign-flip test, and price-corner robustness (a verdict that
holds only at one assumed price is not a verdict).
"""

import itertools
import math
import random

Z = {0.8: 0.8416212335729143, 0.9: 1.2815515655446004, 0.95: 1.6448536269514722, 0.975: 1.959963984540054}
# Price box for corner robustness, as multiples of base input price (Anthropic 2026-12 list prices: cache read 0.025-0.1x,
# cache write 1.25x (5m) to 2x (1h), output 4-5x). Uncached input is the unit.
CORNERS = tuple(dict(uncached=1.0, cache_read=c, cache_write=w, output=p)
                for c in (0.025, 0.05, 0.1) for w in (1.25, 2.0) for p in (4.0, 5.0))
COMPONENTS = ('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens')


# ---- Student t ---------------------------------------------------------------------------------------------------------

def _betacf(a, b, x):
    """Continued fraction for the regularised incomplete beta (Lentz; Numerical Recipes 6.4)."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-16:
            break
    return h


def _ibeta(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


def t_cdf(t, df):
    """P(T <= t) for Student t with df > 0 degrees of freedom."""
    p = 0.5 * _ibeta(df / 2.0, 0.5, df / (df + t * t))
    return 1.0 - p if t > 0 else p


def t_quantile(p, df):
    """Inverse of t_cdf (bisection to 1e-12; 0 < p < 1)."""
    if not 0 < p < 1:
        raise ValueError('p must be in (0, 1)')
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_quantile(1 - p, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < p:
        hi *= 2
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return (lo + hi) / 2


def share_upper(k, n, p=0.975):
    """Upper end of the exact (Clopper-Pearson) interval for a share, k seen in n: the share at which seeing k or fewer has a
    chance of 1 - p. k need not be whole: the binomial sum is an incomplete beta, which has a value in between."""
    if k >= n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _ibeta(n - k, k + 1, 1 - mid) > 1 - p else (lo, mid)
    return (lo + hi) / 2


# ---- paired log ratios -------------------------------------------------------------------------------------------------

def log_ratios(pairs):
    """[ln(arm / base)] for (base, arm) cost pairs; a pair with a non-positive or non-finite cost is skipped."""
    out = []
    for b, a in pairs:
        if isinstance(b, (int, float)) and isinstance(a, (int, float)) and b > 0 and a > 0 \
                and math.isfinite(b) and math.isfinite(a):
            out.append(math.log(a / b))
    return out


def left_out(pairs):
    """How many pairs log_ratios skips although something was used, or may have been: their cost is unknown, or 0 on one side
    only. A pair that is 0 on both sides made no calls."""
    return sum(not log_ratios([p]) and tuple(p) != (0, 0) for p in pairs)


def _sd(d):
    n = len(d)
    m = sum(d) / n
    return math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1))


def ratio_interval(d, level=0.95):
    """Geometric-mean cost ratio arm/base with a Student-t interval over paired log ratios `d`.
    None below 2 pairs. sd is the sample σ of the log ratios (the planning input for the next experiment)."""
    n = len(d)
    if n < 2:
        return None
    m, s = sum(d) / n, _sd(d)
    h = t_quantile(0.5 + level / 2, n - 1) * s / math.sqrt(n)
    return dict(n=n, mean_log_ratio=m, sd_log_ratio=s, ratio=math.exp(m), interval=[math.exp(m - h), math.exp(m + h)],
                level=level, degenerate=s <= 1e-9 * max(1.0, abs(m)))


def signflip_p(d, reps=20000, seed=0):
    """Two-sided sign-flip (paired randomisation) p-value for mean(d) = 0. Exact up to 16 pairs, seeded Monte Carlo
    above. Valid without normality when d is symmetric about 0 under the null (arms exchangeable within a pair)."""
    n = len(d)
    if not n:
        return None
    obs = abs(sum(d))
    if n <= 16:
        hits = total = 0
        for signs in itertools.product((1, -1), repeat=n):
            total += 1
            hits += abs(sum(s * x for s, x in zip(signs, d))) >= obs - 1e-12
        return hits / total
    rng = random.Random(seed)
    hits = sum(abs(sum(x if rng.random() < 0.5 else -x for x in d)) >= obs - 1e-12 for _ in range(reps))
    return (hits + 1) / (reps + 1)


def pairs_needed(sigma, saving, alpha=0.05, power=0.8, cap=10000):
    """Smallest n of paired runs for which a two-sided paired t test at `alpha` detects a true cost ratio of
    (1 - saving) with probability >= `power`, given σ of ln(cost ratio) per pair. Normal-approximation power with the t
    critical value (slightly optimistic at n < 6). None if it needs more than `cap`."""
    if not (sigma > 0 and 0 < saving < 1 and 0 < alpha < 1 and 0 < power < 1):
        raise ValueError('need sigma > 0 and saving, alpha, power in (0, 1)')
    delta = -math.log(1 - saving)
    zb = _z(power)

    def ok(n):
        return delta * math.sqrt(n) / sigma - t_quantile(1 - alpha / 2, n - 1) >= zb
    # the normal approximation is a lower bound (t critical value >= z), so step up from it: a few t_quantile calls,
    # not one per n (a linear scan to the cap took ~9 s for sigma 5, saving 1%)
    n = max(2, math.ceil(((_z(1 - alpha / 2) + zb) * sigma / delta) ** 2))
    if n > cap:
        return None
    while not ok(n):
        n += 1
        if n > cap:
            return None
    while n > 2 and ok(n - 1):  # float edge: never report more than the smallest n that passes
        n -= 1
    return n


def detectable_saving(sigma, n, alpha=0.05, power=0.8):
    """The smallest saving (fraction) n pairs detect with the given power; inverse of pairs_needed."""
    if n < 2 or sigma <= 0:
        return None
    delta = (t_quantile(1 - alpha / 2, n - 1) + _z(power)) * sigma / math.sqrt(n)
    return 1 - math.exp(-delta)


def _z(p):
    if p in Z:
        return Z[p]
    lo, hi = -10.0, 10.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if 0.5 * math.erfc(-mid / math.sqrt(2)) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---- verdicts ------------------------------------------------------------------------------------------------------------

def verdict(iv, threshold=0.0, unknown=0):
    """saves / costs more / no detectable difference from a ratio interval; `threshold` is the smallest saving that
    counts (0.10 = the interval must lie below 0.90). With `unknown` pairs that have no ratio it is inconclusive: the interval
    describes the others. No limit for them would do, because one ratio nearer to the rest can narrow a t interval."""
    if iv is None:
        return 'too little data'
    if unknown:
        return 'inconclusive'
    if iv.get('degenerate'):  # every pair has the same ratio: a zero-width interval says nothing about uncertainty
        return 'no variation'
    lo, hi = iv['interval']
    if hi < 1 - threshold:
        return 'saves'
    if lo > 1:
        return 'costs more'
    return 'no detectable difference'


def priced(c, weights):
    """Weighted units of a token 4-vector `c` (eval cost block keys) at one price corner; None when a part is unknown."""
    vals = [c.get(k) for k in COMPONENTS]
    if any(not isinstance(v, (int, float)) for v in vals):
        return None
    inp, cr, cw, out = vals
    # input_tokens is the whole prompt; the uncached part is what is left after reads and writes (diagnose.weighted)
    return (weights['uncached'] * max(inp - cr - cw, 0) + weights['cache_read'] * cr + weights['cache_write'] * cw
            + weights['output'] * out)


def corner_robustness(pairs4, level=0.95, threshold=0.0):
    """Re-run the paired analysis at every price corner. pairs4 = [(base 4-vector, arm 4-vector)].
    Returns per-corner verdicts and `robust`: the verdict when it is the same at every corner, else 'depends on price'."""
    rows = []
    for w in CORNERS:
        costs = [(priced(b, w), priced(a, w)) for b, a in pairs4]
        d = log_ratios(costs)
        iv = ratio_interval(d, level)
        rows.append(dict(weights=w, n=len(d), ratio=None if iv is None else round(iv['ratio'], 4),
                         interval=None if iv is None else [round(x, 4) for x in iv['interval']],
                         verdict=verdict(iv, threshold, left_out(costs))))
    vs = {r['verdict'] for r in rows}
    return dict(corners=rows, robust=vs.pop() if len(vs) == 1 else 'depends on price')
