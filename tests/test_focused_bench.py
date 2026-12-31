"""benchmarks/focused: the graders behave before any run, and the whole calibration works with a stand-in for `claude` that
writes a transcript and calls no model."""
import json
import os
import shlex
import subprocess
import sys
import zoneinfo
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / 'benchmarks' / 'focused'
sys.path.insert(0, str(BENCH))
import calibrate  # noqa: E402
import experiment  # noqa: E402
import tasks  # noqa: E402
from tokenscope import cli, evalharness  # noqa: E402

# The stand-in runs once per attempt, so it loads little: the answers are read from a file that `put_claude` made with tasks.load, and a
# shell says its version. Everything that is tested here runs as it does with the real one.
BEGIN = '''import json, os, sys, time
from pathlib import Path

sys.stdin.read()
session = sys.argv[sys.argv.index('--session-id') + 1]
name = Path.cwd().name.rsplit('-', 1)[0]
answers = json.loads(Path(__file__).with_name('answers.json').read_text(encoding='utf-8'))[name]


def say(model, usage):
    line = dict(type='assistant', sessionId=session, requestId='req-' + session,
                timestamp=time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(now := time.time())) + '.%06dZ' % (now % 1 * 1e6),
                message=dict(id='msg-' + session, model=model, role='assistant', usage=usage))
    folder = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / 'work'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (session + '.jsonl')).write_text(json.dumps(line) + '\\n', encoding='utf-8')


def write(files):
    for file, text in files.items():
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        Path(file).write_text(text, encoding='utf-8')
'''

STAND_IN = '''
answer = 'right'
marker = Path(__file__).with_name('marker')
if name == 'roman':  # right the first time, wrong the second
    answer = 'wrong' if marker.exists() else 'right'
    marker.write_text('seen')
write(answers[answer])
prefix = 40000 if os.environ['TOKENSCOPE_ARM'] == 'broad' else 20000
say('claude-sonnet-5-6', dict(input_tokens=10, cache_read_input_tokens=prefix, cache_creation_input_tokens=90, output_tokens=50))
'''

SCREEN_STAND_IN = '''
kind, home = os.environ.get('FAKE_KIND'), Path(os.environ['CLAUDE_CONFIG_DIR'])
write(answers['right'])
broad = os.environ['TOKENSCOPE_ARM'] == 'broad'
prefix = 40000 if broad else 40000 - int(os.environ.get('FAKE_GAP', 20000))
usage = dict(input_tokens=10, cache_read_input_tokens=prefix, cache_creation_input_tokens=90,
             output_tokens=50 + 100 * len(name) + (2000 if broad else 0))  # focused is cheaper whatever its prompt
seen = home / ('seen-' + os.environ['TOKENSCOPE_ARM'] + '-' + name)
model = 'claude-sonnet-5-6'
block = seen.exists() + 0
seen.parent.mkdir(parents=True, exist_ok=True)
seen.write_text('')
if os.environ['TOKENSCOPE_ARM'] + '.' + name + '.' + str(block) in os.environ.get('FAKE_ODD', '').split(','):  # attempts that differ
    if kind == 'larger':
        usage['cache_read_input_tokens'] = 41000
    elif kind == 'unknown':
        del usage['cache_read_input_tokens']
    elif kind == 'model':
        model = 'claude-opus-5-6'
    elif kind == 'fault':
        sys.exit(1)
say(model, usage)
'''


