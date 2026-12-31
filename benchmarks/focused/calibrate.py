"""Calibration for issue #146: 20 tasks, twice each, broad arm only (docs/experiment-protocols.md). Run it in a normal
terminal, where Claude Code is signed in:

    python3 benchmarks/focused/calibrate.py                 # checks the graders, calls no model
    python3 benchmarks/focused/calibrate.py --confirm-spend # 2 probe runs, then 40 runs on your quota

The probe runs one task in each arm and stops before the 40 if their cost cannot be read, or if the focused arm's first
prompt is not at least 7,500 tokens smaller: below that the saving under test cannot be reached.
"""
import argparse
import json
import math
import shutil
import subprocess
import sys
import time

import tasks

sys.path.insert(0, str(tasks.ROOT.parent.parent))
from tokenscope import compressexp, evalharness  # noqa: E402

MIN_PREFIX_GAP = 7500
SIZES = ((0.05, 56), (0.13, 86), (0.26, 130))  # share of tasks whose two runs disagree -> tasks for the full experiment
REPEATS = 2


def suite(names, repeats=REPEATS):
    return dict(suite='focused-calibration', config=dict(label='broad'), tasks=[
        dict(id=n, cmd=[sys.executable, 'run_task.py', n], check=[sys.executable, 'grade.py', n], timeout_s=900,
             repeats=repeats) for n in names])


def summarise(attempts):
    by = {}
    for a in attempts:
        by.setdefault(a['task'], []).append(a)
    passed = sum(a['passed'] for a in attempts)
    disagree = sum(len({a['passed'] for a in v}) > 1 for v in by.values()) / len(by)
    known = [a for a in attempts if a['cost']['status'] == 'known']
    pairs = [[math.log(a['cost']['weighted']) for a in v if a in known] for v in by.values()]
    pairs = [p for p in pairs if len(p) == 2]
    mean = lambda key: round(sum(a['cost'][key] for a in known) / len(known)) if known else None
    firsts = [a['cost'].get('first_prompt_tokens') for a in known]
    size = next((n for limit, n in SIZES if disagree <= limit), None)
    return dict(attempts=len(attempts), passed=passed, pass_rate=passed / len(attempts), disagreement=disagree,
                cost_unknown=len(attempts) - len(known), models=sorted({m for a in attempts for m in a['cost'].get('models') or ()}),
                run_sd_log_cost=round(math.sqrt(sum((x - y) ** 2 for x, y in pairs) / 2 / len(pairs)), 3) if pairs else None,
                mean_weighted=mean('weighted'), mean_calls=round(sum(a['cost']['calls'] for a in known) / len(known), 1) if known else None,
                mean_first_prompt=round(sum(firsts) / len(firsts)) if firsts and None not in firsts else None, tasks_for_full_run=size,
                too_easy=passed / len(attempts) > 0.95)


def run(state, names, label, repeats, arm, run_id):
    path = tasks.ROOT / f'.suite-{run_id}.json'  # run_suite resolves a task's commands beside the suite file
    path.write_text(json.dumps(suite(names, repeats), indent=1), encoding='utf-8')
    try:
        return evalharness.run_suite(state / 'home', path, label=label, run_id=run_id, extra_env={'TOKENSCOPE_ARM': arm})
    finally:
        path.unlink(missing_ok=True)


def probe(state, stamp):
    out = {}
    for arm in ('broad', 'focused'):
        a = run(state, ['intervals'], arm, 1, arm, f'probe.{arm}.{stamp}')['attempts'][0]
        out[arm] = a['cost'].get('first_prompt_tokens') if a['cost']['status'] == 'known' else None
        print(f"probe {arm}: {'passed' if a['passed'] else a['reason']}, first prompt {out[arm]}, cost {a['cost']['status']}")
    return out


