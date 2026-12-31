"""How many tasks and runs show that an arm is no worse, cheaper, or both? Offline and seeded, 0 model calls.

For the experiments of issues #144, #145 and #146. docs/experiment-design.md had the size for cost only.

MEASURED (read from committed reports, nothing re-run)
  batching_pilot.json          6 tasks x 2 arms x 3 runs: how much ln(cost) varies between runs of one task, and between
                               tasks in how the arm changes it, each with a 95% range
  cce-pilot-reanalysis.json    4 real tasks, one run per arm: the spread of ln(cost ratio)
Neither pilot measured a usable rate of pass/fail disagreement, so the pass rates below are ASSUMED and varied.

SIMULATED
  Task i passes with chance p_i ~ Beta(mean p, correlation rho); its runs are independent given p_i. rho near 1: a task
  nearly always passes or nearly always fails. Two runs of the same setup then disagree with chance 2p(1-p)(1-rho).
  The arm at the margin (true pass rate exactly `margin` lower, so every "no worse" is a false claim):
    uniform  every task a little less reliable     halved  some tasks half as reliable
    broken   a few tasks always fail
    suite_broken, suite_uniform   the same, but the loss in the tasks at hand is exactly the margin: the claim is about these
             tasks only, not about tasks like them
  The arm with no harm: `same` (equal p_i), `swapped` (one task in ten gets a new p_i), `minus2` (2 points worse).
  Cost of a run: exp(task + ln(ratio) + task-by-arm + run noise), as in paired_intervals.py.

RULES for "no worse within the margin", all at 2.5% one-sided (a 95% interval)
  code     what compress-experiment applied before it took `guarded`: the lower of its task bootstrap and its attempt-level
           Newcombe interval, with at least 10 tasks and 30 pairs. Still the report's `interval95`; calls those functions
  plain_t  Student-t interval on the per-task difference in pass rate
  added_t  the same interval with one imaginary task added in which the arm loses everything, and at least
           ln(0.025) / ln(1 - margin) tasks. Exact worst case 4.6% at 5 points, when tasks are lost and none is gained
  guarded  added_t, and the exact binomial bound on the share of tasks lost is within the margin too. Gains cancel
           losses, except the largest gain. compress-experiment applies this one
RULE for "cheaper": the shipped one (paired t interval below 1 and additive bootstrap below 0), without price corners.
"Saving" is the typical (geometric-mean) one. If the arm changes some tasks more than others, the total falls by less.

Run: python benchmarks/noninferiority_power.py [--out benchmarks/reports/noninferiority-power.json]
"""

import argparse
import json
import math
import multiprocessing
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tokenscope import compressexp, paired  # noqa: E402

ALPHA, POWER, SIGMA_TASK = 0.025, 0.8, 0.35
MARGINS = (0.05, 0.10, 0.15)
EXACT_MARGINS, EXACT_TO = (0.05, 0.08, 0.10, 0.15, 0.20, 0.30), 400
SCENARIOS = {'steady': (0.90, 0.7), 'middle': (0.85, 0.5), 'noisy': (0.80, 0.2)}  # (pass rate, rho), assumed
NULLS, SUITE = ('uniform', 'halved', 'broken'), ('suite_broken', 'suite_uniform')
SIZES = (24, 30, 36, 40, 46, 50, 56, 60, 66, 72, 76, 86, 90, 102, 114, 120, 130, 144, 156, 180, 210, 234, 266, 292, 340, 394)
GAINS = (0.0, 0.001, 0.002, 0.003, 0.005, 0.01, 0.02, 0.05)  # share of tasks only the arm passes, for the exact rates
_t = {}


def tq(df, alpha=ALPHA):
    if (df, alpha) not in _t:
        _t[df, alpha] = paired.t_quantile(1 - alpha, df)
    return _t[df, alpha]


# ---- what the pilots measured ------------------------------------------------------------------------------------------