def put_claude(tmp_path, monkeypatch, body):
    """A `claude` at the front of PATH that does what `body` says, and a state folder of its own."""
    d = tmp_path / 'bin'
    d.mkdir()
    (d / 'claude.py').write_text(BEGIN + body, encoding='utf-8')
    (d / 'answers.json').write_text(json.dumps({n: {k: tasks.load(n)[k] for k in ('right', 'wrong')} for f in tasks.FOLDERS for n in tasks.ids(f)}), encoding='utf-8')
    (d / 'claude').write_text('''#!/bin/sh
if [ "$*" = --version ]; then
    if [ "$FAKE_KIND" = version ] && [ -e "$CLAUDE_CONFIG_DIR/seen-broad-allocate" ]; then echo '0.0.1 (updated)'; else echo '0.0.0 (stand-in)'; fi
    exit 0
fi
''' + f'exec {shlex.quote(sys.executable)} -IS {shlex.quote(str(d / "claude.py"))} "$@"\n', encoding='utf-8')
    (d / 'claude').chmod(0o755)
    monkeypatch.setenv('PATH', f'{d}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude'))
    monkeypatch.setenv('FOCUSED_STATE', str(tmp_path / 'state'))


@pytest.mark.parametrize('name', tasks.ids())
def test_grader_rejects_and_accepts_what_it_must(name):
    assert tasks.validate(name) == []


@pytest.mark.parametrize('name', tasks.ids('screen') + tasks.ids('extra'))
def test_screening_task_grader_rejects_and_accepts_what_it_must(name):
    if 'zoneinfo' in str(tasks.load(name)['start']) and not zoneinfo.available_timezones():
        pytest.skip('no time zone database (Windows without tzdata); the tasks run on Linux and macOS')
    assert tasks.validate(name) == []


def test_screening_tasks_are_new_multi_file_projects():
    assert not set(tasks.ids('screen')) & set(tasks.ids())
    assert all(len(tasks.load(n)['start']) > 2 and 'solution.py' not in tasks.load(n)['start'] for n in tasks.ids('screen'))


def test_there_are_twenty_calibration_tasks_with_different_prompts():
    assert len(tasks.ids()) == len({tasks.load(n)['prompt'] for n in tasks.ids()}) == 20


def test_without_confirm_spend_nothing_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('FOCUSED_STATE', str(tmp_path / 'state'))
    monkeypatch.setattr(calibrate.tasks, 'validate', lambda name: [])
    assert calibrate.main([]) == 0 and 'nothing was run' in capsys.readouterr().out
    assert not (tmp_path / 'state').exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='the stand-in agent is a script with a shebang line')
def test_calibration_end_to_end(tmp_path, monkeypatch, capsys):
    put_claude(tmp_path, monkeypatch, STAND_IN)
    monkeypatch.setattr(calibrate.tasks, 'validate', lambda name: [])  # covered above
    assert calibrate.main(['--confirm-spend']) == 0, capsys.readouterr().out
    out = json.loads((tmp_path / 'state' / 'calibration-summary.json').read_text())
    assert (out['attempts'], out['passed'], out['cost_unknown'], out['disagreement']) == (40, 39, 0, 0.05)
    assert out['tasks_for_full_run'] == 56 and out['too_easy'] and out['models'] == ['claude-sonnet-5-6']
    assert out['mean_first_prompt'] == 40100 and out['mean_calls'] == 1  # one session an attempt, no other attempt's calls
    assert 'the focused arm loads 20,000 fewer tokens' in capsys.readouterr().out
    assert not list(BENCH.glob('.suite-*'))


@pytest.mark.skipif(sys.platform == 'win32', reason='the stand-in agent is a script with a shebang line')
def test_screen_runs_the_new_tasks_twice(tmp_path, monkeypatch, capsys):
    put_claude(tmp_path, monkeypatch, SCREEN_STAND_IN)
    monkeypatch.setattr(calibrate.tasks, 'validate', lambda name: [])
    assert calibrate.main(['--screen', '--confirm-spend']) == 0, capsys.readouterr().out
    out = json.loads((tmp_path / 'state' / 'screen-1-summary.json').read_text())
    assert (out['attempts'], out['passed']) == (12, 12) and set(out['failed_by_task'].values()) == {0}
    (tmp_path / 'state' / 'home' / 'tokenscope' / 'eval' / 'screen-1.json').unlink()  # as after an interrupted run
    capsys.readouterr()
    assert calibrate.main(['--screen', '--confirm-spend']) == 1 and '--run-id' in capsys.readouterr().out


