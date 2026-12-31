"""The comparison of issue #146: 36 tasks x 2 arms x 2 blocks = 144 runs (docs/experiment-protocols.md). Run it in a
normal terminal, where Claude Code is signed in:

    python3 benchmarks/focused/experiment.py                 # checks the graders and prints the plan, calls no model
    python3 benchmarks/focused/experiment.py --confirm-spend # 144 runs on your quota, then the report

When it is interrupted it keeps every finished arm-block (36 runs); the same command goes on from there. An arm-block that
was cut off cannot be resumed: --restart then begins the whole experiment again.

Between arm-blocks it looks at the conditions of experiment.json, never at pass or cost: model, agent version and faults
after every one, the first prompts when both arms have run a block (72 runs). It stops there when they cannot be met any
more. Without a result about the treatment it recommends nothing and exits 1.
"""
import argparse
import json
import shutil
import sys
import time

import run_task
import tasks

sys.path.insert(0, str(tasks.ROOT.parent.parent))
from tokenscope import compressexp  # noqa: E402
from tokenscope import evalharness as ev  # noqa: E402

FILE = tasks.ROOT / 'experiment.json'
SHARED_IDEA = {'refunds'}  # the same idea as `allocate`; the protocol counts such tasks as one


def names():
    return sorted(tasks.ids('tasks') + [n for n in tasks.ids('screen') if n not in SHARED_IDEA] + tasks.ids('extra'))


def definitions():
    """(suite, experiment) as committed in suite.json and experiment.json: fixed before the first run."""
    suite = dict(suite='focused-146', config=dict(label='focused-146'), tasks=[
        dict(id=n, cmd=['python3', 'run_task.py', n], check=['python3', 'grade.py', n], timeout_s=900) for n in names()])
    experiment = dict(experiment='focused-146', suite='suite.json', baseline='broad',
                      arms=[dict(label='broad'), dict(label='focused')], blocks=2,
                      task_types={n: 'python-fix' for n in names()}, margin=0.1, cooldown_s=600, target_saving=0.2,
                      model=run_task.MODEL, agent_version=dict(cmd=['claude', '--version'], expect='same'), max_fault_share=0.03,
                      conditions=[dict(arm='focused', measure='first_prompt_tokens', per='pair', below_baseline_by=1),
                                  dict(arm='focused', measure='first_prompt_tokens', per='average', below_baseline_by=7500)])
    return suite, experiment


def prompts(report):
    """The exposure check of the protocol as the report judged it: in every pair the focused arm's first prompt is smaller, by
    7,500 on average."""
    pair, average = (next(c for c in report['conditions'] if c['condition'].get('measure') == 'first_prompt_tokens' and c['condition']['per'] == per)
                     for per in ('pair', 'average'))
    return dict(pairs=pair['scheduled'], unknown=pair['unknown'], smaller=pair['meeting'], mean_gap=None if average['average'] is None else round(average['average']),
                ok=pair['state'] == average['state'] == 'met')


def versions(home, name):
    """The Claude Code version that the finished runs recorded, not the one installed now."""
    runs = [ev.load_manifest(home, s['run_id']) for s in compressexp.load_manifest(home, name)['schedule'] if ev._manifest_path(home, s['run_id']).exists()]
    return ', '.join(sorted({a.get('agent_version') or 'unknown' for r in runs for a in r['attempts']}))


def main(argv=None, sleep=time.sleep):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--confirm-spend', action='store_true', help='run the 144 runs on your quota')
    ap.add_argument('--restart', action='store_true', help='throw the finished arm-blocks away and begin again')
    a = ap.parse_args(argv)
    bad = {n: v for n in names() if (v := tasks.validate(n))}
    print(f'graders: {len(names()) - len(bad)} of {len(names())} tasks behave' + (f'; wrong: {bad}' if bad else ''))
    if bad:
        return 1
    e, suite, _, _, _ = compressexp.load(FILE)
    print(compressexp.plan_text(e, suite, []))
    if not a.confirm_spend:
        print('nothing was run. Add --confirm-spend to spend quota.')
        return 0
    if not shutil.which('claude'):
        print('claude is not on PATH')
        return 1
    state = tasks.state_dir()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    home = state / 'home'
    try:
        compressexp.run_experiment(home, FILE, True, a.restart, a.restart, False, sleep=sleep)
    except compressexp.Stopped as ex:
        print(ex)  # the report below says the same and replaces the summary of an earlier run
    except FileExistsError as ex:
        print(f'stopped: {ex} was cut off and cannot be resumed; --restart begins the whole experiment again.')
        return 1
    except compressexp.ExpError as ex:  # among them: another Claude Code version than the finished runs had
        print(f'stopped: {ex}')
        return 1
    report = compressexp.report(home, e['experiment'])
    out = dict(report=report, first_prompt=prompts(report), agent_version=versions(home, e['experiment']))
    path = state / 'experiment-summary.json'
    path.write_text(json.dumps(out, indent=2) + '\n', encoding='utf-8')
    print(compressexp.render(report))
    print(f"first prompt: {json.dumps(out['first_prompt'])}\nsummary: {path}")
    return 1 if report['no_result'] else 0


if __name__ == '__main__':
    sys.exit(main())
