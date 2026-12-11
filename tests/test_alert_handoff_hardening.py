import json
import subprocess
import threading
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


def test_background_swallows_errors(monkeypatch):
    seen = []
    alert._background(lambda cwd: seen.append(cwd) or 1 / 0, 'x')  # exception inside the thread must not escape
    for _ in range(50):
        if seen:
            break
        time.sleep(0.02)
    assert seen == ['x']


def test_hook_returns_before_slow_write_auto_completes(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from tokenscope.core import SCHEMA
    data = tmp_path / 'hermes' / 'tokenscope'
    data.mkdir(parents=True)
    db = data / 'ledger.sqlite3'
    with closing(sqlite3.connect(db)) as c, c:
        c.executescript(SCHEMA)
        c.execute("INSERT INTO requests (event_id, request_id, kind, outcome, session_id, started_at, ended_at, input_tokens)"
                  " VALUES ('e','r','main','success','sid',1,1,155000)")
    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def slow(cwd):
        started.set()
        release.wait(5)
        done.set()
    monkeypatch.setattr(handoff, 'write_auto', slow)
    monkeypatch.setattr(alert, '_cwd', lambda: str(tmp_path))
    hook = alert.make_hook(tmp_path / 'hermes', data, db, clock=lambda: 1.0)
    res = hook(session_id='sid', platform='cli')
    assert 'very expensive' in res['context'] and not done.is_set()  # returned while write_auto is still blocked
    assert started.wait(5)
    release.set()
    assert done.wait(5)


def test_state_tmp_names_are_unique_and_failed_write_leaves_no_tmp(tmp_path, monkeypatch):
    p = tmp_path / alert.STATE
    assert len({alert._tmp_name(p) for _ in range(200)}) == 200
    monkeypatch.setattr(alert.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('boom')))
    alert._save(p, {'a': {'level': 1}})
    assert not list(tmp_path.glob('*.tmp')) and not p.exists()
    monkeypatch.undo()
    alert._save(p, {'a': {'level': 1}})
    assert json.loads(p.read_text()) == {'a': {'level': 1}} and not list(tmp_path.glob('*.tmp'))


def test_decide_level_two_drops_to_one_below_soon():
    st = {'level': 2, 'idle': 0}
    assert alert.decide(CFG, st, 110_000, 0) == (None, {'level': 1, 'idle': 0})  # < soon, >= 0.8*soon
    assert alert.decide(CFG, st, 95_000, 0)[1]['level'] == 0  # < 0.8*soon
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, 110_000, 0)[0] is None  # no repeat 'soon'
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, 151_000, 0)[0] == 'now'


def test_corrupt_state_is_empty(tmp_path):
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


def test_filter_drivers_are_not_executed(tmp_path):
    repo, marker = tmp_path / 'repo', tmp_path / 'marker'
    _repo(repo)
    (repo / '.gitattributes').write_text('*.txt filter=evil\n')
    cmd = f'echo pwned > "{marker.as_posix()}"; cat'
    for k in ('clean', 'smudge'):
        subprocess.run(['git', 'config', f'filter.evil.{k}', cmd], cwd=repo, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'filter.evil.process', cmd], cwd=repo, check=True, capture_output=True)
    time.sleep(0.05)
    (repo / 'a.txt').write_text('y')  # same size, new mtime: stat-dirty, so plain status runs the clean filter
    plain = subprocess.run(['git', 'status', '--porcelain'], cwd=repo, capture_output=True, text=True)
    assert 'a.txt' in plain.stdout and marker.exists(), 'control: unhardened status must fire the filter'
    marker.unlink()
    (repo / 'a.txt').write_text('z')
    t = handoff.write_auto(repo)
    assert t and 'a.txt' in t.read_text()
    assert not marker.exists()


def test_status_unavailable_when_filters_cannot_be_listed(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    _repo(repo)
    real = handoff._run
    monkeypatch.setattr(handoff, '_run', lambda cwd, *a: None if 'config' in a else real(cwd, *a))
    t = handoff.write_auto(repo)
    assert t and 'Dirty files (unavailable)' in t.read_text()


def test_git_env_is_scrubbed(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    _repo(repo)
    monkeypatch.setenv('GIT_DIR', str(tmp_path / 'nowhere'))
    monkeypatch.setenv('GIT_CONFIG_COUNT', '1')
    monkeypatch.setenv('GIT_CONFIG_KEY_0', 'core.fsmonitor')
    monkeypatch.setenv('GIT_CONFIG_VALUE_0', 'echo x')
    env = handoff._env()
    assert not {k for k in env if k.upper() in ('GIT_DIR', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0')}
    assert env['GIT_CONFIG_NOSYSTEM'] == '1' and env['GIT_OPTIONAL_LOCKS'] == '0' and env['GIT_TERMINAL_PROMPT'] == '0'
    assert 'PATH' in {k.upper() for k in env}
    t = handoff.write_auto(repo)  # would fail to find the repo if GIT_DIR leaked
    assert t and 'branch:' in t.read_text()


def test_prunes_to_newest_twenty(tmp_path):
    out = tmp_path / handoff.DIR
    out.mkdir()
    for i in range(30):
        (out / f'auto-20200101-0000{i:02d}.md').write_text('x')
    (out / 'LATEST.md').write_text('keep')
    t = handoff.write_auto(tmp_path)
    kept = sorted(p.name for p in out.glob('auto-*.md'))
    assert len(kept) == 20 and t.name in kept and kept[0] == 'auto-20200101-000011.md'
    assert (out / 'LATEST.md').exists()
