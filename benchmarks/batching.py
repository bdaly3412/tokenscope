"""Command batching, end to end, with a scripted agent. 0 model calls, no quota: this checks the METHOD, not models.

A scripted "agent" answers small file-lookup tasks and records each simulated model call through tokenscope.sdk. The
real `compress-experiment run/report` path then prices, pairs and judges the arms, exactly as it would for a live agent.

Arms       sequential  one lookup per call (baseline)
           batch       independent lookups in one call; dependent ones stay sequential
           batch-all   everything in one call, so a dependent lookup has to guess its input and the check fails
Tasks      independent (lookups known up front) and dependent (each lookup names the next file)
Cache      warm (the prompt prefix is read from cache) and cold (every call is uncached), run as separate experiments

What it can show: the pipeline counts calls and tokens correctly, recovers the ratio computed independently from the
fixture's token rules, keeps failed attempts in the numerator and refuses an arm that loses quality. What it cannot
show: how often a real model batches, whether it stays correct, or what it saves. The sizes below are assumptions.

Run: uv run python benchmarks/batching.py [--blocks 3] [--out benchmarks/reports/batching.json]
"""

import json
import math
import os
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# The agent and the check run once per attempt in a process of their own, so each imports only what it uses.

PREFIX, RESULT, COMMAND, ANSWER = 20_000, 120, 60, 80  # tokens: starting context, one result, one command, final answer
TASKS = 12
LOOKUPS = (3, 4, 5, 6)


def steps_for(arm, kind, n):
    """Lookups per call: a list whose length is the number of tool-calling model calls."""
    return [n] if arm == 'batch-all' or (arm == 'batch' and kind == 'independent') else [1] * n


def calls_for(arm, kind, n, cache):
    """[(input, read, write, output)] of one attempt under the fixture's token rules."""
    out, context, cached = [], PREFIX, 0
    for size in [*steps_for(arm, kind, n), 0]:
        read = cached if cache == 'warm' else 0
        write = context - read if cache == 'warm' else 0
        output = size * COMMAND if size else ANSWER
        out.append((context, read, write, output))
        cached = context
        context += output + size * RESULT
    return out


def units(calls):
    from tokenscope.diagnose import DEFAULT_WEIGHTS as W
    return sum((i - r - w) * W['uncached'] + r * W['cache_read'] + w * W['cache_write'] + o * W['output'] for i, r, w, o in calls)


def agent(home, work, task, kind, n, cache):
    """The scripted agent: really reads the files, writes an answer, records one usage event per simulated call."""
    from tokenscope import sdk
    arm = os.environ['TOKENSCOPE_ARM']
    d = Path(work) / task
    got, name = [], 'f0'
    for size in steps_for(arm, kind, n):
        for _ in range(size):
            text = (d / name).read_text(encoding='utf-8') if (d / name).is_file() else '? ?'
            value, nxt = text.split()
            got.append(value)
            # a dependent lookup only knows the next name once this result is back; inside one batch it has to guess
            name = f'f{len(got)}' if kind == 'independent' or size > 1 else nxt
    (d / 'answer').write_text(' '.join(got), encoding='utf-8')
    session = f'{arm}-{uuid.uuid4().hex}'
    for i, r, w, o in calls_for(arm, kind, n, cache):
        t = time.time()
        sdk.record(dict(agent='fixture', event_id=uuid.uuid4().hex, outcome='success', started_at=t, ended_at=t, session_id=session,
                        provider='scripted', model='scripted', input_tokens=i, cached_input_tokens=r, cache_write_tokens=w,
                        output_tokens=o), home=home)


def check(work, task):
    d = Path(work) / task
    return 0 if (d / 'answer').read_text(encoding='utf-8') == (d / 'expected').read_text(encoding='utf-8') else 1


