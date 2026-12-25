"""Batching pilot with a real model: does ASKING an agent to batch reduce its model calls, and does quality hold?

SPENDS MODEL QUOTA. 6 tasks x 2 arms x 3 blocks = 36 agent runs through Hermes, one at a time.

Fixed before the first run (do not edit after it):
  Arms       baseline  the task prompt alone. Hermes's own system prompt already encourages parallel tool calls, so this
                       is "normal use", not "never batches"
             batch     the same prompt plus BATCH below
  Tasks      4 independent (steps known up front) and 2 dependent (each step names the next). Synthetic, small, built
             fresh for each run. Pass/fail is a script the agent never sees; it was fixed before any token was counted
  Measures   main calls per attempt, cost ratio per task (weighted units), pass rate. Failed attempts stay in the cost
  Reading    a PILOT. 6 tasks cannot establish a saving or show quality is unharmed. It answers: does the instruction
             change behaviour at all, in which direction, and how much do runs vary (sd_log_ratio, for sizing a real test)
  Stop       any attempt with unknown cost or a different model is reported, not dropped; no reruns to improve a result

Amended once, after an aborted first run (8 attempts, arms not compared): Hermes's approval guard blocked commands because
the fixture used .env files and sat under the Hermes folder, and it blocks execute_code in unattended runs. Those blocks
add calls that have nothing to do with batching. Fix: override.ini instead of .env, ROOT outside the Hermes folder, and
both arms get only the file and terminal toolsets. Approval settings are unchanged. The restart uses a new experiment
name and none of the first run's attempts. Blocks that still occur are counted and reported.

  python benchmarks/batching_pilot.py selftest                      0 model calls: checks reject unsolved, accept solved
  python benchmarks/batching_pilot.py build ROOT --profile P        write suite.json and experiment.json into ROOT
  tokenscope compress-experiment run ROOT/experiment.json --confirm-spend --home HERMES_HOME
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
BATCH = ('\n\nUse as few model turns as you can. When steps do not depend on each other\'s output, combine them in one '
         'command or send the tool calls together in the same turn. Keep steps that need an earlier result in order. '
         'Do not skip checking your work.')
KINDS = {'ports': 'independent', 'bugs': 'independent', 'rename': 'independent', 'timeouts': 'independent',
         'chain': 'dependent', 'incident': 'dependent'}

# ---- fixtures: each returns ({relative path: text}, prompt) ----------------------------------------------------------

PORTS = {'auth': (8101, None), 'billing': (8102, 9102), 'catalog': (8103, None), 'email': (8104, None),
         'orders': (8105, 9205), 'search': (8106, None), 'stock': (8107, 9007), 'users': (8108, None)}


def ports():
    f = {}
    for name, (port, override) in PORTS.items():
        f[f'services/{name}/config.ini'] = f'[server]\nhost = 0.0.0.0\nport = {port}\nworkers = 4\n'
        f[f'services/{name}/override.ini'] = 'LOG_LEVEL=info\n' + (f'PORT={override}\n' if override else '')
    return f, ('Each folder in services/ has a config.ini and an override.ini file. A PORT in override.ini overrides the port in config.ini. '
               'Write answer.json in the current directory: an object mapping each service name to its effective port number.')


BUGS = {
    'pricing': ('def discount(total, percent):\n    return total - percent / 100\n',
                'return total - percent / 100', 'return total * (1 - percent / 100)',
                'self.assertAlmostEqual(m.discount(200, 10), 180)'),
    'dates': ('def days_in_year(y):\n    return 366 if y % 4 == 0 else 365\n',
              'y % 4 == 0', 'y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)',
              'self.assertEqual([m.days_in_year(y) for y in (1900, 2000, 2023, 2024)], [365, 366, 365, 366])'),
    'paging': ('def pages(items, size):\n    return items // size\n',
               'items // size', '(items + size - 1) // size',
               'self.assertEqual([m.pages(n, 10) for n in (0, 1, 10, 11)], [0, 1, 1, 2])'),
    'names': ('def initials(name):\n    return "".join(p[0] for p in name.split(" "))\n',
              'name.split(" ")', 'name.split()',
              'self.assertEqual(m.initials("Ada  Lovelace"), "AL")'),
}


def bug_test(name):
    return f'import unittest\nimport shop.{name} as m\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        {BUGS[name][3]}\n'


def bugs():
    f = {'shop/__init__.py': '', 'tests/__init__.py': ''}
    for name, (src, *_) in BUGS.items():
        f[f'shop/{name}.py'], f[f'tests/test_{name}.py'] = src, bug_test(name)
    return f, ('The tests in this project fail: `python -m unittest discover -s tests -t .`. '
               'Fix the code in shop/ so they all pass. Do not edit the tests.')


USERS = ('cart', 'invoice', 'refund', 'quote', 'report')


def rename():
    f = {'app/__init__.py': '', 'app/totals.py':
         'def calc_total(lines):\n    return sum(q * p for q, p in lines)\n\n\n'
         'def calc_total_tax(lines, rate):\n    return calc_total(lines) * rate\n'}
    for i, u in enumerate(USERS, 1):
        f[f'app/{u}.py'] = (f'from app.totals import calc_total, calc_total_tax\n\n\ndef {u}(lines):\n'
                            f'    return calc_total(lines) + {i} * calc_total_tax(lines, 0.1)\n')
    return f, ('Rename the function calc_total to order_total everywhere in app/. calc_total_tax is a different function and '
               'must keep its name. Behaviour must not change, and no alias for the old name should remain.')


SLOW = ('export', 'ledger', 'sync')


def timeouts():
    f = {}
    for i, n in enumerate(('audit', 'export', 'health', 'import_', 'ledger', 'mailer', 'reports', 'sync', 'tokens', 'webhook')):
        call = ('client.get(\n        URL,\n        headers=HEADERS,\n    )' if n in SLOW else
                f'client.get(\n        URL,\n        headers=HEADERS,\n        timeout={5 + i},\n    )')
        f[f'jobs/{n}.py'] = f'URL = "https://example.invalid/{n}"\nHEADERS = {{}}\n\n\ndef run(client):\n    # timeout matters here\n    return {call}\n'
    return f, ('Every client.get call in jobs/ should pass a timeout. Write answer.json in the current directory: a sorted '
               'list of the file names (such as "audit.py") whose client.get call does not.')


HOPS = ('a7f3', 'k2m9', 'q8d1', 'z4w6', 'c5t0', 'n9b2')
WORDS = ('amber', 'delta', 'ivory', 'maple', 'onyx', 'river')


def chain():
    f = {f'notes/{chr(97 + i % 26)}{i}x{i * 7 % 10}.txt': f'word: decoy{i}\nnext: {chr(97 + i % 26)}{i}x{i * 3 % 10}.txt\n' for i in range(30)}
    for i, h in enumerate(HOPS):
        f[f'notes/{h}.txt'] = f'word: {WORDS[i]}\nnext: {HOPS[i + 1] + ".txt" if i + 1 < len(HOPS) else "end"}\n'
    return f, (f'Start at notes/{HOPS[0]}.txt. Each note has a word and names the next note; the last one says "end". Follow '
               'the trail and write answer.json in the current directory: the list of words in the order you meet them.')


def incident():
    gw = [f'10:0{i % 10}:11 request=r-{400 + i} status=200 order=o-{7000 + i * 3}' for i in range(40)]
    gw[23] = '10:03:11 request=r-423 status=502 order=o-7719'
    wk = [f'10:1{i % 10}:40 order=o-{7000 + i * 3} job=j-{100 + i} done' for i in range(40)]
    wk[31] = '10:11:40 order=o-7719 job=j-588 failed'
    jobs = {f'j-{100 + i}': {'node': f'node-{i % 6}'} for i in range(40)} | {'j-588': {'node': 'node-17'}}
    nodes = {f'node-{i}': {'owner': f'team-{chr(97 + i)}', 'disk_free_mb': 9000 + i} for i in range(6)} | \
            {'node-17': {'owner': 'team-kestrel', 'disk_free_mb': 0}}
    f = {'logs/gateway.log': '\n'.join(gw) + '\n', 'logs/worker.log': '\n'.join(wk) + '\n',
         'state/jobs.json': json.dumps(jobs, indent=1), 'state/nodes.json': json.dumps(nodes, indent=1)}
    return f, ('One request in logs/gateway.log failed with status 502. Trace its order through logs/worker.log to a job, the '
               'job through state/jobs.json to a node, and the node through state/nodes.json to its owner. Write answer.json '
               'in the current directory: {"request": ..., "job": ..., "node": ..., "owner": ...}.')


BUILD = dict(ports=ports, bugs=bugs, rename=rename, timeouts=timeouts, chain=chain, incident=incident)
ANSWERS = {'ports': {n: o or p for n, (p, o) in PORTS.items()}, 'timeouts': [f'{n}.py' for n in SLOW], 'chain': list(WORDS),
           'incident': {'request': 'r-423', 'job': 'j-588', 'node': 'node-17', 'owner': 'team-kestrel'}}

# ---- pass/fail -------------------------------------------------------------------------------------------------------


def passed(task, d):
    if task in ANSWERS:
        try:
            return json.loads((d / 'answer.json').read_text(encoding='utf-8-sig')) == ANSWERS[task]
        except (OSError, ValueError):
            return False
    if task == 'bugs':  # our own copy of the tests, so an edited test cannot pass
        code = 'import sys\nsys.path.insert(0, ".")\n' + ''.join(bug_test(n).replace('class T', f'class T_{n}').replace(
            ' as m', f' as m_{n}').replace('m.', f'm_{n}.') for n in BUGS) + '\nunittest.main(argv=["x"])\n'
    else:
        left = [p for p in (d / 'app').glob('*.py') if re.search(r'\bcalc_total\b', p.read_text(encoding='utf-8'))]
        if left:
            return False
        code = ('import sys\nsys.path.insert(0, ".")\nfrom app.totals import order_total, calc_total_tax\nL = [(2, 5), (1, 10)]\n'
                'assert order_total(L) == 20 and calc_total_tax(L, 0.5) == 10\n' +
                ''.join(f'from app.{u} import {u}\nassert abs({u}(L) - {20 + 2 * i}) < 1e-9\n' for i, u in enumerate(USERS, 1)))
    return subprocess.run([sys.executable, '-B', '-c', code], cwd=d, capture_output=True, timeout=60).returncode == 0


def write(task, d):
    files, prompt = BUILD[task]()
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8', newline='\n')
    return prompt


def solve(task, d):
    if task in ANSWERS:
        (d / 'answer.json').write_text(json.dumps(ANSWERS[task]), encoding='utf-8')
    for n in BUGS if task == 'bugs' else ():
        p = d / f'shop/{n}.py'
        p.write_text(p.read_text(encoding='utf-8').replace(BUGS[n][1], BUGS[n][2]), encoding='utf-8')
    for p in (d / 'app').glob('*.py') if task == 'rename' else ():
        p.write_text(re.sub(r'\bcalc_total\b', 'order_total', p.read_text(encoding='utf-8')), encoding='utf-8')


def selftest():
    for task in BUILD:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            write(task, d)
            assert not passed(task, d), f'{task}: accepted without any work'
            solve(task, d)
            assert passed(task, d), f'{task}: rejected the reference solution'
    print(f'{len(BUILD)} checks reject the untouched fixture and accept the reference solution')


# ---- one attempt -----------------------------------------------------------------------------------------------------


def agent(root, task, profile, hermes):
    """Fresh fixture, one Hermes run in it. The transcript stays in ROOT (local only)."""
    arm = os.environ['TOKENSCOPE_ARM']
    run = root / 'runs' / f'{task}.{arm}.{time.time_ns()}'
    work = run / 'work'
    prompt = write(task, work) + (BATCH if os.environ.get('PILOT_BATCH') == '1' else '')
    (root / f'current-{task}.txt').write_text(str(work), encoding='utf-8')
    (run / 'prompt.txt').write_text(prompt, encoding='utf-8')
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('HERMES_', 'VIRTUAL_ENV', 'PYTHON', 'PILOT_', 'TOKENSCOPE_'))}
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env['PATH']
    with open(run / 'stream.jsonl', 'wb') as out, open(run / 'stderr.txt', 'wb') as err:
        code = subprocess.run([hermes, '-p', profile, 'chat', '--query-file', str(run / 'prompt.txt'), '--format', 'stream-json',
                               '--max-turns', '40', '-t', 'terminal,file'], cwd=work, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL).returncode
    time.sleep(3)  # let the ledger write its last row inside this attempt's window
    return code


def build(root, profile, hermes):
    root.mkdir(parents=True, exist_ok=True)
    me = [sys.executable, str(HERE)]
    suite = dict(suite='batching-pilot-2', config=dict(label='baseline', env={}, profiles=[profile]), tasks=[
        dict(id=t, cmd=[*me, 'agent', str(root), '--task', t, '--profile', profile, '--hermes', hermes],
             check=[*me, 'check', str(root), '--task', t], timeout_s=900, llm=True) for t in BUILD])
    exp = dict(experiment='batching-pilot-2', suite='suite.json', baseline='baseline', blocks=3, task_types=KINDS,
               arms=[dict(label='baseline', env={'PILOT_BATCH': '0'}, kind='other'),
                     dict(label='batch', env={'PILOT_BATCH': '1'}, kind='batch')])
    (root / 'suite.json').write_text(json.dumps(suite, indent=1), encoding='utf-8')
    (root / 'experiment.json').write_text(json.dumps(exp, indent=1), encoding='utf-8')
    print(root / 'experiment.json')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('selftest', 'build', 'agent', 'check'))
    p.add_argument('root', nargs='?', type=Path)
    p.add_argument('--task', choices=list(BUILD))
    p.add_argument('--profile')
    p.add_argument('--hermes', default='hermes')
    a = p.parse_args()
    if a.action == 'selftest':
        return selftest()
    root = a.root.resolve()
    if a.action == 'build':
        return build(root, a.profile, a.hermes)
    if a.action == 'agent':
        return agent(root, a.task, a.profile, a.hermes)
    return 0 if passed(a.task, Path((root / f'current-{a.task}.txt').read_text(encoding='utf-8'))) else 1


if __name__ == '__main__':
    sys.exit(main())
