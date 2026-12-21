"""Which interval should a paired agent-cost experiment use? A seeded simulation, 0 model calls.

Model (calibrated to the 2026-12 CCE pilot): task base cost ~ lognormal (median 170k weighted units, σ_task 0.35); each
run's cost = base · ratio_arm · exp(u), u iid per run with σ_run = 0.32/√2, so σ of a pair's ln(cost ratio) is 0.32.
Symmetric noise shapes (both arms draw iid noise, so each pair's log ratio is symmetric by construction): normal,
heavy-tailed (Student t3 scaled to the same σ) and right-skewed (90% N(0, s), 10% N(+2s, 2s), recentred and rescaled).
Asymmetric shapes, where the treatment changes the noise and the log ratio is skewed:
  arm_loops  the arm's runs sometimes go long (15%: + Exp(mean 0.8) in log cost, e.g. an extra tool loop), recentred
             so the typical (geometric-mean) ratio is still 1; base noise normal
  arm_task   a task-by-arm effect N(0, 0.2) on the arm (it helps some tasks and hurts others) plus 1.5x the run noise
Under the null the typical ratio is 1. For the asymmetric shapes the additive (mean-cost) ratio is not 1: it is
computed in closed form and each method's coverage is reported against its own target.

Methods compared, each giving a 95% interval and the decision "saves" when the interval lies wholly below no-change:
  add_boot  percentile bootstrap of the additive mean cost difference, resampling pairs (what compress-experiment
            reports today), relative to the base mean
  log_boot  percentile bootstrap of the mean ln ratio
  log_t     Student-t interval of the mean ln ratio (tokenscope.paired.ratio_interval)
  signflip  exact sign-flip test on ln ratios, p < 0.05 (a test, no interval: coverage not reported)

  combined  the recommendation rule: add_boot AND log_t must both say 'saves'

Reported per (noise, n): coverage of each interval for its own target under the null, the two-sided false
'saves'/'costs more' rate under the null, and 'saves' rate when the typical ratio is truly 0.8. Every row carries
`true_total_ratio`, the true mean-cost ratio of arm to base. For the symmetric shapes it equals the typical ratio. For
arm_loops and arm_task it does not: at typical ratio 0.8 the arm_loops total is 1.135 times the base (it rises), so
there every 'saves' from add_boot or combined is a false claim about the total, and a 'costs more' from add_boot at
typical ratio 1.0 is true. Read the fractions with that column in hand.

Run: uv run python benchmarks/paired_intervals.py [--reps 2000] [--out benchmarks/reports/paired-intervals.json]
"""

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tokenscope import paired  # noqa: E402

SIGMA_PAIR, SIGMA_TASK, MEDIAN = 0.32, 0.35, 170_000.0


def noise(kind, rng, s):
    if kind == 'normal':
        return rng.gauss(0, s)
    if kind == 't3':  # Student t with 3 df has variance 3; scale to sd s
        z = rng.gauss(0, 1)
        chi = sum(rng.gauss(0, 1) ** 2 for _ in range(3))
        return s * (z / math.sqrt(chi / 3)) / math.sqrt(3)
    # skew: mixture 0.9 N(0,1) + 0.1 N(2,2); mean 0.2, variance 0.9 + 0.1*4 + 0.09*... computed exactly below
    x = rng.gauss(0, 1) if rng.random() < 0.9 else rng.gauss(2, 2)
    mean, var = 0.2, 0.9 * 1 + 0.1 * (4 + 4) - 0.2 ** 2
    return s * (x - mean) / math.sqrt(var)


LOOP_P, LOOP_MEAN, TASK_ARM = 0.15, 0.8, 0.2
SYMMETRIC, ASYMMETRIC = ('normal', 't3', 'skew'), ('arm_loops', 'arm_task')


def arm_noise(kind, rng, s):
    """(base, arm) log noise for one pair; the arm part has mean 0 so the typical ratio is the nominal one."""
    if kind in SYMMETRIC:
        return noise(kind, rng, s), noise(kind, rng, s)
    if kind == 'arm_loops':
        extra = rng.expovariate(1 / LOOP_MEAN) if rng.random() < LOOP_P else 0.0
        return rng.gauss(0, s), rng.gauss(0, s) + extra - LOOP_P * LOOP_MEAN
    return rng.gauss(0, s), rng.gauss(0, TASK_ARM) + rng.gauss(0, 1.5 * s)


def draw(kind, n, ratio, rng):
    s = SIGMA_PAIR / math.sqrt(2)
    out = []
    for _ in range(n):
        base = MEDIAN * math.exp(rng.gauss(0, SIGMA_TASK))
        ub, ua = arm_noise(kind, rng, s)
        out.append((base * math.exp(ub), base * ratio * math.exp(ua)))
    return out


