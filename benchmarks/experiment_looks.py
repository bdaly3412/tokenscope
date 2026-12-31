"""How often does `experiment report` call an unchanged setup `improved`, looked at once and looked at every day? Issue #275.

SIMULATED, offline and seeded, 0 model calls. Nothing changes on the day of the "change": sessions before and after it are drawn from
the same distribution, so every `improved` is false. A world is a ledger with two profiles (the one that was "changed" and a control).
Each day has a number of sessions of 2 to 6 calls whose prompt size is lognormal; one session in eight is compressed, and half of those
rebuild their cache; each session of the changed profile is one task that passes with a fixed chance.

The verdicts are the shipped ones: `tokenscope.experiment.report` runs on every ledger, with cost, quality, cost per accepted task,
rebuilds and control. Looks:
  one_look    the report of day 14 and no other
  no_date     a report on each of days 3 to 14, each judged as if it were the only one: how it worked before the decision date
  dated       reports of an experiment with its decision date on day 14: on each day up to it, and on days 15, 17 and 21
`improved` is the plain verdict, the only one that counts as verified. `improved_any` also counts the limited forms, such as
`improved per recorded call (quality unclear)`.

Also, from the same tests:
  cost_only          claims.cheaper with the 10% threshold on the sessions alone. Without outcomes and a control, the report says
                     `improved per recorded call (quality not checked)` then, unless more compressions were followed by a rebuild
  early_date_choice  on day 1 (within the tenth of the period in which a date may still be set) the user keeps day 14 if it looks cheaper,
                     and takes day 10 if not
  quality_warning    the pass rate "has fallen" (90% interval below 0) on a look before the date
  history            two adjacent periods of 7 whole days, as `history --days 7` compares them, looked at on each of 14 days
  monitor            "no longer holds" said of an improvement that lasts: the true saving stays at 10%, the edge of the claim, or at 20%,
                     looked at once and on each of 28 days
  saving             a true saving of 25%: how often it is found

NOT MODELLED: sessions that resemble each other within a day, work that changes over the weeks, usage that is not reported. The first
two make every interval too narrow, for one look as well.

A report is skipped when cost per call did not fall by 10%: `improved` needs that, so the answer is known. `--check` runs those as well.
Run: python benchmarks/experiment_looks.py [--worlds 300] [--out benchmarks/reports/experiment-looks.json]
"""

import argparse
import json
import math
import multiprocessing
import os
import random
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tokenscope import claims, experiment as ex, outcomes  # noqa: E402

DAY, CHANGE = 86400, 1_800_000_000 // 86400 * 86400
DATE, LAST, FIRST_LOOK = 14, 21, 3
DATED = (*range(1, DATE + 1), 15, 17, LAST)
PASS, SPREAD, BOOT = 0.9, 0.7, 400  # chance that a task passes; sd of ln(prompt) between sessions; resamples per interval (shipped: 2000)
KINDS = ('improved', 'improved_any')


