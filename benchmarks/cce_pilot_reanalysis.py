"""Re-analyse the 2026-12 CCE on/off pilot with tokenscope.paired. 0 model calls: reads the pilot's per-run JSON only.

The pilot (private run files; pass their directory as the argument) ran 4 real TokenScope engineering tasks under three arms with a pinned model:
off (CCE removed), on (CCE available, skill says use it) and onf (on, prompt forces at least one CCE search). Each run
file holds the token 4-vector from the ledger, the tool calls seen in the session, and the hidden-test acceptance result.

Reported per comparison: exposure (did the treatment arm actually call CCE?), the paired cost ratio with a t interval and
exact sign-flip p, the same at every price corner, quality (acceptance) discordance, and the tasks a 20% / 10% saving
would need at the σ observed here. The pilot's own note stands: 4 tasks are feasibility evidence, not evidence about CCE.

Run: uv run python benchmarks/cce_pilot_reanalysis.py <cce_ab/data/runs> [--out benchmarks/reports/cce-pilot-reanalysis.json]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tokenscope import paired  # noqa: E402

KEYS = ('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens')


def load(d):
    runs = {}
    for p in sorted(Path(d).glob('*.json')):
        r = json.loads(p.read_text(encoding='utf-8'))
        runs[(r['task'], r['arm'])] = r
    return runs


def compare(runs, base, arm):
    tasks = sorted({t for t, a in runs if a == base} & {t for t, a in runs if a == arm})
    pairs = [(runs[(t, base)], runs[(t, arm)]) for t in tasks]
    d = paired.log_ratios([(b['cost']['units'], a['cost']['units']) for b, a in pairs])
    iv = paired.ratio_interval(d)
    sd = iv['sd_log_ratio']
    four = [({k: b['cost'][k] for k in KEYS}, {k: a['cost'][k] for k in KEYS}) for b, a in pairs]
    cc = [a['events']['cce_calls'] for _, a in pairs]
    return dict(
        base=base, arm=arm, tasks=tasks,
        exposure=dict(cce_calls_per_arm_run=cc, runs_with_cce=sum(c > 0 for c in cc), of=len(cc),
                      base_runs_with_cce=sum(b['events']['cce_calls'] > 0 for b, _ in pairs)),
        quality=dict(base_pass=[b['acceptance']['passed'] for b, _ in pairs], arm_pass=[a['acceptance']['passed'] for _, a in pairs],
                     arm_only=sum(a['acceptance']['passed'] and not b['acceptance']['passed'] for b, a in pairs),
                     base_only=sum(b['acceptance']['passed'] and not a['acceptance']['passed'] for b, a in pairs)),
        log_ratios=[round(x, 4) for x in d],
        cost_ratio=dict(ratio=round(iv['ratio'], 4), interval95=[round(x, 4) for x in iv['interval']], sd_log_ratio=round(sd, 4),
                        signflip_p=round(paired.signflip_p(d), 4), verdict=paired.verdict(iv),
                        detectable_saving=round(paired.detectable_saving(sd, len(d)), 4)),
        price_corners=paired.corner_robustness(four)['robust'],
        tasks_needed={'20%': paired.pairs_needed(sd, 0.2), '10%': paired.pairs_needed(sd, 0.1)},
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('runs')
    ap.add_argument('--out')
    a = ap.parse_args()
    runs = load(a.runs)
    rep = dict(benchmark='cce_pilot_reanalysis', model_calls=0, runs=len(runs),
               models=sorted({m for r in runs.values() for m in r['cost']['models']}),
               other_session_rows_in_window=sum(r['cost']['other_session_rows_in_window'] for r in runs.values()),
               comparisons=[compare(runs, 'off', 'on'), compare(runs, 'off', 'onf'), compare(runs, 'on', 'onf')])
    text = json.dumps(rep, indent=2)
    if a.out:
        Path(a.out).write_text(text + '\n', encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
