"""A command whose exit code or kept result is the answer waits for the automatic update; the others, and hooks, do not (#255)."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from test_refresh import ago, idle, long_ago, only
from test_reingest import files
from test_stale_verdicts import filled
from tokenscope import experiment as ex, hookrun, refresh
from tokenscope.cli import build_parser, main

GATE = ('check', '--max-day', '100000', '--strict')
WAITING = 'tokenscope: waiting for the new files of Claude Code to be read, {} seconds at most'


@pytest.fixture
def slow(tmp_path, monkeypatch):
    """A home with one new file whose update takes a second longer than a report waits."""
    root, home = filled('claude-code', tmp_path, monkeypatch)
    monkeypatch.delenv(refresh.SWITCH)
    monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)
    monkeypatch.setattr(sys, 'stdin', None)
    monkeypatch.setattr(refresh, 'LIMIT', 0.1)
    monkeypatch.setattr(refresh, 'WAIT', 30)  # generous: a slow machine must not decide a test
    long_ago(home, 'claude-code')
    files('claude-code', root, {'later': ago(3600)})
    real = hookrun._popen
    monkeypatch.setattr(hookrun, '_popen', lambda cmd, cwd: real([a.replace('import os, sys', 'import time; time.sleep(1); import os, sys', 1) for a in cmd], cwd))
    yield home
    idle(home, 'claude-code')


def run(capsys, home, *args):
    capsys.readouterr()
    began = time.monotonic()
    code = main([*args, '--home', str(home)])
    return code, capsys.readouterr(), time.monotonic() - began


def test_a_strict_check_waits_for_a_slow_update_and_passes(slow, capsys):
    code, out, _ = run(capsys, slow, *GATE, '--json')
    assert code == 0 and WAITING.format(30) in out.err
    d = json.loads(out.out)  # what it says while it waits is not in the report
    assert d['not_up_to_date'] == [] and d['data_trust']['calls'] == 9


def test_a_strict_check_gives_up_at_its_limit(slow, monkeypatch, capsys):
    monkeypatch.setattr(refresh, 'WAIT', 0.3)
    code, out, took = run(capsys, slow, *GATE)
    assert code == 4 and WAITING.format(0.3) in out.err and refresh.WHY['running'].format(agent='claude-code') in out.out
    # the next one waits for the update that is still running, and starts no second one
    monkeypatch.setattr(refresh, 'WAIT', 30)
    monkeypatch.setattr(hookrun, '_popen', None)
    assert run(capsys, slow, *GATE)[0] == 0


def test_it_waits_for_the_ingest_of_somebody_else(slow, capsys):
    lock = hookrun._state_dir(slow) / 'claude-code.lock'
    lock.write_text(str(os.getpid()))
    threading.Timer(0.5, lock.unlink).start()
    code, out, _ = run(capsys, slow, *GATE)
    assert code == 0 and WAITING.format(30) in out.err


def test_nothing_is_said_when_there_is_nothing_to_wait_for(slow, monkeypatch, capsys):
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    monkeypatch.setattr(refresh, 'WAIT', 60)
    code, out, _ = run(capsys, slow, *GATE)
    assert code == 0 and out.err == ''


@pytest.mark.parametrize('args', [('today',), ('check', '--max-day', '100000'), ('anomalies',)])
def test_a_report_and_a_plain_check_keep_the_short_limit(slow, capsys, args):
    code, out, _ = run(capsys, slow, *args)
    assert code == 0 and 'waiting' not in out.err and 'still being brought up to date' in out.out


def test_wait_sets_the_limit_for_any_check(slow, capsys):
    code, out, _ = run(capsys, slow, 'check', '--max-day', '100000', '--wait', '20')
    assert code == 0 and WAITING.format(20) in out.err and '1 ok' in out.out


def test_wait_0_answers_a_strict_check_as_soon_as_a_report(slow, capsys):
    code, out, _ = run(capsys, slow, *GATE, '--wait', '0')
    assert code == 4 and 'waiting' not in out.err


def test_experiment_stop_waits_and_keeps_its_result(slow, tmp_path, capsys):
    store = tmp_path / 'experiments.json'
    base = ['experiment', '--store', str(store), '--home', str(slow)]
    assert main([*base, 'start', 'e', '--lever', 'x', '--from', 'now', '--profile', 'agent:claude-code']) == 0
    capsys.readouterr()
    assert main([*base, 'stop', 'e']) == 0
    assert WAITING.format(30) in capsys.readouterr().err and 'result' in ex.find(store, 'e')


def test_ctrl_c_ends_the_wait_and_not_the_ingest(slow, monkeypatch, capsys):
    def interrupted(*a, **kw):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(refresh, 'update', interrupted)
        code, out, _ = run(capsys, slow, *GATE)
    assert code == 130 and 'stopped before an answer' in out.err and out.out == ''


# ---- hooks and status lines --------------------------------------------------------------------------------------------

def test_a_strict_check_in_a_hook_is_not_slower_than_before(slow):
    """A real process with a hook's input on its stdin; without it, the same command waits."""
    code = ("import sys; from tokenscope import refresh; refresh.LIMIT = 0.1; refresh.WAIT = 0.4; "
            "from tokenscope.cli import main; sys.exit(main(sys.argv[1:]))")
    env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_PROJECT_DIR'}

    def strict(text, **more):
        p = subprocess.Popen([sys.executable, '-c', code, *GATE, '--home', str(slow)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, cwd=Path(refresh.__file__).parents[1], env={**env, **more}, text=True)
        if text:
            p.stdin.write(text)
            p.stdin.flush()  # and left open, as agents may do
        err = p.stderr.read()
        p.stdin.close()
        return p.wait(), 'waiting' in err
    lock = hookrun._state_dir(slow) / 'claude-code.lock'
    lock.write_text(str(os.getpid()))
    try:
        assert strict('{"hook_event_name": "Stop"}') == (4, False)
        assert strict('', CLAUDE_PROJECT_DIR='/w') == (4, False)
        assert strict('') == (4, True)  # as from cron or CI: a pipe with nothing in it
    finally:
        lock.unlink()


def test_a_hook_does_not_try_again_what_a_report_gave_up(slow, monkeypatch):
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', '/w')
    args = build_parser().parse_args(GATE)
    assert refresh.patience(args) is None
    monkeypatch.delenv('CLAUDE_PROJECT_DIR')
    assert refresh.patience(args) is not None
    assert only(refresh.update(slow))['state'] == 'running'
    assert only(refresh.update(slow))['state'] == 'running'  # from the note, at once


@pytest.mark.parametrize(('line', 'waits'), [
    ('check --strict', True), ('check', False), ('anomalies --fail-on-anomaly', True), ('anomalies', False), ('experiment stop x', True),
    ('experiment link F-1 --experiment x', True), ('experiment report x', False), ('budgets suggest --write', True), ('budgets suggest', False),
    ('route recommend --quality-target 0.9 --write f', True), ('route recommend --quality-target 0.9', False), ('route simulate p', False),
    ('today', False), ('history', False), ('optimise --status', False), ('outcomes', False)])
def test_which_commands_wait(line, waits):
    assert refresh.decides(build_parser().parse_args(line.split())) is waits
    if waits:
        assert build_parser().parse_args([*line.split(), '--wait', '5']).wait == 5