def chi2_quantile(p, df):
    """Inverse chi-square CDF: series for the regularised lower incomplete gamma, then bisection."""
    def cdf(x):
        a, x = df / 2, x / 2
        term = total = 1 / a
        n = a
        while term > total * 1e-15:
            n += 1
            term *= x / n
            total += term
        return total * math.exp(-x + a * math.log(x) - math.lgamma(a))
    lo, hi = 1e-12, 10.0 * df + 50
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if cdf(mid) < p else (lo, mid)
    return (lo + hi) / 2


def sd_range(sd, df):
    """95% range of a standard deviation estimated with df degrees of freedom (normal noise)."""
    return [round(sd * math.sqrt(df / chi2_quantile(q, df)), 4) for q in (0.975, 0.025)]


def upper80(sd, df):
    """The value the true standard deviation stays below with 80% confidence: a cautious planning figure."""
    return round(sd * math.sqrt(df / chi2_quantile(0.2, df)), 4)


def mean(xs):
    return sum(xs) / len(xs)


def measured(pilot, cce):
    cells = {}
    for a in pilot['attempts']:
        cells.setdefault((a['task'], a['arm']), []).append(a)
    tasks = sorted({t for t, _ in cells})
    logs = {k: [math.log(a['weighted']) for a in v] for k, v in cells.items()}
    ss = {k: sum((x - mean(v)) ** 2 for x in v) for k, v in logs.items()}
    runs, df_run = len(next(iter(logs.values()))), sum(len(v) - 1 for v in logs.values())
    run_var = sum(ss.values()) / df_run
    gap = [mean(logs[t, 'batch']) - mean(logs[t, 'baseline']) for t in tasks]
    gap_var = sum((g - mean(gap)) ** 2 for g in gap) / (len(gap) - 1)
    ratio = [math.log(sum(a['weighted'] for a in cells[t, 'batch']) / sum(a['weighted'] for a in cells[t, 'baseline'])) for t in tasks]
    sd = paired.ratio_interval(ratio)['sd_log_ratio']
    attempts = pilot['attempts']
    c = cce['comparisons'][0]
    sd1, n1 = c['cost_ratio']['sd_log_ratio'], len(c['tasks'])
    return dict(
        batching_pilot=dict(
            tasks=len(tasks), runs_per_arm=runs, run_sd=round(math.sqrt(run_var), 4), run_sd_range95=sd_range(math.sqrt(run_var), df_run),
            run_sd_by_arm={arm: round(math.sqrt(sum(ss[t, arm] for t in tasks) / (len(tasks) * (runs - 1))), 4) for arm in ('baseline', 'batch')},
            task_by_arm_sd=round(math.sqrt(max(0.0, gap_var - 2 * run_var / runs)), 4),
            sd_log_ratio=round(sd, 4), sd_log_ratio_range95=sd_range(sd, len(tasks) - 1), sd_log_ratio_upper80=upper80(sd, len(tasks) - 1),
            passed=sum(a['passed'] for a in attempts), attempts=len(attempts), discordant_pairs=0 if all(a['passed'] for a in attempts) else None,
            tasks_with_a_block_in_one_arm_only=sum(any(a['guard_blocks'] for a in cells[t, 'batch']) != any(a['guard_blocks'] for a in cells[t, 'baseline']) for t in tasks),
            mean_per_attempt={k: round(mean([a[k] for a in attempts]), 1) for k in
                              ('calls', 'input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens', 'weighted', 'wall_s')}),
        cce_pilot=dict(comparison='off -> on; the on arm never used CCE, so both arms were the same setup', tasks=n1, runs_per_arm=1,
                       sd_log_ratio=sd1, sd_log_ratio_range95=sd_range(sd1, n1 - 1), sd_log_ratio_upper80=upper80(sd1, n1 - 1),
                       discordant_pairs=c['quality']['arm_only'] + c['quality']['base_only'], pairs=n1))


def spreads(m):
    """Cost noise used for planning: (task-by-arm sd, run sd). The CCE spread cannot be split with one run per arm, so it is
    read both ways: all of it is run noise (more runs help), or all of it is the arm changing tasks differently."""
    b, c = m['batching_pilot'], m['cce_pilot']
    return {'batching pilot': (b['task_by_arm_sd'], b['run_sd']), 'cce, run noise': (0.0, round(c['sd_log_ratio'] / math.sqrt(2), 4)),
            'cce, task by arm': (c['sd_log_ratio'], 0.0), 'cce upper 80%, task by arm': (c['sd_log_ratio_upper80'], 0.0)}


