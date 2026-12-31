"""Run the commands of the README's Quick start, so the first thing a reader types keeps working.

    python scripts/quickstart_check.py /path/to/tokenscope            # a build: every command
    python scripts/quickstart_check.py /path/to/tokenscope --released # the PyPI release: not those marked with a dagger

Each `uvx --from tokenscope-ai tokenscope ...` line runs as `<tokenscope> ...`, in order, in one scratch directory with
its own empty home, so no real agent data is read. `dashboard` must serve its page and is then stopped. Standard library only.
"""
import argparse
import os
import re
import shlex
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'uvx --from tokenscope-ai tokenscope '


def commands(readme, released=False):
    """The Quick start's command lines as argument lists. A dagger in a command's comment marks it unreleased."""
    section = readme.split('\n## Quick start\n')[1].split('\n## ')[0]
    out = []
    for block in re.findall(r'```bash\n(.*?)```', section, re.S):
        unreleased = False
        for line in block.splitlines():
            if not line.strip():
                unreleased = False
            elif line.startswith('#'):
                unreleased = '\u2020' in line
            elif line.startswith(PREFIX):
                if not (released and (unreleased or '\u2020' in line)):
                    out.append(shlex.split(line[len(PREFIX):], comments=True))
            else:
                raise SystemExit(f'quickstart_check: cannot run this Quick start line: {line}')
    return out


def serve(argv, **kwargs):
    """Start the dashboard, fetch its page once and stop it."""
    proc = subprocess.Popen([*argv, '--no-open'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding='utf-8', errors='replace', **kwargs)
    timer = threading.Timer(60, proc.kill)
    timer.start()
    try:
        for line in proc.stdout:
            if url := re.search(r'http://127\.0\.0\.1:\d+\S*', line):
                with urllib.request.urlopen(url[0], timeout=30) as page:
                    return page.status == 200
        return False
    finally:
        timer.cancel()
        proc.kill()
        proc.communicate()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('tokenscope', type=Path, help='the installed command')
    parser.add_argument('--released', action='store_true', help='skip the commands marked as not released')
    args = parser.parse_args(argv)
    exe = str(args.tokenscope.resolve())
    todo = commands((ROOT / 'README.md').read_text(encoding='utf-8'), args.released)
    if not todo:
        raise SystemExit('quickstart_check: found no command to run')
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'TOKENSCOPE', 'HERMES', 'XDG_'))
               and k not in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR')}
        env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, PYTHONUTF8='1', PYTHONUNBUFFERED='1')
        for command in todo:
            line = 'tokenscope ' + ' '.join(command)
            if command[0] == 'dashboard':
                ok, said = serve([exe, *command], cwd=tmp, env=env), ''
            else:
                proc = subprocess.run([exe, *command], cwd=tmp, env=env, capture_output=True, text=True,
                                      encoding='utf-8', errors='replace', timeout=120)
                ok, said = proc.returncode == 0 and proc.stdout.strip() != '', proc.stdout[-2000:] + proc.stderr[-2000:]
            if not ok:
                raise SystemExit(f'quickstart_check: {line} failed\n{said}')
            print(f'ok   {line}')


if __name__ == '__main__':
    main()
