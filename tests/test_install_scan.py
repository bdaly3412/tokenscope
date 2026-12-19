"""`hermes plugins install` scans the whole repo; any HIGH finding turns the verdict to `caution` (shown as unsafe).

Mirrors the Hermes plugin-guard `proc_access` rule (tools/skills_guard.py, plugin-guard-v17): a `/proc/self` or
`/proc/<pid>/` path in shipped code is HIGH unless every leaf on the line is a benign read-only one. Verify the
whole verdict with `hermes plugins validate .` (expects `security scan — safe`).
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROC = re.compile(r'/proc/(?:self|\d+)(?:/([\w.-]*))?')
BENIGN = {'cgroup', 'mountinfo', 'mounts', 'stat', 'statm', 'status', 'limits', 'io', 'comm', 'cpuset',
          'sched', 'schedstat', 'oom_score'}
CODE = {'.py', '.js', '.ts', '.sh', '.bash'}


def test_no_high_proc_access_in_shipped_code():
    files = subprocess.run(['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    hits = []
    for rel in files:
        if Path(rel).suffix not in CODE or rel.startswith('tests/'):
            continue
        for n, line in enumerate((ROOT / rel).read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            leaves = [m[1] for m in PROC.finditer(line)]
            if leaves and not all(leaf in BENIGN for leaf in leaves):
                hits.append(f'{rel}:{n}: {line.strip()}')
    assert not hits, 'Hermes install scan flags these as HIGH (caution verdict):\n' + '\n'.join(hits)