# ---- pass/fail ---------------------------------------------------------------------------------------------------------

def disagreement(p, rho):
    return 2 * p * (1 - p) * (1 - rho)


def draw(rng, tasks, runs, p, rho, shape, margin=0.0):
    """Per task (both pass, arm only, base only, neither) over its paired runs."""
    k = (1 - rho) / rho
    base = [rng.betavariate(p * k, (1 - p) * k) for _ in range(tasks)]
    if shape == 'suite_uniform':
        arm = [x * max(0.0, 1 - margin / mean(base)) for x in base]
    elif shape == 'suite_broken':  # break tasks in random order until exactly the margin is gone; the last one partly
        left, arm = margin * tasks, list(base)
        for i in rng.sample(range(tasks), tasks):
            cut = min(arm[i], left)
            arm[i] -= cut
            left -= cut
    else:
        arm = [x * (1 - margin / p) if shape == 'uniform' else x * (1 - 0.02 / p) if shape == 'minus2'
               else (0.0 if rng.random() < margin / p else x) if shape == 'broken'
               else (x / 2 if rng.random() < 2 * margin / p else x) if shape == 'halved'
               else (rng.betavariate(p * k, (1 - p) * k) if rng.random() < 0.1 else x) if shape == 'swapped' else x for x in base]
    out = []
    for x, y in zip(base, arm):
        c = [0, 0, 0, 0]
        for _ in range(runs):
            c[(0 if rng.random() < y else 2) if rng.random() < x else (1 if rng.random() < y else 3)] += 1
        out.append(c)
    return out


def least_tasks(margin, alpha=ALPHA):
    """Below this many tasks, a harm that breaks a share `margin` of tasks escapes a sample with a chance above alpha."""
    return math.ceil(math.log(alpha) / math.log(1 - margin))


def bound_t(d, alpha=ALPHA):
    n, m = len(d), mean(d)
    return m - tq(n - 1, alpha) * math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n)


def net_lost(d):
    """Tasks lost, less the tasks gained, the largest gain left out."""
    return max(0.0, -sum(x for x in d if x < 0) - sum(sorted(x for x in d if x > 0)[:-1]))


def bound_guarded(d, alpha=ALPHA):
    return min(bound_t([*d, -1.0], alpha), -paired.share_upper(net_lost(d), len(d), 1 - alpha))


def added_t(d, margin, alpha=ALPHA):
    return len(d) >= least_tasks(margin, alpha) and bound_t([*d, -1.0], alpha) >= -margin


def guarded(d, margin, alpha=ALPHA):
    """bound_guarded(d) >= -margin, without the search for the bound"""
    k = net_lost(d)
    return added_t(d, margin, alpha) and k < len(d) and paired._ibeta(len(d) - k, k + 1, 1 - margin) <= alpha


def code_rule(cells, margin, seed, boot):
    """The `code` rule on these counts: compressexp._compare's hull, tested against its `interval95`. The bootstrap runs only
    where the other half of the hull passes: the hull is the lower of the two."""
    n = sum(map(sum, cells))
    if len(cells) < compressexp.MIN_TASKS or n < compressexp.MIN_PAIRS:
        return False
    if compressexp._newcombe_paired(*map(sum, zip(*cells)))[0] < -margin:
        return False
    return compressexp._boot([(c[1] - c[2], sum(c)) for c in cells], seed, boot)[0] >= -margin


def code_bound(cells, seed, boot):
    """The lower end of the report's `interval95`."""
    return min(compressexp._newcombe_paired(*map(sum, zip(*cells)))[0], compressexp._boot([(c[1] - c[2], sum(c)) for c in cells], seed, boot)[0])


