"""One attempt: Claude Code fixes one task in a fresh folder, then only this session's transcripts are ingested into the
experiment's own TokenScope home, so no other work on this machine can be charged to the attempt.

The arm is TOKENSCOPE_ARM: `broad` (default) is the normal setup, `focused` loads file and terminal tools only.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import tasks

sys.path.insert(0, str(tasks.ROOT.parent.parent))
from tokenscope import claudecode  # noqa: E402

MODEL = 'claude-sonnet-5-6'
ARMS = {'broad': [], 'focused': ['--tools', 'Read,Edit,Write,Bash,Glob,Grep', '--strict-mcp-config', '--disable-slash-commands']}
PREFIX = 'The task is in this folder. Edit solution.py there; do not look for tests or answers elsewhere.\n\n'


def claude_dir():
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')


def command(arm, session, state):
    # the graders and earlier results are out of the agent's reach; edits stay in the work folder, commands in the sandbox
    hidden = [str(tasks.ROOT), str(state / 'home')]
    settings = dict(permissions=dict(deny=[f'Read(/{p}/**)' for p in hidden]),
                    sandbox=dict(enabled=True, autoAllowBashIfSandboxed=True, allowUnsandboxedCommands=False,
                                 filesystem=dict(denyRead=hidden)))
    return ['claude', '-p', '--model', MODEL, '--session-id', session, '--permission-mode', 'acceptEdits',
            '--settings', json.dumps(settings), *ARMS[arm]]


def ingest(session, home):
    """Copy the session's transcripts (its subagents' too) aside, date them in the past, so the newest response is not
    taken for one still being written, and record them."""
    projects = claude_dir() / 'projects'
    found = [*projects.glob(f'*/{session}.jsonl'), *projects.glob(f'*/{session}/subagents/*.jsonl')]
    if not found:
        return 0
    with tempfile.TemporaryDirectory() as d:
        for path in found:
            copy = Path(d) / 'projects' / path.relative_to(projects)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)
            os.utime(copy, (1, 1))
        return claudecode.ingest(Path(d) / 'projects', home)['written']


def main(name):
    arm = os.environ.get('TOKENSCOPE_ARM', 'broad')
    state = tasks.state_dir()
    shutil.rmtree(state / 'work', ignore_errors=True)  # no earlier answer is left to read: attempts run one at a time
    work = state / 'work' / f'{name}-{uuid.uuid4().hex[:8]}'  # a new folder each time: nothing carries over
    work.mkdir(parents=True)
    task = tasks.load(name)
    (work / 'solution.py').write_text(task['start'], encoding='utf-8')
    (state / 'last').mkdir(exist_ok=True)
    (state / 'last' / name).write_text(str(work), encoding='utf-8')
    session = str(uuid.uuid4())
    env = {k: v for k, v in os.environ.items() if k not in ('CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT')}
    env.update(DISABLE_AUTOUPDATER='1', CLAUDE_CODE_SUBAGENT_MODEL=MODEL)
    try:
        code = subprocess.run(command(arm, session, state), cwd=work, env=env, input=PREFIX + task['prompt'], text=True,
                              timeout=840).returncode
    except subprocess.TimeoutExpired:
        code = 124
    finally:
        ingest(session, state / 'home')  # a failed or slow attempt is paid for too
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
