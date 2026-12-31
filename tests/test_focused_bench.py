"""benchmarks/focused: the graders behave before any run, and the whole calibration works with a stand-in for `claude` that
writes a transcript and calls no model."""
import json
import os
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
from tokenscope import cli  # noqa: E402

STAND_IN = '''#!{python}
import datetime, json, os, sys
from pathlib import Path
sys.path.insert(0, {bench!r})
import tasks

if sys.argv[1:] == ['--version']:
    print('0.0.0 (stand-in)')
    sys.exit(0)
sys.stdin.read()
session = sys.argv[sys.argv.index('--session-id') + 1]
name = Path.cwd().name.rsplit('-', 1)[0]
answer = 'right'
marker = Path({marker!r})
if name == 'roman':  # right the first time, wrong the second
    answer = 'wrong' if marker.exists() else 'right'
    marker.write_text('seen')
Path('solution.py').write_text(tasks.load(name)[answer]['solution.py'], encoding='utf-8')
prefix = 40000 if os.environ['TOKENSCOPE_ARM'] == 'broad' else 20000
line = dict(type='assistant', sessionId=session, requestId='req-' + session,
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z'),
            message=dict(id='msg-' + session, model='claude-sonnet-5-6', role='assistant',
                         usage=dict(input_tokens=10, cache_read_input_tokens=prefix, cache_creation_input_tokens=90,
                                    output_tokens=50)))
folder = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / 'work'
folder.mkdir(parents=True, exist_ok=True)
(folder / (session + '.jsonl')).write_text(json.dumps(line) + '\\n', encoding='utf-8')
'''

SCREEN_STAND_IN = '''#!{python}
import datetime, json, os, sys
from pathlib import Path
sys.path.insert(0, {bench!r})
import tasks

kind, home = os.environ.get('FAKE_KIND'), Path(os.environ['CLAUDE_CONFIG_DIR'])
if sys.argv[1:] == ['--version']:
    print('0.0.1 (updated)' if kind == 'version' and (home / 'seen-broad-allocate').exists() else '0.0.0 (stand-in)')
    sys.exit(0)
sys.stdin.read()
session = sys.argv[sys.argv.index('--session-id') + 1]
name = Path.cwd().name.rsplit('-', 1)[0]
task = tasks.load(name)
tasks.write(task['right'], '.')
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
line = dict(type='assistant', sessionId=session, requestId='req-' + session,
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z'),
            message=dict(id='msg-' + session, model=model, role='assistant', usage=usage))
folder = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / 'work'
folder.mkdir(parents=True, exist_ok=True)
(folder / (session + '.jsonl')).write_text(json.dumps(line) + '\\n', encoding='utf-8')
'''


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
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stand_in = bin_dir / 'claude'
    stand_in.write_text(STAND_IN.format(python=sys.executable, bench=str(BENCH), marker=str(tmp_path / 'marker')), encoding='utf-8')
    stand_in.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude'))
    monkeypatch.setenv('FOCUSED_STATE', str(tmp_path / 'state'))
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
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stand_in = bin_dir / 'claude'
    stand_in.write_text(SCREEN_STAND_IN.format(python=sys.executable, bench=str(BENCH)), encoding='utf-8')
    stand_in.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude'))
    monkeypatch.setenv('FOCUSED_STATE', str(tmp_path / 'state'))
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
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'claude').write_text(SCREEN_STAND_IN.format(python=sys.executable, bench=str(BENCH)), encoding='utf-8')
    (bin_dir / 'claude').chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude'))
    monkeypatch.setenv('FOCUSED_STATE', str(tmp_path / 'state'))
    monkeypatch.setattr(experiment.tasks, 'validate', lambda name: [])  # covered above
    waits = []

    def run(*flags):
        code = experiment.main(['--confirm-spend', *flags], sleep=waits.append)
        path = tmp_path / 'state' / 'experiment-summary.json'
        return code, json.loads(path.read_text()) if path.exists() else None
    run.waits, run.home = waits, tmp_path / 'state' / 'home'
    return run


def test_experiment_end_to_end(stand_in, capsys):
    code, out = stand_in()
    assert code == 0, capsys.readouterr().out
    assert stand_in.waits == [600] * 3
    [c] = out['report']['comparisons']
    assert (c['paired_tasks'], c['paired_attempts'], c['verdict']) == (36, 72, 'non-inferior within margin')
    assert c['recommended'] and c['cost_ratio']['verdict'] == 'saves' and not out['report']['no_result']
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
def test_a_failed_exposure_check_gives_no_result(stand_in, monkeypatch, capsys, env, blocks, why, first):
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