def build(root, cache, blocks):
    """Write the fixture files, suite and experiment for one cache condition; returns (home, experiment path, tasks)."""
    home, work = root / cache / 'home', root / cache / 'work'
    home.mkdir(parents=True)
    tasks, types, info = [], {}, {}
    for kind in ('independent', 'dependent'):
        for k in range(TASKS):
            tid, n = f'{kind}{k}', LOOKUPS[k % len(LOOKUPS)]
            d = work / tid
            d.mkdir(parents=True)
            names = ['f0', *(f'f{j}' if kind == 'independent' else f'x{(j * 7 + k) % 97}' for j in range(1, n)), 'end']
            for j in range(n):
                (d / names[j]).write_text(f'v{k * 100 + j} {names[j + 1]}', encoding='utf-8')
            (d / 'expected').write_text(' '.join(f'v{k * 100 + j}' for j in range(n)), encoding='utf-8')
            me = [sys.executable, str(Path(__file__).resolve())]
            tasks.append(dict(id=tid, cmd=[*me, '--agent', str(home), str(work), tid, kind, str(n), cache],
                              check=[*me, '--check', str(work), tid], timeout_s=60))
            types[tid], info[tid] = kind, (kind, n)
    (root / cache / 'suite.json').write_text(json.dumps(dict(suite='batching', config=dict(label='c'), tasks=tasks)), encoding='utf-8')
    exp = dict(experiment=f'batching-{cache}', suite='suite.json', baseline='sequential', blocks=blocks, margin=0.1, task_types=types,
               arms=[dict(label='sequential'), dict(label='batch', kind='batch'), dict(label='batch-all', kind='batch')])
    path = root / cache / 'experiment.json'
    path.write_text(json.dumps(exp), encoding='utf-8')
    return home, path, info


def expected(info, arm, kind, cache):
    """(geometric-mean cost ratio, calls per attempt) straight from the token rules, without the ledger or the report."""
    ns = [n for k, n in info.values() if k == kind]
    logs = [math.log(units(calls_for(arm, kind, n, cache)) / units(calls_for('sequential', kind, n, cache))) for n in ns]
    return math.exp(sum(logs) / len(logs)), sum(len(calls_for(arm, kind, n, cache)) for n in ns) / len(ns)


def main():
    import argparse
    import tempfile
    from tokenscope import compressexp
    from tokenscope.diagnose import DEFAULT_WEIGHTS as W
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--blocks', type=int, default=3)
    ap.add_argument('--out', type=Path)
    args = ap.parse_args()
    out, ok = [], True
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for cache in ('warm', 'cold'):
            home, path, info = build(Path(tmp).resolve(), cache, args.blocks)
            # confirm=True only because tasks are declared as model tasks; the scripted agent calls no model
            compressexp.run_experiment(home, path, True, False, False, False, log=lambda *_: None)
            r = compressexp.report(home, f'batching-{cache}')
            print(compressexp.render(r).split('\ncaveats:')[0], '\n')
            for c in r['comparisons']:
                want, calls = expected(info, c['arm'], c['task_type'], cache)
                cell, base = (r['arms'][a]['types'][c['task_type']] for a in (c['arm'], 'sequential'))
                match = abs(c['cost_ratio']['ratio'] - want) < 1e-3 and abs(cell['per_attempt']['calls'] - calls) < 1e-3
                ok &= match
                out.append(dict(cache=cache, task_type=c['task_type'], arm=c['arm'], pairs=c['paired_attempts'], tasks=c['paired_tasks'],
                                calls_baseline=base['per_attempt']['calls'], calls_arm=cell['per_attempt']['calls'],
                                pass_baseline=base['pass_rate'], pass_arm=cell['pass_rate'], cost_ratio=c['cost_ratio']['ratio'],
                                cost_ratio_from_rules=round(want, 4), matches_rules=match, cost_per_success_baseline=base['cost_per_success'],
                                cost_per_success_arm=cell['cost_per_success'], quality=c['verdict'], cost=c['cost_ratio']['verdict'],
                                recommended=c['recommended']))
    doc = dict(label='scripted agent, 0 model calls: validates the pipeline, not model behaviour',
               assumptions=dict(prefix_tokens=PREFIX, result_tokens=RESULT, command_tokens=COMMAND, answer_tokens=ANSWER,
                                lookups_per_task=LOOKUPS, weights=W), blocks=args.blocks, all_match_rules=ok, results=out)
    if args.out:
        args.out.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(out, indent=1))
    return 0 if ok else 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['--agent']:
        agent(*sys.argv[2:6], int(sys.argv[6]), sys.argv[7])
    elif sys.argv[1:2] == ['--check']:
        raise SystemExit(check(*sys.argv[2:4]))
    else:
        raise SystemExit(main())
