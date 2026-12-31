"""#196: a project is the folder of its repository, under a keyed hash, not the lower-case name of a folder.

Folders are made in tmp_path; `/gone/...` is never there. The home folder is tmp_path / 'user', so no test looks at a real one.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
import test_findings
import test_history as th
from synthetic_homes import Home, scenario
from test_json_schemas import SCHEMAS, check
from test_measurement_integrity import Ledger, usage

from tokenscope import (anomalies, attrib, cachebust, dashboard_data, demo, experiment as ex, history, optimise as op, projects, sdk, sources,
                        tasks)
from tokenscope.cli import main
from tokenscope.projects import Folders

NOW = 1_790_000_000.0
SAME = ('/gone/customer-a/backend', '/gone/customer-b/backend', '/gone/customer-b/Backend')


@pytest.fixture(autouse=True)
def _user(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'user'))


def at(folders, cwd=None, root=None):
    return folders.project(dict(cwd=cwd and str(cwd), root=root and str(root)))


def repository(folder):
    (folder / '.git').mkdir(parents=True)
    return folder


def worktree(repo, folder, gitdir=None):
    """What `git worktree add` leaves: a .git file in the worktree, and commondir in the repository's folder for it."""
    admin = repo / '.git' / 'worktrees' / folder.name
    admin.mkdir(parents=True)
    (admin / 'commondir').write_text('../..\n', encoding='utf-8')
    folder.mkdir(parents=True)
    (folder / '.git').write_text(f'gitdir: {gitdir or admin.as_posix()}\n', encoding='utf-8')
    return folder


def home_with(home, sessions, n=2):
    """A Hermes home with n calls in each session: {id: folder}, or (folder, profile)."""
    by = {}
    for sid, where in sessions.items():
        folder, profile = where if isinstance(where, tuple) else (where, 'default')
        by.setdefault(profile, []).append((sid, str(folder)))
    for profile, rows in by.items():
        d = home if profile == 'default' else home / 'profiles' / profile
        d.mkdir(parents=True, exist_ok=True)
        led = Ledger(home, profile)
        for i, (sid, _) in enumerate(rows):
            for k in range(n):
                led.ok(sid, NOW - 3600 + 60 * i + k, usage(1000 + i, 0, 0))
        led.write()
        with closing(sqlite3.connect(d / 'state.db')) as db, db:
            db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
            db.executemany('INSERT INTO sessions (id, cwd) VALUES (?, ?)', rows)
    return home


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr('time.time', lambda: NOW)


def cli(capsys, *args, code=0):
    capsys.readouterr()
    assert main([str(a) for a in args]) == code, capsys.readouterr()
    return capsys.readouterr().out


def report(capsys, name, home, *args):
    d = json.loads(cli(capsys, name, '--home', home, '--json', *args))
    schema = SCHEMAS / f"{dict(optimise='recommendations').get(name, name)}.json"
    if schema.exists():
        assert not check(schema, d)
    return d


# ---- which folder a session's project is -------------------------------------------------------------------------------

def test_folders_with_one_name_are_one_project_each():
    folders = Folders()
    found = [at(folders, p) for p in SAME]
    # on macOS nothing says how a disk that is not there treats capitals, so its usual way counts
    assert len({p.id for p in found}) == (3 if sys.platform != 'darwin' else 2)
    assert [p.name for p in found] == ['backend', 'backend', 'Backend']
    assert not any(p.found for p in found) and at(folders, SAME[0] + '/') == found[0] == at(folders, root=SAME[0])


def test_a_repository_its_worktrees_and_its_subfolders_are_one_project(tmp_path):
    repo = repository(tmp_path / 'w' / 'TokenScope')
    (repo / 'src' / 'deep').mkdir(parents=True)
    inside = worktree(repo, repo / '.claude' / 'worktrees' / 'fix-1')
    beside = worktree(repo, tmp_path / 'elsewhere' / 'fix-2')
    (beside / 'src').mkdir()
    relative = worktree(repo, tmp_path / 'fix-3', gitdir='../w/TokenScope/.git/worktrees/fix-3')
    folders = Folders()
    found = {at(folders, p) for p in (repo, repo / 'src' / 'deep', inside, beside, beside / 'src', relative)}
    assert len(found) == 1 and found.pop()[1:] == ('TokenScope', True, False)
    assert at(folders, beside / 'src', root=beside).id == at(folders, repo).id  # as Hermes records a worktree
    assert at(folders, repository(tmp_path / 'v' / 'TokenScope')).id != at(folders, repo).id


