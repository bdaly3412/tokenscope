"""The calibration tasks of issue #146 and their grader. Each tasks/<id>.task holds the prompt, the buggy start, two right
answers, a plausible wrong one and the hidden check. The agent is only ever given the prompt and the start."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARTS = ('prompt', 'start', 'right', 'right2', 'wrong', 'check')
RAISES = '''import sys
sys.path.insert(0, {work!r})
import solution


def raises(kind, fn, *args):
    try:
        fn(*args)
    except kind:
        return
    raise AssertionError('did not raise')


'''


def state_dir():
    return Path(os.environ.get('FOCUSED_STATE') or Path.home() / '.local' / 'share' / 'tokenscope-focused').resolve()


def ids():
    return sorted(p.stem for p in (ROOT / 'tasks').glob('*.task'))


def load(name):
    parts, key = {}, None
    for line in (ROOT / 'tasks' / f'{name}.task').read_text(encoding='utf-8').split('\n'):
        if line.startswith('=== ') and line.endswith(' ==='):
            key = line[4:-4]
            parts[key] = []
        elif key:
            parts[key].append(line)
    if tuple(parts) != PARTS:
        raise ValueError(f'{name}: expected the sections {PARTS}')
    return {k: '\n'.join(v).rstrip('\n') + '\n' for k, v in parts.items()}


def grade(name, work, timeout=60):
    """True when work/solution.py passes the task's hidden check. The check runs apart from the agent's folder."""
    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / 'check.py'
        script.write_text(RAISES.format(work=str(Path(work).resolve())) + load(name)['check'], encoding='utf-8')
        try:
            return subprocess.run([sys.executable, '-I', '-B', str(script)], cwd=d, timeout=timeout,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except subprocess.TimeoutExpired:
            return False


def validate(name):
    """What the grader must do before the first run: reject the untouched task, a plausible wrong answer and an edited test,
    and accept two different right answers. Returns the list of things it got wrong."""
    t = load(name)
    cases = {'untouched': ({}, False), 'wrong answer': ({'solution.py': t['wrong']}, False),
             'edited test': ({'test_solution.py': 'def test():\n    pass\n'}, False),
             'right answer': ({'solution.py': t['right']}, True), 'second right answer': ({'solution.py': t['right2']}, True)}
    bad = []
    for label, (files, want) in cases.items():
        with tempfile.TemporaryDirectory() as d:
            for file, text in {'solution.py': t['start'], **files}.items():
                (Path(d) / file).write_text(text, encoding='utf-8')
            if grade(name, d) is not want:
                bad.append(label)
    return bad