def quality(job):
    """Share of simulated experiments in which each rule says "no worse within the margin"."""
    tasks, runs, p, rho, shape, margin, reps, boot, seed, rules = job
    key = f'{seed}:{tasks}:{runs}:{p}:{rho}:{shape}:{margin}'
    rng, hits = random.Random(key), dict.fromkeys(rules, 0)
    for i in range(reps):
        cells = draw(rng, tasks, runs, p, rho, shape, margin)
        d = [(c[1] - c[2]) / runs for c in cells]
        for r in rules:
            hits[r] += (guarded(d, margin) if r == 'guarded' else guarded(d, margin, 0.05) if r == 'guarded_5pct'
                        else bound_t(d) >= -margin if r == 'plain_t' else code_rule(cells, margin, f'{key}:{i}', boot))
    return dict(tasks=tasks, runs=runs, pass_rate=p, rho=rho, shape=shape, margin=margin, **{r: round(h / reps, 4) for r, h in hits.items()})


def binomial_below(k, n, p):
    """P(X <= k)"""
    return sum(math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p) + (n - i) * math.log1p(-p))
               for i in range(k + 1))


def exact_false_claims(margin, tasks, runs, rule, boot=400):
    """No simulation of runs: tasks always pass, and the arm always fails a share `margin` of all possible tasks. The number of
    broken tasks in the sample is binomial, and each count gives one verdict (the code rule's bootstrap is seeded)."""
    k = -1
    while k + 1 <= tasks:
        broken = k + 1
        ok = ((guarded if rule == 'guarded' else added_t)([-1.0] * broken + [0.0] * (tasks - broken), margin) if rule != 'code' else
              code_rule([[0, 0, runs, 0]] * broken + [[runs, 0, 0, 0]] * (tasks - broken), margin, 0, boot))
        if not ok:
            break
        k = broken
    return binomial_below(k, tasks, margin) if k >= 0 else 0.0


def lost_allowed(margin, tasks, rule, most_gained):
    """For 0, 1, 2 ... tasks gained: the most tasks that can be lost while `rule` still says "no worse" (-1: not even none)."""
    out, k = [], -1
    for up in range(most_gained + 1):
        while k + 1 + up <= tasks and rule([-1.0] * (k + 1) + [1.0] * up + [0.0] * (tasks - k - 1 - up), margin):
            k += 1
        out.append(k)
    return out


def exact_with_gains(margin, tasks, rule, gains):
    """The highest false-claim rate over `gains`: a share g of all possible tasks passes only under the arm, a share margin + g
    only under the baseline, and every other task gives the same result twice."""
    allowed, worst = lost_allowed(margin, tasks, rule, math.ceil(tasks * max(gains) + 6 * math.sqrt(tasks * max(gains)))), 0.0
    for g in gains:
        rate = 0.0
        for up, k in enumerate(allowed):
            p_up = math.comb(tasks, up) * g ** up * (1 - g) ** (tasks - up)
            if k >= 0 and p_up > 1e-12:
                rate += p_up * (1.0 if k >= tasks - up else binomial_below(k, tasks - up, (margin + g) / (1 - g)))
        worst = max(worst, rate)
    return worst


def _exact(job):
    margin, sizes = job
    return {name: max((dict(rate=round(exact_with_gains(margin, t, rule, GAINS), 5), tasks=t) for t in sizes), key=lambda r: r['rate'])
            for name, rule in (('guarded', guarded), ('added_t', added_t))}


# ---- cost and both -----------------------------------------------------------------------------------------------------