def world(seed, per_day, factor=1.0):
    """(rows, meta, tasks, {profile: [(day, cost, calls, passed)]}). `factor`: what the change does to the size of a prompt."""
    rng, rows, tasks, sessions = random.Random(seed), [], [], dict(changed=[], control=[])

    def add(profile, sid, at, size, read, write, kind='main'):
        rows.append(dict(event_id=f'{sid}.{len(rows)}', profile=profile, kind=kind, session_id=sid, started_at=at, ended_at=at + 5, model='m',
                         aux_task=None if kind == 'main' else 'compression', outcome='success', input_tokens=size, cached_input_tokens=read,
                         cache_write_tokens=write, output_tokens=200))
        return size - read - write + .1 * read + 1.25 * write + 1000
    for profile, out in sessions.items():
        for day in range(-DATE, LAST):
            for i in range(per_day):
                sid, at = f'{profile[:3]}{day}.{i}', CHANGE + (day + (i + rng.random() * .8) / per_day) * DAY
                size = int(rng.lognormvariate(10, SPREAD) * (factor if day >= 0 and profile == 'changed' else 1))
                calls, cost, compressed = rng.randint(2, 6), 0.0, rng.random() < .125
                for k in range(calls):
                    warm = k and not (compressed and k == calls - 1 and rng.random() < .5)
                    if compressed and k == calls - 1:
                        cost += add(profile, sid, at + 20 * k - 10, size // 2, 0, 0, 'auxiliary')
                    read = int(size * .9) if warm else 0
                    cost += add(profile, sid, at + 20 * k, size, read, size - read)
                passed = rng.random() < PASS
                out.append((day, cost, calls, passed))
                if profile == 'changed':
                    tasks.append(dict(outcomes._task(sid, passed, sid=sid), recorded_at=at + 200))
    meta = {r['session_id']: dict(model=None, cwd='/w/a', root=None, parent=None, started=r['started_at'] - 1, profile=None) for r in reversed(rows)}
    return rows, meta, tasks, sessions


def experiment(at, stopped=None):
    """`at`: the day of the decision date, set when the experiment began."""
    return dict(name='e', lever='x', expected=None, profiles=['changed'], note='', started_at=CHANGE, created_at=CHANGE, stopped_at=stopped,
                config_at_start={}, decision=dict(at=CHANGE + at * DAY, set_at=CHANGE, moved=[]))


def units(sessions, a, b, factor=1.0):
    return [(c * factor, c * factor, n) for day, c, n, _ in sessions if a <= day < b]


def fell(dear, cheap, least=0.0):
    """claims.cheaper, without the resampling when the totals already say no."""
    ratio = lambda side: sum(u[1] for u in side) / sum(u[2] for u in side)  # noqa: E731
    return ratio(cheap) <= ratio(dear) * (1 - least) * (1 + 1e-9) and claims.cheaper(dear, cheap, least, reps=BOOT)


def judge(home, rows, meta, tasks, at, now):
    """The verdict on day `now` of the experiment with its decision date on day `at`."""
    return ex.report(experiment(at), rows, meta, {}, home, now=CHANGE + now * DAY, tasks=tasks)['verdict']


def kinds(verdict):
    return {k for k, yes in (('improved', verdict == 'improved'), ('improved_any', verdict.startswith('improved'))) if yes}


def looks(seed, per_day, home, factor=1.0, check=False):
    """{rule: kinds of `improved` it gave} of one world, and whether the dated reports made no claim before the date."""
    rows, meta, tasks, sessions = world(seed, per_day, factor)
    mine, dated, clean = sessions['changed'], set(), True
    total = lambda a, b: sum(u[0] for u in units(mine, a, b)) / sum(u[2] for u in units(mine, a, b))  # noqa: E731
    cheap = {d: total(0, d) <= .9 * total(-d, 0) * (1 + 1e-9) for d in range(1, DATE + 1)}
    found = {d: kinds(judge(home, rows, meta, tasks, d, d)) if check or cheap[d] else set() for d in range(FIRST_LOOK, DATE + 1)}
    assert all(cheap[d] or not x for d, x in found.items()), seed
    for d in DATED:
        if check or cheap[min(d, DATE)]:
            verdict = judge(home, rows, meta, tasks, DATE, d)
            dated |= kinds(verdict)
            clean &= d >= DATE or not verdict.startswith(ex.CLAIMS)
    hit = dict(one_look=found[DATE], no_date=set().union(*found.values()), dated=dated)
    cost = {d: cheap[d] and fell(units(mine, -d, 0), units(mine, 0, d), ex.THRESHOLD) for d in range(1, DATE + 1)}
    hit['cost_only'] = dict(one_look=cost[DATE], no_date=any(cost[d] for d in range(FIRST_LOOK, DATE + 1)),
                            early_date_choice=cost[DATE] if total(0, 1) < total(-1, 0) else cost[10])
    warned = {}
    for d in range(1, DATE + 1):
        (kb, nb), (ka, na) = ((sum(s[3] for s in side), len(side)) for side in ([s for s in mine if -d <= s[0] < 0], [s for s in mine if 0 <= s[0] < d]))
        warned[d] = min(nb, na) >= ex.QUALITY_MIN and ex.pass_rate_diff(kb, nb, ka, na)[2] < 0
    hit['quality_warning'] = dict(one_look=warned[DATE], daily=any(warned.values()))
    return hit, clean


def later(seed, per_day):
    """history and monitor, from the costs of sessions alone. The improvement is kept on day 14, and the control does not move."""
    rng = random.Random(seed + 10 ** 6)
    s = [(day, rng.lognormvariate(10, SPREAD) * n, n, True) for day in range(-DATE, DATE + 28) for _ in range(per_day) for n in [rng.randint(2, 6)]]
    pairs = [[units(s, d - 7, d), units(s, d - 14, d - 7)] for d in range(14)]
    history = [fell(b, a, ex.THRESHOLD) for a, b in pairs]
    out = dict(history=dict(one_look=history[0], daily=any(history)))
    before = units(s, -DATE, 0, 1 - ex.THRESHOLD)
    for saved in (.1, .2):
        lapsed = [fell(units(s, max(DATE, d - DATE), d, 1 - saved), before) for d in range(DATE + 3, DATE + 29)]
        out[f'monitor_{saved:.0%}'] = dict(one_look=lapsed[DATE - 3], daily=any(lapsed))
    return out


def batch(args):
    seeds, per_day, factor, check = args
    was = ex.BOOT, outcomes._interval
    ex.BOOT, outcomes._interval = BOOT, lambda *a, **k: (None, 0)  # the second is shown beside the verdict and decides nothing
    try:
        with tempfile.TemporaryDirectory() as home:
            return [(*looks(s, per_day, home, factor, check), later(s, per_day) if factor == 1 else {}) for s in seeds]
    finally:
        ex.BOOT, outcomes._interval = was


def rate(hits):
    """share, and its 95% Wilson interval."""
    n, k, z = len(hits), sum(map(bool, hits)), 1.96
    mid, half = (k + z * z / 2) / (n + z * z), z * math.sqrt(k * (n - k) / n + z * z / 4) / (n + z * z)
    return dict(share=round(k / n, 4), range95=[round(max(0, mid - half), 4), round(min(1, mid + half), 4)], times=k, of=n)


def run(worlds, per_day=6, seed=275, processes=1, check=False):
    jobs = [(range(seed * 10 ** 7 + i, min(seed * 10 ** 7 + i + 10, seed * 10 ** 7 + worlds)), per_day, 1.0, check) for i in range(0, worlds, 10)]
    some = max(worlds // 8, 1)
    more = [(range(seed * 10 ** 7 + i, min(seed * 10 ** 7 + i + 5, seed * 10 ** 7 + some)), per_day, .75, check) for i in range(0, some, 5)]
    if processes > 1:
        kind = 'fork' if 'fork' in multiprocessing.get_all_start_methods() else None
        with ProcessPoolExecutor(processes, mp_context=multiprocessing.get_context(kind)) as pool:
            done = list(pool.map(batch, jobs + more))
    else:
        done = list(map(batch, jobs + more))
    null, real = ([x for part in ps for x in part] for ps in (done[:len(jobs)], done[len(jobs):]))
    pick = lambda found: {rule: {k: rate([k in h[rule] for h, *_ in found]) for k in KINDS} for rule in ('one_look', 'no_date', 'dated')}  # noqa: E731
    plain = lambda which, get: {k: rate([get(x)[which][k] for x in null]) for k in get(null[0])[which]}  # noqa: E731
    return dict(
        benchmark='experiment_looks', model_calls=0, seed=seed, worlds=worlds, sessions_per_day=per_day, resamples=BOOT, decision_day=DATE,
        pass_rate=PASS, spread_ln_prompt=SPREAD, stated_rate=0.05, no_claim_before_the_date=all(clean for _, clean, _ in null + real),
        dated_is_one_look=all(h['dated'] == h['one_look'] for h, *_ in null + real),
        false_improved=dict(pick(null), cost_only=plain('cost_only', lambda x: x[0])),
        quality_warning=plain('quality_warning', lambda x: x[0]),
        **{k: plain(k, lambda x: x[2]) for k in ('history', 'monitor_10%', 'monitor_20%')},
        saving_of_25_percent=pick(real))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--worlds', type=int, default=300)
    p.add_argument('--sessions', type=int, default=6, help='sessions a day in each profile')
    p.add_argument('--seed', type=int, default=275)
    p.add_argument('--processes', type=int, default=min(8, max(1, (os.cpu_count() or 2) // 2)))
    p.add_argument('--check', action='store_true', help='run also the reports whose answer is known (slower)')
    p.add_argument('--out', type=Path)
    a = p.parse_args(argv)
    began = time.time()
    r = run(a.worlds, a.sessions, a.seed, a.processes, a.check)
    if a.out:
        a.out.write_text(json.dumps(r, indent=1) + '\n', encoding='utf-8')
    show = lambda x: f"{x['share']:6.1%} ({x['range95'][0]:.1%} to {x['range95'][1]:.1%})"  # noqa: E731
    print(f"{a.worlds} worlds without any change, {a.sessions} sessions a day, {time.time() - began:.0f} s. Share with a false answer (95% range):")
    for rule in ('one_look', 'no_date', 'dated'):
        print(f'  whole verdict, {rule:<9}' + ''.join(f'  {k} {show(x)}' for k, x in r['false_improved'][rule].items()))
    for name, part in (('cost only', r['false_improved']['cost_only']), *((k, r[k]) for k in ('quality_warning', 'history', 'monitor_10%', 'monitor_20%'))):
        print(f'  {name:<16}' + ''.join(f'  {k} {show(x)}' for k, x in part.items()))
    print('a true saving of 25%, improved:' + ''.join(f"  {rule} {show(x['improved'])}" for rule, x in r['saving_of_25_percent'].items()))
    print(f"no claim before the date: {r['no_claim_before_the_date']}; a dated experiment answers as one look does: {r['dated_is_one_look']}")
    return 0 if r['no_claim_before_the_date'] and r['dated_is_one_look'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