def test_the_committed_experiment_is_the_one_the_code_describes():
    suite, exp = experiment.definitions()
    assert json.loads((BENCH / 'suite.json').read_text()) == suite
    assert json.loads((BENCH / 'experiment.json').read_text()) == exp
    assert len(suite['tasks']) == 36 and 'refunds' not in experiment.names() and exp['margin'] == 0.1
    assert len({tasks.load(n)['prompt'] for n in experiment.names()}) == 36


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """The comparison with a stand-in for `claude`: returns run(*flags) -> (exit code, summary or None)."""
    if sys.platform == 'win32':
        pytest.skip('the stand-in agent is a script with a shebang line')
    put_claude(tmp_path, monkeypatch, SCREEN_STAND_IN)
    monkeypatch.setattr(experiment.tasks, 'validate', lambda name: [])  # covered above
    waits = []

    def run(*flags):
        code = experiment.main(['--confirm-spend', *flags], sleep=waits.append)
        path = tmp_path / 'state' / 'experiment-summary.json'
        return code, json.loads(path.read_text()) if path.exists() else None
    run.waits, run.home = waits, tmp_path / 'state' / 'home'
    return run


@pytest.fixture
def warm(stand_in, monkeypatch):
    """Each attempt and its check still run as scripts in a process of their own, but forked from a Python that has their imports loaded
    (tests/warm_python.py). That processes are started as the harness starts them is tested by the calibration and by the arm-blocks of
    test_another_model_version_or_many_faults_stop_after_the_first_arm_block, which do without this."""
    host = subprocess.Popen([sys.executable, str(ROOT / 'tests' / 'warm_python.py'), str(BENCH), 'run_task', 'tasks'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def run(argv, cwd, env, timeout, show):
        assert argv[0] == 'python3'
        host.stdin.write(json.dumps(dict(argv=argv[1:], cwd=cwd, env=env)) + '\n')
        host.stdin.flush()
        run.scripts.append(argv[1])
        return int(host.stdout.readline()), None
    run.scripts = []
    monkeypatch.setattr(evalharness, '_exec', run)
    yield run
    host.communicate()


def test_experiment_end_to_end(stand_in, warm, capsys):
    code, out = stand_in()
    assert code == 0, capsys.readouterr().out
    assert stand_in.waits == [600] * 3
    assert warm.scripts == ['run_task.py', 'grade.py'] * 144
    [c] = out['report']['comparisons']
    assert (c['paired_tasks'], c['paired_attempts'], c['verdict']) == (36, 72, 'non-inferior within margin')
    assert c['recommended'] and c['cost_ratio']['verdict'] == 'saves' and not out['report']['no_result']
    assert {arm: x['types']['python-fix']['pass_rate'] for arm, x in out['report']['arms'].items()} == dict(broad=1, focused=1)  # the grader ran, and accepted
    assert out['first_prompt'] == dict(pairs=72, unknown=0, smaller=72, mean_gap=20000, ok=True)
    assert [c['state'] for c in out['report']['conditions']] == ['met'] * 5
    capsys.readouterr()
    assert cli.main(['compress-experiment', 'report', 'focused-146', '--home', str(stand_in.home)]) == 0
    text = capsys.readouterr().out
    assert 'recommendation for python-fix: focused' in text and 'no result about the treatment' not in text


@pytest.mark.parametrize('env, blocks, why, first', [
    (dict(FAKE_GAP='1000'), 1, 'the gap is too small: 1,000 tokens on average', dict(unknown=36, smaller=36, mean_gap=1000)),
    (dict(FAKE_ODD='focused.wrap.1', FAKE_KIND='larger'), 2, '1 the wrong way round', dict(unknown=0, smaller=71, mean_gap=19708)),
    (dict(FAKE_ODD='focused.wrap.0', FAKE_KIND='unknown'), 1, 'first prompt unknown for 37 of 72 pairs', dict(unknown=37, smaller=35, mean_gap=20000)),
])
def test_a_failed_exposure_check_gives_no_result(stand_in, warm, monkeypatch, capsys, env, blocks, why, first):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    code, out = stand_in()
    text = capsys.readouterr().out
    assert code == 1
    assert len(list((stand_in.home / 'tokenscope' / 'eval').glob('focused-146.*.json'))) == 2 * blocks  # stopped after block 0, or not at all
    assert out['report']['recommendations'] == {'python-fix': None} and not out['report']['comparisons'][0]['recommended']
    assert out['first_prompt'] == dict(pairs=72, ok=False, **first)
    if env.get('FAKE_KIND') == 'larger':  # the figures alone would have recommended it
        assert out['report']['comparisons'][0]['cost_ratio']['verdict'] == 'saves'
    assert cli.main(['compress-experiment', 'report', 'focused-146', '--home', str(stand_in.home)]) == 4
    alone = capsys.readouterr().out
    for t in (text[text.index('no result about the treatment'):], alone):
        assert t.startswith('no result about the treatment') and why in t[:t.index('tokenscope compress-experiment report')]
        assert 'no recommendation for python-fix' in t and 'recommendation for python-fix: focused' not in t


@pytest.mark.parametrize('env, why', [
    (dict(FAKE_KIND='model', FAKE_ODD='broad.wrap.0'), 'seen claude-opus-5-6 in 1, claude-sonnet-5-6 in 35 of 36 attempts'),
    (dict(FAKE_KIND='version'), 'seen 0.0.0 (stand-in) in 1, 0.0.1 (updated) in 35 of 36 attempts'),
    # at most 3% of 144 attempts is 4
    (dict(FAKE_KIND='fault', FAKE_ODD=','.join(f'broad.{n}.0' for n in ('allocate', 'bounds', 'brackets', 'bucket', 'column'))), '5 of 36 attempts')])
def test_another_model_version_or_many_faults_stop_after_the_first_arm_block(stand_in, monkeypatch, capsys, env, why):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    code, out = stand_in()
    text = capsys.readouterr().out
    assert code == 1 and why in text and 'stopped after 1 of 4 arm-blocks' in text
    assert len(list((stand_in.home / 'tokenscope' / 'eval').glob('focused-146.*.json'))) == 1
    assert out['report']['no_result'] and out['report']['recommendations'] == {'python-fix': None}


def fake_runs(monkeypatch, after=lambda n: None):
    """Arm-blocks that cost no time: every attempt is answered and passes. `after(n)` is called when the nth is stored."""
    from tokenscope import compressexp as cx, evalharness as ev
    made = []

    def run_suite(home, sp, label, run_id, extra_env, version_cmd, **kw):
        t = 1_700_000_000 + 10_000 * len(made)
        made.append(run_id)
        attempts = [dict(task=n, attempt=1, passed=True, reason='passed', started_at=t + 60.0 * i, ended_at=t + 60.0 * i + 50, exit_code=0,
                         agent_version=ev.agent_version(version_cmd, BENCH, dict(os.environ)), fault=False, cost=dict(
                             status='known', weighted=(9000.0 if label == 'broad' else 5000.0) + 37 * i, ttfc_s=[], calls=1, failed_calls=0, models=['claude-sonnet-5-6'],
                             first_prompt_tokens=40000 if label == 'broad' else 20000)) for i, n in enumerate(experiment.names())]
        m = dict(version=1, run_id=run_id, suite='focused-146', suite_sha256=ev.suite_hash(ev.load_suite(sp)), label=label, attribution=ev.ATTRIBUTION,
                 env={k: cx.hashlib.sha256(v.encode()).hexdigest() for k, v in extra_env.items()}, started_at=t, ended_at=t, started='x', ended='y',
                 pricing=ev.pricing.record({}, ['agent:claude-code']), attempts=attempts)
        ev.eval_dir(home).mkdir(parents=True, exist_ok=True)
        (ev.eval_dir(home) / f'{run_id}.json').write_text(json.dumps(m), encoding='utf-8')
        after(len(made))
    monkeypatch.setattr(ev, 'run_suite', run_suite)
    monkeypatch.setattr(ev, 'VERSION_PAUSE', 0)
    return made


def claude_says(tmp_path, text):
    (tmp_path / 'bin' / 'claude').write_text(f'#!/bin/sh\n{text}\n', encoding='utf-8')


def test_a_note_cut_off_by_a_full_disk_does_not_lose_the_finished_runs(stand_in, tmp_path, monkeypatch, capsys):
    """The version was also kept in a file of its own, written at every start. Empty, it read as another version: only --restart
    was left, which throws the finished runs away."""
    made = fake_runs(monkeypatch, after=lambda n: n == 2 and (_ for _ in ()).throw(KeyboardInterrupt()))
    claude_says(tmp_path, 'echo 1.0')
    with pytest.raises(KeyboardInterrupt):
        stand_in()
    (tmp_path / 'state' / 'experiment-version').write_text('')
    code, out = stand_in()
    assert code == 0, capsys.readouterr().out
    assert len(made) == 4 and out['agent_version'] == '1.0' and out['report']['recommendations']['python-fix']


def test_the_report_can_be_made_again_after_an_update_and_an_unfinished_experiment_cannot_go_on(stand_in, tmp_path, monkeypatch, capsys):
    made = fake_runs(monkeypatch, after=lambda n: n == 2 and (_ for _ in ()).throw(KeyboardInterrupt()))
    claude_says(tmp_path, 'echo 1.0')
    with pytest.raises(KeyboardInterrupt):
        stand_in()
    claude_says(tmp_path, 'echo 1.1')
    assert stand_in()[0] == 1 and len(made) == 2
    text = capsys.readouterr().out
    assert 'the agent is version 1.1; this experiment started with 1.0' in text and '--restart' not in text  # going back to 1.0 loses nothing
    claude_says(tmp_path, 'echo 1.0')
    assert stand_in()[0] == 0 and len(made) == 4
    claude_says(tmp_path, 'echo 1.1')
    (tmp_path / 'state' / 'experiment-summary.json').unlink()
    code, out = stand_in()
    assert code == 0 and len(made) == 4 and out['agent_version'] == '1.0'


def test_a_version_command_that_fails_starts_nothing_and_says_so(stand_in, tmp_path, monkeypatch, capsys):
    made = fake_runs(monkeypatch)
    claude_says(tmp_path, 'exit 1')
    assert stand_in() == (1, None) and not made and 'version cannot be read' in capsys.readouterr().out


def test_only_a_run_that_was_cut_off_is_told_to_restart(stand_in, tmp_path, monkeypatch, capsys):
    from tokenscope import outcomes
    outcomes.record_outcome(stand_in.home, 'focused-146.broad.b0.allocate.1', True, kind='eval', start=1.0, end=2.0,
                            labels=dict(suite='focused-146', run='focused-146.broad.b0', task='allocate', attempt='1', config='broad'))
    claude_says(tmp_path, 'echo 1.0')
    assert stand_in() == (1, None)
    assert 'focused-146.broad.b0 was cut off' in capsys.readouterr().out


def test_calibration_and_experiment_do_not_run_side_by_side(stand_in, monkeypatch, capsys):
    """Every attempt clears the work folder that both use."""
    made = fake_runs(monkeypatch)
    with experiment.compressexp.only_copy(stand_in.home, 'focused-146'):
        for flags in ([], ['--screen']):
            assert calibrate.main(['--confirm-spend', *flags]) == 1
            assert 'experiment focused-146 is already running' in capsys.readouterr().out
        assert stand_in() == (1, None) and 'experiment focused-146 is already running' in capsys.readouterr().out
    during = []
    monkeypatch.setattr(calibrate, 'probe', lambda state, stamp: during.append(stand_in()) or dict(broad=None, focused=None))
    assert calibrate.main(['--confirm-spend']) == 1 and during == [(1, None)] and not made
    assert 'the calibration of focused-146 is already running' in capsys.readouterr().out
    assert stand_in()[0] == 0 and len(made) == 4  # and it is free again
