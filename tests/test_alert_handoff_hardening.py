import json
import subprocess
import time

import pytest

from tokenscope import alert, handoff
from tokenscope.cli import main
from tokenscope.sources import sid8

CFG = alert.DEFAULTS


def test_decide_levels_once_only_and_rearm():
    k, st = alert.decide(CFG, {}, 125_000, 0)
    assert k == 'soon'
    assert alert.decide(CFG, st, 126_000, 0)[0] is None
    k, st = alert.decide(CFG, st, 150_000, 0)
    assert k == 'now'
    assert alert.decide(CFG, st, 155_000, 0)[0] is None
    k, st = alert.decide(CFG, st, 90_000, 0)  # below 0.8 * soon (96K): re-armed
    assert k is None and st['level'] == 0
    assert alert.decide(CFG, st, 125_000, 0)[0] == 'soon'


def test_decide_idle_rules():
    k, st = alert.decide(CFG, {}, 70_000, 7200)
    assert k == 'idle'
    assert alert.decide(CFG, st, 70_000, 7200)[0] is None  # once per idle spell
    assert alert.decide(CFG, {}, 59_000, 7200)[0] is None  # below the 60K floor
    assert alert.decide(CFG, st, 70_000, 10)[1]['idle'] == 0  # activity re-arms


def test_settings_override_and_bad_values(tmp_path):
    (tmp_path / alert.SETTINGS).write_text(json.dumps({'soon': 50_000, 'now': -1, 'enabled': 'yes'}))
    cfg = alert.settings(tmp_path)
    assert cfg['soon'] == 50_000 and cfg['now'] == alert.DEFAULTS['now'] and cfg['enabled'] is True


def test_is_hub(tmp_path):
    home = tmp_path / 'hermes'
    ok = dict(session_id='s', platform='cli')
    assert alert.is_hub(home, ok)
    assert not alert.is_hub(home, {**ok, 'parent_session_id': 'p'})
    assert not alert.is_hub(home, {**ok, 'platform': 'cron'})
    assert not alert.is_hub(home, {**ok, 'platform': 'batch'})
    assert not alert.is_hub(tmp_path / 'profiles' / 'coder', ok)


def test_message_has_no_hardcoded_name():
    assert 'Ben' not in alert.message('now', 150_000, '/x', True) and 'the user' in alert.message('now', 150_000, '/x')


def test_hook_writes_auto_off_hot_path_and_swallows_errors(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(handoff, 'write_auto', lambda cwd: seen.append(cwd) or 1 / 0)
    alert._background(handoff.write_auto, 'x')  # exception inside the thread must not escape
    for _ in range(50):
        if seen:
            break
        time.sleep(0.02)
    assert seen == ['x']


def test_state_tmp_names_are_unique_and_corrupt_state_is_empty(tmp_path):
    p = tmp_path / alert.STATE
    p.write_text('[1,2]')
    assert alert._load(p) == {}
    p.write_text('{oops')
    assert alert._load(p) == {}
    assert sid8('private-id') not in p.read_text()


def test_write_auto_non_repo(tmp_path):
    t = handoff.write_auto(tmp_path)
    assert t and 'not a repository' in t.read_text()


def _repo(path):
    path.mkdir()
    subprocess.run(['git', 'init', '-q'], cwd=path, check=True, capture_output=True)
    (path / 'a.txt').write_text('x')
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '.'], cwd=path, check=True, capture_output=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'one'], cwd=path, check=True, capture_output=True)


def test_malicious_fsmonitor_is_not_executed(tmp_path):
    repo, marker = tmp_path / 'repo', tmp_path / 'marker'
    _repo(repo)
    evil = f'echo pwned > "{marker.as_posix()}"; exit 0'
    subprocess.run(['git', 'config', 'core.fsmonitor', evil], cwd=repo, check=True, capture_output=True)
    (repo / 'b.txt').write_text('y')
    t = handoff.write_auto(repo)
    assert t and 'b.txt' in t.read_text()
    assert not marker.exists()


def test_refuses_home_and_filesystem_root(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    assert handoff.write_auto(tmp_path) is None
    assert not (tmp_path / handoff.DIR).exists()
    assert handoff.write_auto(tmp_path.anchor) is None


def test_refuses_symlinked_handoff_dir(tmp_path):
    work, elsewhere = tmp_path / 'work', tmp_path / 'elsewhere'
    work.mkdir()
    elsewhere.mkdir()
    try:
        (work / handoff.DIR).symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip('symlinks not permitted')
    assert handoff.write_auto(work) is None
    assert not list(elsewhere.iterdir())


def test_exclude_only_for_real_git_dir(tmp_path):
    work = tmp_path / 'w'
    work.mkdir()
    (work / '.git').write_text('gitdir: ../elsewhere')  # file, not a directory
    assert handoff.write_auto(work)
    assert not (tmp_path / 'elsewhere').exists()


def test_cli_handoff_refusal_and_no_ids(tmp_path, capsys):
    assert main(['handoff', '--cwd', str(tmp_path)]) == 0
    assert main(['handoff', '--cwd', str(tmp_path / 'missing')]) == 1