@pytest.mark.skipif(not shutil.which('git'), reason='needs git')
def test_worktrees_as_git_itself_makes_them(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false', *map(str, args)],
                       check=True, capture_output=True, env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull})
    repo, bare = tmp_path / 'repo', tmp_path / 'project' / '.bare'
    git('init', repo)
    git('-C', repo, 'commit', '--allow-empty', '-m', 'x')
    git('-C', repo, 'worktree', 'add', tmp_path / 'wt')
    git('clone', '--bare', repo, bare)
    git('-C', bare, 'worktree', 'add', tmp_path / 'project' / 'topic')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('git was run'))
    folders = Folders()
    assert at(folders, repo) == at(folders, tmp_path / 'wt') and at(folders, repo).name == 'repo'
    assert at(folders, tmp_path / 'project' / 'topic').name == 'project'  # the folder that keeps a bare repository


def test_a_removed_worktree_is_told_by_its_repository_or_by_its_path(tmp_path):
    repo, folders = repository(tmp_path / 'app'), Folders()
    assert at(folders, repo / '.claude' / 'worktrees' / 'old' / 'src')[:3] == at(folders, repo)[:3]
    assert at(folders, repo / '.claude' / 'worktrees' / 'old').gone and not at(folders, repo).gone
    # nothing of it is here: the path alone still says it, and `found` says that no folder was seen
    top = at(folders, '/gone/TokenScope')
    for path in ('/gone/TokenScope/.claude/worktrees/fix-1', '/gone/TokenScope/.worktrees/fix-1/src',
                 '/gone/TokenScope/.claude/worktrees/a/.claude/worktrees/b'):
        assert at(folders, path) == top == at(folders, root=path)
    assert not top.found and top.gone
    # one kept outside its repository cannot be told from a project of its own
    assert at(folders, tmp_path / 'app-fix').id != at(folders, repo).id and not at(folders, tmp_path / 'app-fix').found


def test_a_worktree_whose_repository_moved_still_names_it(tmp_path):
    lost = tmp_path / 'wt'
    lost.mkdir()
    (lost / '.git').write_text('gitdir: /gone/app/.git/worktrees/wt\n', encoding='utf-8')
    folders = Folders()
    assert at(folders, lost).name == 'app' and (os.name == 'nt' or at(folders, lost).id == at(folders, '/gone/app').id)


def test_a_submodule_and_a_folder_with_an_odd_git_file_are_told_apart(tmp_path):
    repo = repository(tmp_path / 'app')
    (repo / '.git' / 'modules' / 'lib').mkdir(parents=True)
    (repo / 'lib').mkdir()
    (repo / 'lib' / '.git').write_text('gitdir: ../.git/modules/lib\n', encoding='utf-8')
    (repo / 'odd').mkdir()
    (repo / 'odd' / '.git').write_bytes(b'\xff\x00 nonsense')
    folders = Folders()
    assert at(folders, repo / 'lib').name == 'lib' and at(folders, repo / 'odd') == at(folders, repo)


def test_the_home_folder_is_no_project_even_as_a_repository(tmp_path):
    user = repository(tmp_path / 'user')
    (user / 'notes').mkdir()
    folders = Folders()
    for where in (dict(cwd=user), dict(root=user), dict(cwd=f'{user}/'), dict(), dict(cwd='  ')):
        assert at(folders, **where) == projects.NONE, where
    assert at(folders, user / 'notes', root=user).name == 'notes' and at(folders, user / 'notes').name == 'notes'
    assert folders.project(None) == projects.MISSING


