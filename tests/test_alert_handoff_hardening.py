import ast
import json
import os
import subprocess
import threading
import time

import pytest

from tokenscope import alert, handoff
from tokenscope.cli import main
from tokenscope.sources import sid8

CFG = alert.DEFAULTS
SHA = 'a' * 40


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
    (data / alert.SETTINGS).write_text('{"auto_file": true}', encoding='utf-8')  # opt-in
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


def test_save_unlinks_tmp_when_the_write_itself_fails(tmp_path, monkeypatch):
    p = tmp_path / alert.STATE
    real = type(p).write_text

    def partial(self, *a, **k):
        real(self, 'partial', encoding='utf-8')  # tmp now exists on disk
        raise OSError('disk full')
    monkeypatch.setattr(type(p), 'write_text', partial)
    alert._save(p, {'a': {'level': 1}})
    assert not list(tmp_path.glob('*.tmp')) and not p.exists()


def test_decide_level_two_drops_to_one_below_soon():
    st = {'level': 2, 'idle': 0}
    assert alert.decide(CFG, st, 110_000, 0) == (None, {'level': 1, 'idle': 0})  # < soon, >= 0.8*soon
    assert alert.decide(CFG, st, 95_000, 0)[1]['level'] == 0  # < 0.8*soon
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, 110_000, 0)[0] is None  # no repeat 'soon'
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, 151_000, 0)[0] == 'now'


def test_decide_rearm_bands():
    soon, hi = CFG['soon'], CFG['now']
    lo = int(soon * 0.8)
    armed = {'level': 2, 'idle': 0}
    assert alert.decide(CFG, armed, lo - 1, 0) == (None, {'level': 0, 'idle': 0})  # below 0.8x soon: full re-arm
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, lo - 1, 0)[1]['level'] == 0
    assert alert.decide(CFG, armed, lo, 0) == (None, {'level': 1, 'idle': 0})  # 0.8x soon..soon: 'now' re-armed only
    assert alert.decide(CFG, armed, soon - 1, 0) == (None, {'level': 1, 'idle': 0})
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, soon, 0)[0] is None  # soon..now: no repeat 'soon'
    assert alert.decide(CFG, armed, soon, 0) == (None, {'level': 2, 'idle': 0})  # still in 'now' state: stay quiet
    assert alert.decide(CFG, {'level': 1, 'idle': 0}, hi, 0)[0] == 'now'


def test_corrupt_state_is_empty(tmp_path):
    p = tmp_path / alert.STATE
    p.write_text('[1,2]')
    assert alert._load(p) == {}
    p.write_text('{oops')
    assert alert._load(p) == {}
    assert sid8('private-id') not in p.read_text()


# ---- handoff.py: pure file reads, never executes anything ------------------------------------------------

def test_write_auto_non_repo(tmp_path):
    t = handoff.write_auto(tmp_path)
    assert t and 'not a readable repository' in t.read_text()
    assert 'never executes git' in t.read_text()


def test_handoff_source_has_no_process_api():
    src = open(handoff.__file__, encoding='utf-8').read()
    tree = ast.parse(src)
    mods = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {(n.module or '').split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {'subprocess', 'pty', 'multiprocessing', 'shlex'} & mods
    for bad in ('os.system', 'os.popen', 'os.exec', 'os.spawn', 'Popen'):
        assert bad not in src


def _fake_repo(path):
    g = path / '.git'
    (g / 'refs' / 'heads').mkdir(parents=True)
    (g / 'HEAD').write_text('ref: refs/heads/main\n')
    (g / 'refs' / 'heads' / 'main').write_text(SHA + '\n')
    return g


def test_head_loose_packed_detached_and_odd_refs(tmp_path):
    g = _fake_repo(tmp_path)
    assert handoff._head(tmp_path) == 'main @ aaaaaaa'
    (g / 'refs' / 'heads' / 'main').unlink()
    assert handoff._head(tmp_path) == 'main @ ?'
    (g / 'packed-refs').write_text(f'# pack-refs\n{"b" * 40} refs/heads/main\n^{"c" * 40}\n')
    assert handoff._head(tmp_path) == 'main @ bbbbbbb'
    (g / 'HEAD').write_text('c' * 40 + '\n')
    assert handoff._head(tmp_path) == 'detached @ ccccccc'
    (g / 'HEAD').write_text('ref: refs/heads/../../../outside\n')
    assert handoff._head(tmp_path).endswith('@ ?')
    (g / 'HEAD').write_text('garbage')
    assert handoff._head(tmp_path) is None


def test_gitdir_file_inside_repo_ok_outside_refused(tmp_path):
    root = tmp_path / 'r'
    (root / 'real').mkdir(parents=True)
    (root / 'real' / 'HEAD').write_text('d' * 40)
    (root / '.git').write_text('gitdir: real\n')
    assert handoff._head(root) == 'detached @ ddddddd'
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 'HEAD').write_text('e' * 40)
    (root / '.git').write_text(f'gitdir: {elsewhere}\n')
    assert handoff._head(root) is None
    assert handoff.write_auto(root) and not (elsewhere / 'info').exists()


