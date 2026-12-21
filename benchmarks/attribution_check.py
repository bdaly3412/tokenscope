"""How wrong is time-window cost attribution on a real machine? 0 model calls; reads ledgers and state.db read-only.

Ground truth: the 2026-12 CCE pilot recorded, per run, the units of its own Hermes session only (cce_ab/data/runs/*.json,
`cost.units`). This re-prices the same 12 attempt windows with tokenscope.evalharness.window_cost three ways:

  window     every ledger row in [start, end] (eval/compress-experiment behaviour before 2026-12-21)
  scoped     minus rows of sessions that started before the attempt (evalharness.scoped, the new default)
  profile    scoped, and only the arm's own profile (config.profiles / arm "profiles")

and reports, per mode, how many runs match the ground truth exactly (within 1 unit), the mean and worst relative error,
and the off -> on cost ratio each mode would have reported (paired log-ratio geometric mean).

Run: uv run python benchmarks/attribution_check.py <hermes home> <cce_ab/data/runs> [--out benchmarks/reports/attribution-check.json]
"""

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tokenscope import evalharness as ev  # noqa: E402
from tokenscope import paired, sources  # noqa: E402

PROFILE = {'off': 'cce-ab-off', 'on': 'cce-ab-on', 'onf': 'cce-ab-on'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('home')
    ap.add_argument('runs')
    ap.add_argument('--out')
    a = ap.parse_args()
    home = Path(a.home)
    runs = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(Path(a.runs).glob('*.json'))]
    since = min(r['started_at'] for r in runs) - 1
    rows, lat = sources.load_requests(home, since=since), sources.load_latency_rows(home, since=since)
    meta, mult = sources.load_sessions(home), sources.load_config(home).get('multipliers') or {}
    # window mode: same session metadata (model for multipliers) but no session start, so nothing is scoped out and only
    # the time window differs from the other modes
    nostart = {k: {**v, 'started': None} for k, v in meta.items()}
    modes = {}
    for mode in ('window', 'scoped', 'profile'):
        per = []
        for r in runs:
            keep = (lambda x, p=PROFILE[r['arm']]: x['profile'] == p) if mode == 'profile' else (lambda x: True)
            rr, ll = [x for x in rows if keep(x)], [x for x in lat if keep(x)]
            c = ev.window_cost(dict(started_at=r['started_at'], ended_at=r['ended_at']), rr,
                               [x for x in ll if x.get('outcome') != 'success'], nostart if mode == 'window' else meta, mult)
            truth = r['cost']['units']
            per.append(dict(run=r['run_id'], task=r['task'], arm=r['arm'], truth=truth, units=c['weighted'],
                            rel_error=None if c['weighted'] is None else round(c['weighted'] / truth - 1, 4),
                            calls=c['calls'], truth_calls=r['cost']['calls']))
        errs = [abs(p['rel_error']) for p in per if p['rel_error'] is not None]
        by = {(p['task'], p['arm']): p['units'] for p in per}
        d = paired.log_ratios([(by[(t, 'off')], by[(t, 'on')]) for t, arm in by if arm == 'off' and (t, 'on') in by])
        iv = paired.ratio_interval(d)
        modes[mode] = dict(exact=sum(abs(p['units'] - p['truth']) < 1 for p in per if p['units'] is not None), of=len(per),
                           mean_abs_rel_error=round(sum(errs) / len(errs), 4), max_abs_rel_error=round(max(errs), 4),
                           off_to_on_ratio=round(iv['ratio'], 4), off_to_on_interval95=[round(x, 4) for x in iv['interval']],
                           runs=per)
    truth = {(r['task'], r['arm']): r['cost']['units'] for r in runs}
    d = [math.log(truth[(t, 'on')] / truth[(t, 'off')]) for t, arm in truth if arm == 'off' and (t, 'on') in truth]
    rep = dict(benchmark='attribution_check', model_calls=0, runs=len(runs), truth_off_to_on_ratio=round(math.exp(sum(d) / len(d)), 4),
               modes=modes)
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != 'runs'} for k, v in modes.items()}, indent=1))
    print('truth off->on ratio', rep['truth_off_to_on_ratio'])


if __name__ == '__main__':
    main()