def test_capitals_count_except_where_the_filesystem_folds_them(tmp_path, monkeypatch):
    (tmp_path / 'App').mkdir()
    folds = (tmp_path / 'aPP').exists()
    folders = Folders()
    assert (at(folders, tmp_path / 'App').id == at(folders, tmp_path / 'app').id) is folds
    assert at(folders, 'C:\\W\\App').id == at(folders, 'c:/w/app').id and at(folders, 'C:\\W\\App').name == 'App'
    monkeypatch.setattr(Folders, '_folds', staticmethod(lambda up, name, otherwise: True))
    folders = Folders()
    assert at(folders, '/gone/App').id == at(folders, '/GONE/app').id


@pytest.mark.skipif(os.name == 'nt', reason='making a link needs a privilege')
def test_a_link_to_a_folder_is_that_folder(tmp_path):
    repo, folders = repository(tmp_path / 'app'), Folders()
    (tmp_path / 'link').symlink_to(repo)
    assert at(folders, tmp_path / 'link' / 'src').id == at(folders, repo).id


def test_only_git_files_are_opened_and_a_network_path_is_never_looked_at(tmp_path, monkeypatch):
    repo = repository(tmp_path / 'app')
    (tmp_path / 'wt').mkdir()
    (tmp_path / 'wt' / '.git').write_text('gitdir: //server/share/app/.git/worktrees/wt\n', encoding='utf-8')
    seen, opened, real = [], [], open
    with monkeypatch.context() as patch:
        for name in ('stat', 'lstat'):
            patch.setattr(os, name, lambda p, *a, _f=getattr(os, name), **k: (seen.append(str(p)), _f(p, *a, **k))[1])
        patch.setattr('builtins.open', lambda p, *a, **k: (opened.append(Path(p).name), real(p, *a, **k))[1])
        folders = Folders()
        found = [at(folders, p) for p in (repo / 'src', tmp_path / 'wt', '\\\\server\\share\\x', '//server/share/y', 'relative/z')]
    assert len({p.id for p in found}) == 5 and found[1].name == 'app'
    assert seen and not [p for p in seen if 'server' in p or 'relative' in p] and opened == ['.git']


@pytest.mark.parametrize('odd', [5, b'/w/x', '/w/\0x', '/w/\ud800', '/', 'C:\\', '/w/' + 'x' * 5000, '//', '.'])
def test_a_folder_that_is_no_usable_path_does_not_stop_a_report(odd):
    assert isinstance(Folders().project(dict(cwd=odd, root=None)), projects.Project)


# ---- the key -----------------------------------------------------------------------------------------------------------

def files(home):
    return {p for p in home.rglob('*') if not p.name.endswith(('-shm', '-wal'))}  # SQLite makes and removes those


def test_the_key_is_made_by_what_writes_and_never_by_a_report(tmp_path, capsys, clock):
    home = home_with(tmp_path / 'h', dict(a=SAME[0], b=SAME[1]))
    before = files(home)
    for name in ('projects', 'sessions', 'today', 'optimise', 'anomalies', 'history'):
        report(capsys, name, home)
    d = report(capsys, 'projects', home)
    assert [p['project_id'] for p in d['projects']] == [None, None] and len({p['project'] for p in d['projects']}) == 2
    assert 'hold for this report only' in cli(capsys, 'projects', '--home', home)
    assert files(home) == before
    cli(capsys, 'history', 'update', '--home', home)
    key = home / 'tokenscope' / projects.KEY_FILE
    assert len(key.read_bytes()) == 32 and (os.name == 'nt' or key.stat().st_mode & 0o077 == 0)
    d = report(capsys, 'projects', home)
    assert d == report(capsys, 'projects', home) and all(p['project_id'] for p in d['projects'])
    assert 'hold for this report only' not in cli(capsys, 'projects', '--home', home)
    cachebust.set_enabled(home / 'tokenscope', True)
    cachebust.forget(home / 'tokenscope', home / 'tokenscope' / 'ledger.sqlite3')
    assert report(capsys, 'projects', home) == d  # `cachebust off` deletes its own key


