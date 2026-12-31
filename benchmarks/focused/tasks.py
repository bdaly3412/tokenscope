"""The calibration tasks of issue #146 and their grader. Each tasks/<id>.task holds the prompt, the buggy start, two right
answers, a plausible wrong one and the hidden check. The agent is only ever given the prompt and the start."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PARTS = ('prompt', 'start', 'right', 'right2', 'wrong', 'check')
FOLDERS = ('tasks', 'screen', 'extra')
RAISES = '''import sys
sys.path.insert(0, {work!r})
{imports}


def raises(kind, fn, *args):
    try:
        fn(*args)
    except kind:
        return
    raise AssertionError('did not raise')


'''


def state_dir():
    return Path(os.environ.get('FOCUSED_STATE') or Path.home() / '.local' / 'share' / 'tokenscope-focused').resolve()


def ids(folder='tasks'):
    return sorted(p.stem for p in (ROOT / folder).glob('*.task'))


def load(name):
    """A task's sections. `prompt` and `check` are text; `start`, `right`, `right2` and `wrong` are {path: text}, the answers
    holding only the files they change. `=== start ===` without a path means solution.py."""
    path = next(p for p in (ROOT / f / f'{name}.task' for f in FOLDERS) if p.exists())
    parts, key = {}, None
    for line in path.read_text(encoding='utf-8').split('\n'):
        if line.startswith('=== ') and line.endswith(' ==='):
            key = tuple(line[4:-4].split(': ', 1))
            parts[key] = []
        elif key:
            parts[key].append(line)
    out = {k: {} for k in PARTS}
    for (kind, *file), lines in parts.items():
        text = '\n'.join(lines).rstrip('\n') + '\n'
        if kind in ('prompt', 'check'):
            out[kind] = text
        else:
            out[kind][file[0] if file else 'solution.py'] = text
    if set(k[0] for k in parts) != set(PARTS):
        raise ValueError(f'{name}: expected the sections {PARTS}')
    return out


def write(files, work):
    for file, text in files.items():
        path = Path(work) / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')


def grade(name, work, timeout=60):
    """True when the project in work passes the task's hidden check. The check runs apart from the agent's folder."""
    t = load(name)
    imports = 'import solution' if 'solution.py' in t['start'] else ''
    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / 'check.py'
        script.write_text(RAISES.format(work=str(Path(work).resolve()), imports=imports) + t['check'], encoding='utf-8')
        try:
            return subprocess.run([sys.executable, '-I', '-B', str(script)], cwd=d, timeout=timeout,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except subprocess.TimeoutExpired:
            return False


def validate(name):
    """What the grader must do before the first run: reject the untouched task, a plausible wrong answer and an edited test,
    and accept two different right answers. Returns the list of things it got wrong."""
    t = load(name)
    cases = {'untouched': ({}, False), 'wrong answer': (t['wrong'], False),
             'edited test': ({'test_solution.py': 'def test():\n    pass\n'}, False),
             'right answer': (t['right'], True), 'second right answer': (t['right2'], True)}
    bad = []
    for label, (files, want) in cases.items():
        with tempfile.TemporaryDirectory() as d:
            write({**t['start'], **files}, d)
            if grade(name, d) is not want:
                bad.append(label)
    return bad