def additive_target(kind):
    """Mean-cost ratio E[arm] / E[base] under the null for this noise shape, in closed form (1 for the symmetric
    shapes). A Monte Carlo estimate is unstable for arm_loops: the arm's cost has infinite variance (E[exp(2X)] diverges
    for X ~ Exp(mean 0.8)), so 400k draws gave 1.39-1.61 across seeds against the true 1.419."""
    if kind in SYMMETRIC:
        return 1.0
    s2 = SIGMA_PAIR ** 2 / 2
    if kind == 'arm_loops':
        rate = 1 / LOOP_MEAN
        assert rate > 1, 'E[exp(X)] diverges for X ~ Exp(mean >= 1): the mean ratio is infinite'
        return math.exp(-LOOP_P * LOOP_MEAN) * (1 - LOOP_P + LOOP_P * rate / (rate - 1))
    return math.exp(0.5 * (TASK_ARM ** 2 + (1.5 ** 2 - 1) * s2))


def pct(vals, q):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, max(0, int(q * len(vals))))]


def add_boot(pairs, rng, b):
    n = len(pairs)
    stats = []
    for _ in range(b):
        s = [pairs[rng.randrange(n)] for _ in range(n)]
        base = sum(x for x, _ in s) / n
        stats.append(sum(y - x for x, y in s) / n / base)
    return 1 + pct(stats, 0.025), 1 + pct(stats, 0.975)


def log_boot(d, rng, b):
    n = len(d)
    stats = [sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(b)]
    return math.exp(pct(stats, 0.025)), math.exp(pct(stats, 0.975))


def decide(lo, hi):
    return 'saves' if hi < 1 else 'costs more' if lo > 1 else 'none'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--reps', type=int, default=2000)
    ap.add_argument('--boot', type=int, default=500)
    ap.add_argument('--ns', default='4,6,8,12,20,30')
    ap.add_argument('--kinds', default=','.join(SYMMETRIC + ASYMMETRIC))
    ap.add_argument('--seed', type=int, default=20261221)
    ap.add_argument('--out')
    a = ap.parse_args()
    t0 = time.time()
    rows = []
    targets = {}
    for kind in a.kinds.split(','):
        targets[kind] = round(additive_target(kind), 4)
        for n in map(int, a.ns.split(',')):
            for ratio in (1.0, 0.8):
                rng = random.Random(f'{a.seed}:{kind}:{n}:{ratio}')
                hit = {m: 0 for m in ('add_boot', 'log_boot', 'log_t')}
                claim = {m: 0 for m in ('add_boot', 'log_boot', 'log_t', 'signflip', 'combined')}
                saves = dict(claim)
                for _ in range(a.reps):
                    pairs = draw(kind, n, ratio, rng)
                    d = paired.log_ratios(pairs)
                    ivs = dict(add_boot=add_boot(pairs, rng, a.boot), log_boot=log_boot(d, rng, a.boot),
                               log_t=tuple(paired.ratio_interval(d)['interval']))
                    verdicts = {}
                    for m, (lo, hi) in ivs.items():
                        hit[m] += lo <= (targets[kind] * ratio if m == 'add_boot' else ratio) <= hi
                        v = verdicts[m] = decide(lo, hi)
                        claim[m] += v != 'none'
                        saves[m] += v == 'saves'
                    both = verdicts['add_boot'] == verdicts['log_t'] == 'saves'
                    claim['combined'] += both
                    saves['combined'] += both
                    p = paired.signflip_p(d, reps=999, seed=rng.random())
                    sf = p < 0.05
                    claim['signflip'] += sf
                    saves['signflip'] += sf and sum(d) < 0
                row = dict(noise=kind, n=n, true_ratio=ratio, reps=a.reps, additive_target=round(targets[kind] * ratio, 4),
                           true_total_ratio=round(targets[kind] * ratio, 4))
                if ratio == 1.0:
                    row['coverage95'] = {m: round(h / a.reps, 4) for m, h in hit.items()}
                    row['false_claim_rate'] = {m: round(c / a.reps, 4) for m, c in claim.items()}
                else:
                    row['power_saves'] = {m: round(c / a.reps, 4) for m, c in saves.items()}
                rows.append(row)
                print(json.dumps(row), flush=True)
    rep = dict(benchmark='paired_intervals', seed=a.seed, reps=a.reps, boot=a.boot, sigma_pair=SIGMA_PAIR, additive_targets=targets,
               sigma_task=SIGMA_TASK, seconds=round(time.time() - t0, 1), python=sys.version.split()[0], rows=rows,
               planned_n=dict((str(s), paired.pairs_needed(SIGMA_PAIR, s)) for s in (0.1, 0.15, 0.2, 0.3)))
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(planned_n=rep['planned_n'], seconds=rep['seconds'])))


if __name__ == '__main__':
    main()