def test_an_ingest_makes_the_key_and_a_dry_run_does_not(tmp_path, capsys):
    root, home = tmp_path / 'claude' / 'projects', tmp_path / 'h'
    (root / 'x').mkdir(parents=True)
    (root / 'x' / 's.jsonl').write_text(json.dumps(dict(
        type='assistant', sessionId='s', cwd='/gone/x', timestamp=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600)), requestId='r',
        message=dict(id='m', model='m', usage=dict(input_tokens=1, output_tokens=1)))) + '\n', encoding='utf-8')
    os.utime(root / 'x' / 's.jsonl', (time.time() - 3600,) * 2)  # nothing is being written to it
    args = 'ingest', 'claude-code', '--home', home, '--claude-dir', root
    cli(capsys, *args, '--dry-run')
    assert not (home / 'tokenscope' / projects.KEY_FILE).exists()
    assert 'written 1' in cli(capsys, *args)
    assert (home / 'tokenscope' / projects.KEY_FILE).exists()


def test_a_home_that_cannot_hold_a_key_still_tells_projects_apart(tmp_path, capsys, clock, monkeypatch):
    home = home_with(tmp_path / 'h', dict(a=SAME[0], b=SAME[1]))

    def refuse(*args, **kw):
        raise PermissionError
    monkeypatch.setattr(projects, 'load_key', refuse)
    assert not projects.make_key(home)
    assert len(report(capsys, 'projects', home)['projects']) == 2
    history.roll(home / 'tokenscope' / 'ledger.sqlite3', now=NOW)
    assert th.sql(th.store(home), 'SELECT DISTINCT project FROM session') == [(None,)]  # not one that would match nothing


def test_the_profiles_of_a_home_share_its_key(tmp_path, capsys, clock):
    home = home_with(tmp_path / 'h', dict(a=SAME[0], b=(SAME[0], 'coder'), c=(SAME[1], 'coder')))
    coder = home / 'profiles' / 'coder'
    history.roll(coder / 'tokenscope' / 'ledger.sqlite3', now=NOW)  # as the plugin does inside a profile
    assert (home / 'tokenscope' / projects.KEY_FILE).exists() and not (coder / 'tokenscope' / projects.KEY_FILE).exists()
    d = report(capsys, 'projects', home)
    assert sorted(p['sessions'] for p in d['projects']) == [1, 2]
    assert {p['project_id'] for p in report(capsys, 'projects', coder)['projects']} == {p['project_id'] for p in d['projects']}


def test_a_demo_has_no_key(tmp_path):
    out = tmp_path / 'demo'
    (out / 'tokenscope').mkdir(parents=True)
    demo.generate(out)
    assert not (out / 'tokenscope' / projects.KEY_FILE).exists() and f'tokenscope/{projects.KEY_FILE}' in demo.MANIFEST


# ---- every report means the same project -------------------------------------------------------------------------------

@pytest.fixture
def three(tmp_path, capsys, clock):
    """A home with a key whose sessions a, b and c ran in three folders of one name, and t in a worktree of a's."""
    home = home_with(tmp_path / 'h', dict(zip('abc', SAME), t=SAME[0] + '/.claude/worktrees/x'))
    assert projects.make_key(home)
    return home


def test_every_report_uses_one_identifier_and_shows_no_path(three, capsys, tmp_path):
    d = report(capsys, 'projects', three)
    ids = {p['project_id'] for p in d['projects']}
    assert len(ids) == 3 and sorted(p['sessions'] for p in d['projects']) == [1, 1, 2] and d['path_only_sessions'] == 4
    assert all(p['project'] == f"{p['project'].split('~')[0]}~{p['project_id'][:8]}" for p in d['projects'])
    text = cli(capsys, 'projects', '--home', three)
    assert all(p['project'] in text for p in d['projects']) and '4 sessions ran in folders that are not on this disk' in text
    sessions = report(capsys, 'sessions', three)
    of = {s['session']: s['project_id'] for s in sessions['sessions']}
    a, b, c, t = (of[sources.sid8(s)] for s in 'abct')
    assert {a, b, c} == ids and a == t
    assert {p['project_id'] for p in report(capsys, 'anomalies', three, '--by-project')['projects']} == ids
    mix = ex.project_mix(sources.load_attempts(three), sources.load_sessions(three), ['default'], 0, NOW)
    assert {k.split(':')[1]: v for k, v in mix.items()} == {a: 50, b: 25, c: 25}
    for sid in 'ab':
        tasks.define(f'ship-{sid}', parent='both', home=three)
        tasks.bind(f'ship-{sid}', 'default', sid, home=three)
    assert [tasks.report(three, x)['project']['id'] for x in ('ship-a', 'ship-b', 'both')] == [a, b, None]
    assert len(tasks.report(three, 'both')['project']['seen']) == 2
    page = tmp_path / 'r.html'
    cli(capsys, 'report', '--home', three, '--out', page, '--include-projects')
    html = page.read_text(encoding='utf-8')
    assert all(s['project'] in html for s in sessions['sessions'])
    everything = json.dumps([d, sessions, report(capsys, 'today', three), report(capsys, 'optimise', three)]) + text + html
    assert 'customer' not in everything
    history.roll(three / 'tokenscope' / 'ledger.sqlite3', now=NOW)
    stored = dict(th.sql(th.store(three), 'SELECT id, project FROM session'))
    assert {stored[history.digest(s)].split(':')[1] for s in 'abct'} == ids
    assert not any(b'customer' in p.read_bytes() for p in files(three) if p.is_file() and p.name != 'state.db')