def joint(job):
    """Shares for "no worse" (guarded, and the code rule), "cheaper" and both at once, from the same simulated runs."""
    tasks, runs, scenario, spread, (task_arm, run_sd), saving, margins, reps, boot, seed, fail_shift = job
    p, rho = SCENARIOS[scenario]
    key = f'{seed}:{tasks}:{runs}:{scenario}:{spread}:{saving}:{fail_shift}'
    rng, shift, cheap = random.Random(key), math.log(1 - saving), 0
    ok, both, shipped = ({m: 0 for m in margins} for _ in range(3))
    for i in range(reps):
        cells, d, units = draw(rng, tasks, runs, p, rho, 'same'), [], []
        for c in cells:
            size = rng.gauss(0, SIGMA_TASK)
            here = size + shift + rng.gauss(0, task_arm)
            failed = (c[1] + c[3], c[2] + c[3])  # runs that failed: base, arm
            b, a = (sum(math.exp(at + rng.gauss(0, run_sd) + (fail_shift if r < failed[j] else 0)) for r in range(runs))
                    for j, at in enumerate((size, here)))
            d.append(math.log(a / b))
            units.append((a - b, runs))
        # upper end of paired.ratio_interval (the quantile is kept: it is the slow part)
        saves = -bound_t([-x for x in d]) < 0 and compressexp._boot(units, f'{key}:{i}:c', boot)[1] < 0
        cheap += saves
        q = [(c[1] - c[2]) / runs for c in cells]
        low = code_bound(cells, f'{key}:{i}:q', boot) if saves else None
        for m in margins:
            g = guarded(q, m)
            ok[m] += g
            both[m] += g and saves
            shipped[m] += saves and low >= -m
    return dict(tasks=tasks, runs=runs, agent_runs=2 * tasks * runs, scenario=scenario, spread=spread, saving=saving, fail_shift=fail_shift,
                cheaper=round(cheap / reps, 4),
                **{name: {str(m): round(x[m] / reps, 4) for m in margins} for name, x in (('no_worse', ok), ('both', both), ('both_code_rule', shipped))})


def early_stop(tasks, margin, reps, seed):
    """How often one look after the first run of every task stops for harm: the arm has passed at least margin x tasks fewer."""
    limit, (p, rho), out = math.ceil(margin * tasks - 1e-9), SCENARIOS['middle'], {}
    for name, shape in (('no harm', 'same'), ('loss at the margin, every task', 'uniform'), ('loss at the margin, a few tasks', 'broken')):
        rng = random.Random(f'{seed}:stop:{shape}')
        out[name] = round(mean([sum(c[2] - c[1] for c in draw(rng, tasks, 1, p, rho, shape, margin)) >= limit for _ in range(reps)]), 4)
    return dict(tasks=tasks, margin=margin, scenario='middle', stop_at_net_losses=limit, stopped=out)


# ---- report ------------------------------------------------------------------------------------------------------------

def smallest(sizes, power_at):
    """The first size whose power reaches POWER (power rises with size: bisection), with that power; None above the last."""
    lo, hi, got = 0, len(sizes), None
    while lo < hi:
        mid = (lo + hi) // 2
        x = power_at(sizes[mid])
        lo, hi, got = (mid + 1, hi, got) if x < POWER else (lo, mid, x)
    return (sizes[lo], got) if lo < len(sizes) else (None, None)


def sizes_for(margin):
    return [n for n in SIZES if n >= least_tasks(margin) and exact_false_claims(margin, n, 1, 'guarded') <= ALPHA + 5e-4]


def _size(job):
    p, rho, runs, margin, rule, shape, reps, seed = job
    n, x = smallest([n for n in SIZES if n >= least_tasks(margin, 0.05)] if rule == 'guarded_5pct' else sizes_for(margin), lambda t: quality((t, runs, p, rho, shape, margin, reps, 0, seed, (rule,)))[rule])
    return dict(pass_rate=p, rho=rho, disagreement=round(disagreement(p, rho), 4), runs=runs, margin=margin, rule=rule, shape=shape,
                tasks=n, agent_runs=None if n is None else 2 * n * runs, power=x)