def test_recent_files_hint(tmp_path):
    for i, rel in enumerate(['a.txt', 'd1/b.txt', 'd1/d2/c.txt', 'd1/d2/d3/deep.txt', '.hid/x', 'node_modules/y.js',
                             '.hermes-handoff/z.md']):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('x')
        os.utime(f, (1000 + i, 1000 + i))
    assert handoff._recent(tmp_path) == ['d1/d2/c.txt', 'd1/b.txt', 'a.txt']
    for i in range(15):
        (tmp_path / f'n{i}.txt').write_text('x')
    assert len(handoff._recent(tmp_path)) == 10


def test_trap_repo_executes_nothing(tmp_path, monkeypatch):
    repo, marker = tmp_path / 'repo', tmp_path / 'marker'
    repo.mkdir()
    g = _fake_repo(repo)
    evil = f'echo pwned > "{marker.as_posix()}"'
    (g / 'config').write_text(
        f'[core]\n\tfsmonitor = {evil}\n[include]\n\tpath = ../evil.cfg\n[filter "evil"]\n\tclean = {evil}\n'
        f'\tsmudge = {evil}\n\tprocess = {evil}\n[gpg]\n\tprogram = {evil}\n[log]\n\tshowSignature = true\n'
        f'[submodule "s"]\n\tpath = s\n\turl = ../s\n')
    (g / 'config.worktree').write_text(f'[filter "w"]\n\tclean = {evil}\n')
    (repo / '.gitattributes').write_text('* filter=evil\n')
    (repo / '.gitmodules').write_text('[submodule "s"]\n\tpath = s\n\turl = ../s\n')
    (repo / 'a.txt').write_text('x')

    def boom(*a, **k):
        raise AssertionError('process spawned')
    monkeypatch.setattr(subprocess, 'Popen', boom)
    monkeypatch.setattr(os, 'system', boom)
    t = handoff.write_auto(repo)
    assert t and 'main @ aaaaaaa' in t.read_text() and 'a.txt' in t.read_text()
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


def test_exclude_added_once(tmp_path):
    _fake_repo(tmp_path)
    handoff.write_auto(tmp_path)
    handoff.write_auto(tmp_path)
    assert (tmp_path / '.git' / 'info' / 'exclude').read_text().count(handoff.DIR) == 1


def test_cli_handoff_refusal_and_no_ids(tmp_path, capsys):
    assert main(['handoff', '--cwd', str(tmp_path)]) == 0
    assert main(['handoff', '--cwd', str(tmp_path / 'missing')]) == 1


def test_prune_keeps_20_newest_by_mtime_and_skips_symlinks(tmp_path):
    out = tmp_path / handoff.DIR
    out.mkdir()
    for i in range(25):  # name order is the reverse of age: pruning by name would delete the wrong files
        f = out / f'auto-{99 - i:02d}.md'
        f.write_text('x')
        os.utime(f, (1000 + i, 1000 + i))
    (out / 'LATEST.md').write_text('keep')
    victim = tmp_path / 'victim.md'
    victim.write_text('v')
    try:
        (out / 'auto-00.md').symlink_to(victim)
    except OSError:
        pass
    handoff._prune(out)
    kept = sorted(p.name for p in out.glob('auto-*.md') if not p.is_symlink())
    assert kept == sorted(f'auto-{99 - i:02d}.md' for i in range(5, 25))
    assert (out / 'LATEST.md').exists() and victim.exists()