def test_a_name_of_several_projects_is_asked_about(three, capsys):
    d = report(capsys, 'optimise', three, '--project', 'backend')
    matches = d['project']['matches']
    assert d['project']['status'] == 'ambiguous' and len(matches) == 2 and d['findings'] == []
    text = cli(capsys, 'optimise', '--home', three, '--project', 'backend', code=2)
    assert 'backend is the name of 2 projects. Name one: ' in text and all(m in text for m in matches)
    ask = lambda name: report(capsys, 'optimise', three, '--project', name)  # noqa: E731
    assert sorted(ask(m)['observed']['calls'] for m in matches) == [2, 4]
    assert ask('Backend')['observed']['calls'] == 2  # this spelling is one project; another is any of the three
    assert len(ask('BACKEND')['project']['matches']) == 3 and ask('front')['project']['status'] == 'not_found'


def test_findings_of_two_projects_with_one_name_have_two_ids(tmp_path):
    from test_rec_intel_tools import NOW as now, project_rows
    (tmp_path / 'tokenscope').mkdir()
    assert projects.make_key(tmp_path)
    meta, rows = projects.Sessions(tmp_path), []
    for name, folder in (('hot', SAME[0]), ('warm', SAME[1]), ('b', '/gone/b'), ('c', '/gone/c'), ('d', '/gone/d')):
        rows += project_rows(name, 3, write=4_000 if name in ('hot', 'warm') else 500)
        meta.update({f'{name}-{i}': dict(model='m', cwd=folder, root=folder, parent=None) for i in range(3)})
    s = op.Snapshot.of(rows=rows, meta=meta, now=now)
    matches = op.build(None, snap=s, now=now, project='backend')['project']['matches']
    found = [op.build(None, snap=s, now=now, project=m)['findings'] for m in matches]
    a, b = ({f['id'] for f in fs if f['rule'] == 'R14'} for fs in found)
    assert a and b and not a & b
    assert all('~' in f['scope']['project'] and 'customer' not in json.dumps(f) for fs in found for f in fs)


def test_anomaly_settings_by_name_and_by_identifier(three):
    rows, meta = sources.load_attempts(three), sources.load_sessions(three)
    label = next(x for x in attrib.projects_report(rows, meta)['projects'] if x['sessions'] == 2)['project']
    cfg = {'projects': {label: {'threshold': 9}, 'backend': {'threshold': 5}}}
    d = anomalies.report(rows, meta, NOW, covered_from=0, by_project=True, include_projects=True, project_cfg=cfg)
    assert sorted(p['threshold'] for p in d['projects']) == [3.5, 5, 9]
    assert next(p for p in d['projects'] if p['threshold'] == 9)['project'] == label


def test_a_shared_file_and_an_export_carry_no_identifier(three, capsys, tmp_path):
    ids = [x for p in report(capsys, 'projects', three)['projects'] for x in (p['project_id'], p['project_id'][:8], p['project'])]
    out = [cli(capsys, 'share', '--home', three, '--claude-dir', tmp_path / 'none')]
    out += [cli(capsys, 'export', '--home', three, '--format', f) for f in ('csv', 'jsonl')]
    assert all(len(x) > 50 for x in out) and 'project_id' not in ''.join(out)
    assert not [i for i in ids for x in out if i in x]