def build(reps, boot, seed, workers, quick=False):
    m = measured(*(json.loads((ROOT / 'benchmarks/reports' / f).read_text(encoding='utf-8'))
                   for f in ('batching_pilot.json', 'cce-pilot-reanalysis.json')))
    sp = spreads(m)
    rules = ('code', 'plain_t', 'guarded')
    pick = lambda full, few: few if quick else full
    checks = [(t, r, p, rho, s, mg, reps, boot, seed, rules) for mg in MARGINS for t in pick((24, 40, 80, 160), (40, 80)) if t >= least_tasks(mg)
              for r in pick((1, 2, 4), (2,)) for p, rho in pick([*SCENARIOS.values(), (0.95, 0.7)], [(0.9, 0.7)]) for s in NULLS]
    fixed = [(t, r, *SCENARIOS[s], shape, mg, reps // 2, boot, seed, ('code',)) for mg in (0.10, 0.15) for t in pick((20, 30, 40, 60), (30,))
             for r in pick((2, 4, 6), (4,)) for s in pick(tuple(SCENARIOS), ('steady',)) for shape in (*SUITE, 'same')]
    few = max(reps // 4, 50)
    sizes = [(p, rho, r, mg, 'guarded', 'same', few, seed) for p in pick((0.7, 0.8, 0.9, 0.95), (0.9,)) for rho in pick((0.2, 0.5, 0.8), (0.8,))
             for mg in MARGINS for r in pick((1, 2, 4), (2,))]
    sizes += [(*SCENARIOS[s], 2, mg, rule, shape, few, seed) for s in pick(tuple(SCENARIOS), ()) for mg in MARGINS
              for rule, shape in (('guarded', 'same'), ('guarded_5pct', 'same'), ('guarded', 'swapped'), ('guarded', 'minus2'))
              if (rule, shape, SCENARIOS[s]) != ('guarded', 'same', (0.8, 0.2))]  # that one is in the grid above
    main_case = 'cce, task by arm'
    plans = [(t, 2, s, k, 0.2) for t in (40, 50, 60, 72, 86, 102, 120) for s in SCENARIOS for k in sp]
    plans += [(t, 2, 'middle', k, sv) for t in (40, 60, 86, 120, 200) for k in ('cce, run noise', main_case) for sv in (0.1, 0.3)]
    plans += [(t, r, s, k, 0.2) for t in (20, 30, 40) for r in (4, 6) for s in SCENARIOS for k in ('cce, run noise', main_case)]
    joints = [(t, r, s, k, sp[k], sv, MARGINS, few, boot, seed, 0.0) for t, r, s, k, sv in pick(plans, [(60, 2, 'steady', main_case, 0.2)])]
    # and failed runs that cost about half as much again
    joints += [(t, 2, 'middle', main_case, sp[main_case], 0.2, MARGINS, few, boot, seed, 0.4) for t in pick((72, 86, 102), ())]
    # every size, split into eight so that no job is much longer than the others
    exact_jobs = [(mg, range(least_tasks(mg) + i, 101 if quick else EXACT_TO + 1, 8)) for mg in EXACT_MARGINS for i in range(8) if least_tasks(mg) + i <= (100 if quick else EXACT_TO)]
    if workers > 1:  # fork: nothing but this module is needed, and it works where helper sockets are not allowed
        kind = 'fork' if 'fork' in multiprocessing.get_all_start_methods() else None
        with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context(kind)) as pool:
            # the slowest first, so no long job is left for the end
            results = [pool.map(f, sorted(x, key=lambda j: str(j[0]).zfill(4), reverse=True)) for f, x in ((joint, joints), (_size, sizes), (quality, checks), (quality, fixed))]
            exact_rows = pool.map(_exact, exact_jobs)
            joints, sizes, checks, fixed = (list(r) for r in results)
            exact_rows = list(exact_rows)
    else:
        joints, sizes, checks, fixed = ([f(x) for x in xs] for f, xs in ((joint, joints), (_size, sizes), (quality, checks), (quality, fixed)))
        exact_rows = [_exact(x) for x in exact_jobs]
    worst_exact = {str(mg): {rule: max((r[rule] for (m2, _), r in zip(exact_jobs, exact_rows) if m2 == mg), key=lambda r: r['rate']) for rule in ('guarded', 'added_t')}
                   for mg in EXACT_MARGINS}
    order = lambda r: json.dumps([r.get(k) for k in ('margin', 'scenario', 'spread', 'saving', 'pass_rate', 'rho', 'rule', 'shape', 'runs')]) + str(r['tasks']).zfill(4)
    checks, fixed, sizes, joints = (sorted(x, key=order) for x in (checks, fixed, sizes, joints))
    worst = {}
    for rule in rules:
        top = max(checks, key=lambda r: r[rule])
        worst[rule] = dict(rate=top[rule], share_of_cells_above_3_5pct=round(mean([r[rule] > 0.035 for r in checks]), 3),
                           at={k: top[k] for k in ('tasks', 'runs', 'pass_rate', 'rho', 'shape', 'margin')})
    top = max((r for r in fixed if r['shape'] != 'same'), key=lambda r: r['code'])
    worst['code, claim about these tasks only'] = dict(rate=top['code'], at={k: top[k] for k in ('tasks', 'runs', 'pass_rate', 'rho', 'shape', 'margin')})
    exact = dict(
        note='code_rule: tasks always pass and the arm always fails a share `margin` of all possible tasks. worst_with_gains: the highest rate over '
             f'every task count up to {EXACT_TO}, one run per task, when besides that a share g of tasks is lost and as many gained, g in {GAINS}',
        worst_with_gains=worst_exact,
        code_rule=[dict(margin=mg, tasks=t, runs=r, rate=round(exact_false_claims(mg, t, r, 'code'), 4))
                   for mg, t, r in ((0.05, 10, 8), (0.05, 18, 5), (0.05, 40, 2), (0.10, 10, 4), (0.10, 18, 2), (0.10, 36, 2), (0.15, 10, 3))])
    return dict(benchmark='noninferiority_power', model_calls=0, seed=seed, reps=reps, boot=boot, alpha_one_sided=ALPHA, power_target=POWER,
                scenarios={k: dict(pass_rate=p, rho=r, disagreement=round(disagreement(p, r), 4)) for k, (p, r) in SCENARIOS.items()},
                least_tasks={str(mg): dict(at_2_5pct=least_tasks(mg), at_5pct=least_tasks(mg, 0.05), planned_sizes=sizes_for(mg)) for mg in MARGINS},
                measured=m, planning_spreads={k: dict(task_by_arm_sd=a, run_sd=b) for k, (a, b) in sp.items()},
                cost_only={k: {f'{s:.0%}': {str(r): paired.pairs_needed(math.sqrt(a * a + 2 * b * b / r), s) for r in (1, 2, 4)} for s in (0.1, 0.2, 0.3)}
                           for k, (a, b) in sp.items()},
                false_claims=dict(exact=exact, worst=worst, cells=checks), early_stop=early_stop(86, 0.10, reps, seed), these_tasks_only=fixed, quality_sizes=sizes, joint=joints)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--reps', type=int, default=4000, help='replicates per false-claim cell; a quarter of it per power cell')
    ap.add_argument('--boot', type=int, default=400)
    ap.add_argument('--seed', type=int, default=20261230)
    ap.add_argument('--workers', type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument('--quick', action='store_true', help='a few cells only, to check that the script runs')
    ap.add_argument('--out')
    a = ap.parse_args()
    t0 = time.time()
    rep = build(a.reps, a.boot, a.seed, a.workers, a.quick)
    if a.out:  # one row per line, so a later run can be compared
        text = json.dumps({k: v for k, v in rep.items() if k not in ('false_claims', 'these_tasks_only', 'quality_sizes', 'joint')}, indent=1)[:-2]
        rows = lambda v: '[\n  ' + ',\n  '.join(map(json.dumps, v)) + '\n ]'
        fc = rep['false_claims']
        text += (f',\n "false_claims": {{\n "exact": {json.dumps(fc["exact"])},\n "worst": {json.dumps(fc["worst"])},\n "cells": {rows(fc["cells"])}}},'
                 + ''.join(f'\n "{k}": {rows(rep[k])}' + (',' if k != 'joint' else '\n}\n') for k in ('these_tasks_only', 'quality_sizes', 'joint')))
        Path(a.out).write_text(text, encoding='utf-8')
    print(json.dumps(dict(measured=rep['measured'], worst=rep['false_claims']['worst'], exact=rep['false_claims']['exact'], cost_only=rep['cost_only'],
                          seconds=round(time.time() - t0, 1)), indent=1))


if __name__ == '__main__':
    main()