def screen(state, run_id):
    """Difficulty screen for new tasks: each one in screen/, twice, broad arm. These runs are part of nothing else."""
    path = state / 'home' / 'tokenscope' / 'eval' / f'{run_id}.json'
    if path.exists():
        m = evalharness.load_manifest(state / 'home', run_id)
    else:
        try:
            m = run(state, tasks.ids('screen'), 'broad', REPEATS, 'broad', run_id)
        except FileExistsError:
            print(f'run {run_id!r} is still running or was interrupted. Resume it, or start a new one with --run-id.')
            return 1
    out = summarise(m['attempts'])
    out.pop('tasks_for_full_run')
    out['failed_by_task'] = {n: sum(not a['passed'] for a in m['attempts'] if a['task'] == n) for n in tasks.ids('screen')}
    (state / f'{run_id}-summary.json').write_text(json.dumps(out, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(out, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--confirm-spend', action='store_true', help='run the probe and the 40 calibration runs on your quota')
    ap.add_argument('--run-id', default='calibration', help='use a new one to start over after an interrupted run')
    ap.add_argument('--anyway', action='store_true', help='calibrate even if the two arms load nearly the same')
    ap.add_argument('--screen', action='store_true', help='run only the new tasks in screen/, twice each, to see how hard they are')
    a = ap.parse_args(argv)
    names = tasks.ids('screen' if a.screen else 'tasks')
    bad = {n: v for n in names if (v := tasks.validate(n))}
    print(f'graders: {len(names) - len(bad)} of {len(names)} tasks behave' + (f'; wrong: {bad}' if bad else ''))
    if bad:
        return 1
    if not a.confirm_spend:
        print(f'nothing was run. Add --confirm-spend to spend quota: {len(names) * REPEATS} screening runs.' if a.screen else
              'nothing was run. Add --confirm-spend to spend quota: 2 probe runs, then 40 calibration runs.')
        return 0
    if not shutil.which('claude'):
        print('claude is not on PATH')
        return 1
    state = tasks.state_dir()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = json.loads((tasks.ROOT / 'experiment.json').read_text(encoding='utf-8'))['experiment']
    try:
        with compressexp.only_copy(state / 'home', name, 'the calibration of ' + name):  # its attempts clear the same work folder
            return measure(a, names, state)
    except compressexp.ExpError as ex:
        print(f'stopped: {ex}')
        return 1


def measure(a, names, state):
    if a.screen:
        return screen(state, 'screen-1' if a.run_id == 'calibration' else a.run_id)
    version = subprocess.run(['claude', '--version'], capture_output=True, text=True, check=True).stdout.strip()
    pinned = state / 'agent-version'
    if pinned.exists() and pinned.read_text(encoding='utf-8') != version:
        print(f'Claude Code is {version}; this experiment started with {pinned.read_text(encoding="utf-8")}. Stopped.')
        return 1
    pinned.write_text(version, encoding='utf-8')
    if (state / 'home' / 'tokenscope' / 'eval' / f'{a.run_id}.json').exists():
        m = evalharness.load_manifest(state / 'home', a.run_id)
    else:
        first = probe(state, f'{a.run_id}.{int(time.time())}')
        if None in first.values():
            print('Stopped before the 40 runs: the probe could not read an arm\'s cost. Is claude signed in?')
            return 1
        gap = first['broad'] - first['focused']
        print(f'the focused arm loads {gap:,} fewer tokens')
        if gap < MIN_PREFIX_GAP and not a.anyway:
            print(f'Stopped before the 40 runs: under {MIN_PREFIX_GAP:,}, so a 20% saving cannot show. --anyway overrides.')
            return 1
        try:
            m = run(state, names, 'broad', REPEATS, 'broad', a.run_id)
        except FileExistsError:
            print(f'run {a.run_id!r} was interrupted earlier. Start a new one with --run-id.')
            return 1
    out = dict(summarise(m['attempts']), agent_version=version, run_id=m['run_id'])
    (state / f'{a.run_id}-summary.json').write_text(json.dumps(out, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(out, indent=2))
    print(f"summary: {state / f'{a.run_id}-summary.json'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