# ---- comparisons -------------------------------------------------------------------------------------------------------

def test_moving_to_another_project_of_the_same_name_is_not_an_improvement(tmp_path):
    """The whole way: calls in the ledger, folders in state.db, the daily history, the answer. The same calls in one project
    are the improvement that they look like."""
    for name, folders, want in (('one', ('customer-a/backend',) * 2, 'yes'),
                                ('two', ('customer-a/backend', 'customer-b/backend'), 'cannot_tell')):
        th.world(tmp_path / name, project=folders, passed=(1, 1))
        for rolled in (False, True):
            if rolled:
                th.roll(tmp_path / name)
            d = th.ask(tmp_path / name)
            assert d['answer'] == want, d['reasons']
            assert want == 'yes' or any('the project mix shifted' in r for r in d['reasons'])


@pytest.mark.parametrize('shape', [test_findings.STEADY, test_findings.BROKEN])
def test_a_verified_improvement_is_not_judged_by_another_project_of_the_same_name(tmp_path, monkeypatch, capsys, shape):
    world = test_findings.World(tmp_path / 'h', monkeypatch, capsys)
    fid, _ = test_findings.verified(world)
    world.work(shape, days=3, project='/v/alpha')  # the work before it was in /w/alpha
    state, m = test_findings.monitoring(world, fid)
    assert (state, m['result']) == ('verified', 'cannot_tell') and 'project mix shifted' in m['reason'], m


def test_a_result_kept_by_name_or_under_another_key_cannot_tell(tmp_path, monkeypatch, capsys):
    world = test_findings.World(tmp_path / 'h', monkeypatch, capsys)
    fid, _ = test_findings.verified(world)
    world.work(test_findings.STEADY, days=3)
    assert test_findings.monitoring(world, fid)[1]['result'] == 'holds'
    (world.home / 'tokenscope' / projects.KEY_FILE).write_bytes(b'x' * 32)
    m = test_findings.monitoring(world, fid)[1]
    assert m['result'] == 'cannot_tell' and 'older version or under another key' in m['reason'] and 'shifted' not in m['reason']
    # what a version before this one kept: {hash of the name: percent}
    folders, old = Folders(), '8ed3f6ad685b'
    now = {folders.stamp(at(folders, '/w/alpha')): 100.0}
    assert 'older version' in ex.work_doubt([{old: 100.0}] * 2, now, folders)
    assert ex.work_doubt([now], now, folders) is None and 'not recorded' in ex.work_doubt([now], {'': 100.0}, folders)
    assert ex.work_doubt([now], {**now, old: 10.0}, folders) is None  # too little to matter


def test_history_stored_by_name_cannot_tell_unless_the_sessions_are_still_on_record(tmp_path):
    th.world(tmp_path, passed=(1, 1))
    th.roll(tmp_path)
    th.sql(th.store(tmp_path), "UPDATE session SET project = '8ed3f6ad685b' WHERE seen < ?", (th.D - 28) * th.DAY)
    th.prune(tmp_path)
    assert th.ask(tmp_path)['answer'] == 'yes'  # Hermes still says where each session ran
    th.sql(tmp_path / 'state.db', 'DELETE FROM sessions')
    d = th.ask(tmp_path)
    assert d['answer'] == 'cannot_tell' and any('older version' in r for r in d['reasons']), d['reasons']
    assert not any('shifted' in r for r in d['reasons'])


def test_history_keeps_what_it_knew_of_a_worktree_that_was_removed(tmp_path):
    home, repo = tmp_path / 'h', repository(tmp_path / 'app')
    wt = worktree(repo, tmp_path / 'app-fix')
    home_with(home, dict(a=repo, b=wt))
    stored = lambda: dict(th.sql(th.store(home), 'SELECT id, project FROM session'))  # noqa: E731
    history.roll(home / 'tokenscope' / 'ledger.sqlite3', now=NOW)
    first = stored()
    assert len(set(first.values())) == 1 and None not in first.values()
    shutil.rmtree(wt)
    th.put(home, ('later', NOW - 10, usage(5, 0, 0), 'b'))
    history.roll(home / 'tokenscope' / 'ledger.sqlite3', now=NOW)
    assert stored() == first


def test_sessions_of_an_agent_stored_by_name_are_looked_up_again(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    sdk.record(dict(agent='codex', event_id='e', outcome='success', session_id='s', started_at=NOW, input_tokens=1, output_tokens=1), home)
    monkeypatch.setattr('tokenscope.codex.session_meta', lambda root, wanted: {'s': dict(cwd='/gone/x', parent=None, parent_known=True)})
    ledger = sdk.ledger_path(home, 'codex')
    history.roll(ledger, now=NOW)
    path = history.path_of(ledger)
    (new,), = th.sql(path, 'SELECT project FROM session')
    assert ':' in new and (home / 'tokenscope' / projects.KEY_FILE).exists()
    th.sql(path, "UPDATE session SET project = 'abc'"), th.sql(path, 'UPDATE day SET sig = NULL')
    history.roll(ledger, now=NOW)
    assert th.sql(path, 'SELECT project FROM session') == [(new,)]


def test_a_session_id_in_two_profiles_is_a_session_of_each_ones_project(tmp_path):
    """`optimise --project` left both out: the id alone names no project when the profiles worked in different folders."""
    home = Home(tmp_path / 'root')
    for name, calls in (('alpha', 4), ('beta', 6)):
        home.add('hermes', [replace(c, session='same', cwd=f'/work/{name}') for c in scenario(1, sessions=1, calls=calls, days=1)],
                 profile='default' if name == 'alpha' else 'second')
    for name, calls in (('alpha', 4), ('beta', 6)):
        d = home.json('optimise', '--home', home.home, '--source', 'hermes', '--project', name, '--json')
        assert {p['project']: p['calls'] for p in d['project']['projects']} == dict(alpha=4, beta=6)
        assert (d['project']['status'], d['coverage']['calls']) == ('ok', calls)


# ---- a project that an SDK event names ----------------------------------------------------------------------------------

def bot(home, said, agent='my-bot', n=4, at=NOW - 7200, tokens=1000):
    """n calls of each session: {id: the project its events name, or one for each call}."""
    events = [dict(agent=agent, event_id=f'{sid}-{at}-{k}', outcome='success', session_id=sid, model='m', started_at=at + 60 * i + k, ended_at=at + 60 * i + k + 1,
                   input_tokens=tokens, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0,
                   **{x: y for x, y in dict(project=p[k] if isinstance(p, tuple) else p).items() if y})
              for i, (sid, p) in enumerate(said.items()) for k in range(n)]
    assert sdk.record_many(events, home) == (len(events), [])
    return home


def test_a_project_that_an_sdk_event_names_is_in_every_report(tmp_path, capsys, clock):
    """#235: only `history` read it. The rest said that the session is not in state.db."""
    home = home_with(tmp_path / 'h', dict(chat='/gone/customer/shop'))  # a folder of that name is another project
    bot(home, dict(a='shop', b='shop', c='acme/docs', moved=('docs', 'docs', 'shop', None), silent=None))
    assert projects.make_key(home)
    named = Folders(home).named
    shop, docs = named('shop').id, named('acme/docs').id
    d = report(capsys, 'projects', home)
    assert {p['project_id']: (p['project'], p['sessions'], p['path_only_sessions']) for p in d['projects'] if p['project_id'] in (shop, docs)} == {
        shop: (f'shop~{shop[:8]}', 3, 0), docs: ('docs', 1, 0)}
    assert d['unmatched_sessions'] == 1 and sum(p['sessions'] for p in d['projects']) == 6  # the one that names none
    of = {s['session']: s['project_id'] for s in report(capsys, 'sessions', home)['sessions']}
    assert [of[sources.sid8(s)] for s in ('a', 'b', 'c', 'moved', 'silent')] == [shop, shop, docs, shop, None]
    assert {p['project_id'] for p in report(capsys, 'anomalies', home, '--by-project')['projects']} >= {shop, docs}
    one = report(capsys, 'optimise', home, '--project', 'docs')
    assert (one['project']['status'], one['observed']['calls'], one['project']['attribution_sessions']) == ('ok', 4, dict(explicit=4, inferred=1, unavailable=1))
    assert one['capabilities']['sdk']['project_attribution'] == 'available'  # of the sessions shown, which are those of `docs`
    assert len(report(capsys, 'optimise', home, '--project', 'shop')['project']['matches']) == 2
    assert ex.project_mix(sources.load_attempts(home), sources.load_sessions(home), ['agent:my-bot'], 0, NOW) == {
        '': 20, **{Folders(home).stamp(named(x)): y for x, y in (('shop', 60), ('acme/docs', 20))}}
    tasks.define('ship', home=home), tasks.bind('ship', 'agent:my-bot', 'c', home=home)
    assert tasks.report(home, 'ship')['project']['id'] == docs
    page = tmp_path / 'r.html'
    cli(capsys, 'report', '--home', home, '--out', page, '--include-projects')
    assert f'shop~{shop[:8]}' in page.read_text(encoding='utf-8')
    week = dashboard_data.overview(home, None, 7, NOW)['week']['by_project']
    assert week[0] == [f'shop~{shop[:8]}', 55], week  # 12 of 22 calls
    ledger = home / 'tokenscope' / 'agents' / 'my-bot' / 'tokenscope' / 'ledger.sqlite3'
    history.roll(ledger, now=NOW)
    stored = dict(th.sql(ledger.with_name('ledger-history.sqlite3'), 'SELECT id, project FROM session'))
    assert stored[history.digest('a')].split(':')[1] == shop and stored[history.digest('c')].split(':')[1] == docs  # as before #235
    shared = cli(capsys, 'share', '--home', home, '--claude-dir', tmp_path / 'none') + cli(capsys, 'export', '--home', home, '--format', 'jsonl')
    assert not any(x in shared for x in ('shop', 'docs', 'acme', shop, docs))


@pytest.mark.parametrize('later, verdict', [('shop', 'improved per recorded call'), ('docs', ex.SHIFTED), (None, 'improved per recorded call (projects not known')])
def test_an_experiment_on_an_sdk_agent_knows_the_projects_its_events_name(tmp_path, later, verdict):
    start = NOW - 86400
    home = bot(tmp_path / 'h', {f'b{i}': 'shop' for i in range(30)}, at=start - 40_000)
    bot(home, {f'a{i}': later for i in range(30)}, at=start + 100, tokens=500)
    exp = dict(name='e', lever='x', expected=None, profiles=['agent:my-bot'], started_at=start, created_at=start, stopped_at=None, config_at_start={})
    r = ex.report(exp, sources.load_attempts(home), sources.load_sessions(home), {}, home, now=NOW)
    assert r['verdict'].startswith(verdict) and ('projects not known' in r['verdict']) is (later is None), r['verdict']


def test_only_the_asked_agents_projects_are_read_and_a_folder_comes_before_a_name(tmp_path, monkeypatch):
    home = bot(bot(tmp_path / 'h', dict(a='shop')), dict(b='docs', c='docs'), agent='codex')
    monkeypatch.setattr(sources._adapter('codex'), 'session_meta', lambda d, wanted: {'b': dict(cwd='/gone/x', parent=None, parent_known=True)})
    meta = sources.load_sessions(home)
    assert {s: projects.of(meta).project(meta[s]).name for s in 'abc'} == dict(a='shop', b='x', c='docs')
    assert set(sources.load_sessions(home, ['agent:my-bot'])) == {'a'} and not sources.load_sessions(home, ['default'])


def test_a_named_project_that_looks_like_a_path_shows_its_last_part(tmp_path):
    named = Folders().named
    assert [named(x).name for x in ('shop', 'acme/shop', 'C:/Users/someone/shop', 'shop/')] == ['shop'] * 4
    assert len({named(x).id for x in ('shop', 'acme/shop', 'C:/Users/someone/shop')}) == 3


def test_an_unmatched_session_is_not_blamed_on_state_db():
    """Claude Code and Codex sessions never have a state.db."""
    assert projects.UNMATCHED == 'unmatched (session not found)'
