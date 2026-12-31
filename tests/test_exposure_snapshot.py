"""Exposure is evidence from a run, not a view of today's retained history."""
import functools
import json
import sqlite3
import sys
import time
from contextlib import closing

from tokenscope.cli import main


CHILD = '''import json, os, sqlite3, sys, time, uuid
from pathlib import Path
profile = os.environ['TOKENSCOPE_ARM']
d = Path(sys.argv[1]) / 'profiles' / profile
d.mkdir(parents=True, exist_ok=True)
sid = str(uuid.uuid4())
cid = str(uuid.uuid4())
command = 'cce search private-fixture-marker' if profile == 'prune' else 'ls -la'
calls = json.dumps([{'id': cid, 'function': {'name': 'terminal', 'arguments': json.dumps({'command': command})}}])
with sqlite3.connect(d / 'state.db') as db:
    db.execute('CREATE TABLE IF NOT EXISTS messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, _compressed_summary INTEGER DEFAULT 0, active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)')
    db.executemany('INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp) VALUES (?,?,?,?,?,?,?)', [(sid, 'assistant', '', None, calls, None, time.time()), (sid, 'tool', 'private-fixture-result', cid, None, 'terminal', time.time())])
'''


def write(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    return path


def cli(capsys, *args):
    code = main(['compress-experiment', *map(str, args)])
    result = capsys.readouterr()
    assert code == 0, result.err
    return result.out


def test_run_report_exposure_survives_pruning_and_resume(tmp_path, capsys):
    home = tmp_path / 'home'
    # The 'llm' flag enables measurement; the actual child is a local SQLite
    # fixture, not an agent or model call. The consent flag does not spend.
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': [
        {'id': 'task', 'cmd': [sys.executable, '-c', CHILD, str(home)], 'llm': True},
        {'id': 'no_llm', 'cmd': [sys.executable, '-c', 'pass'], 'llm': False}]})
    exp = write(tmp_path / 'exp.json', {'experiment': 'x', 'suite': 'suite.json', 'baseline': 'full', 'blocks': 2,
                'task_types': {'task': 'code', 'no_llm': 'code'}, 'arms': [
                    {'label': 'full', 'profiles': ['full'], 'exposure': {'families': ['cce'], 'expect': 'absent'}},
                    {'label': 'prune', 'profiles': ['prune'], 'exposure': {'families': ['cce'], 'expect': 'present'}}]})
    cli(capsys, 'run', exp, '--home', home, '--confirm-spend')
    first = json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))
    assert first['exposure']['full']['ok'] and first['exposure']['prune']['ok']
    assert first['exposure']['prune']['with_marker'] == 2 and first['exposure']['prune']['attempts'] == 2
    path = home / 'tokenscope' / 'eval' / 'x.prune.b0.json'
    original = path.read_bytes()
    saved_attempts = json.loads(original)['attempts']
    assert set(saved_attempts[0]['exposure_evidence']) == {'declaration_sha256', 'covered', 'with_marker'}
    assert 'exposure_evidence' not in saved_attempts[1]  # declared no LLM
    # Legacy and malformed observations must not pass even while matching live
    # tool rows still exist. The actual CLI report does not backfill them.
    for bad in (None, {'declaration_sha256': 'wrong', 'covered': True, 'with_marker': True},
                {'declaration_sha256': saved_attempts[0]['exposure_evidence']['declaration_sha256'],
                 'covered': False, 'with_marker': True},
                {'declaration_sha256': saved_attempts[0]['exposure_evidence']['declaration_sha256'],
                 'covered': 'true', 'with_marker': 1}):
        legacy = json.loads(original)
        if bad is None:
            legacy['attempts'][0].pop('exposure_evidence')
        else:
            legacy['attempts'][0]['exposure_evidence'] = bad
        write(path, legacy)
        result = json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))
        assert result['exposure']['prune'] == dict(expect='present', attempts=2, with_marker=None, covered=None,
                                                  share=None, ok=False, missing_evidence=1)
        assert result['exposure_by_task_type']['prune']['code'] == result['exposure']['prune']
        rendered = cli(capsys, 'report', 'x', '--home', home, '--resamples', 100)
        assert 'exposure prune / code: stored evidence missing or invalid' in rendered
        assert '--restart --force' in rendered and 'None/' not in rendered
    path.write_bytes(original)
    # Prune the disposable source history (never a real agent's database).
    for db in (home / 'profiles').glob('*/state.db'):
        with sqlite3.connect(db) as conn:
            conn.execute('DELETE FROM messages')
    after = json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))
    assert after['exposure'] == first['exposure']
    assert after['recommendations'] == first['recommendations']
    # A normal resume skips the completed eval manifests; it must not rebuild
    # their exposure using the now-empty history.
    saved = {p.name: p.read_bytes() for p in (home / 'tokenscope' / 'eval').glob('*.json')}
    assert cli(capsys, 'run', exp, '--home', home, '--confirm-spend').count('already complete') == 4
    assert saved == {p.name: p.read_bytes() for p in (home / 'tokenscope' / 'eval').glob('*.json')}
    for manifest in saved.values():
        assert b'private-fixture-marker' not in manifest and b'private-fixture-result' not in manifest
    assert json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))['exposure'] == first['exposure']


def test_capture_each_attempt_before_the_next_attempt_prunes_history(tmp_path, capsys):
    home = tmp_path / 'home'
    # This stub deletes earlier rows in the same disposable profile on every
    # invocation. End-of-run or report-time capture would miss the first attempt.
    child = CHILD.replace("    db.executemany(", "    db.execute('DELETE FROM messages')\n    db.executemany(")
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': [
        {'id': 'task', 'cmd': [sys.executable, '-c', child, str(home)], 'llm': True, 'repeats': 2}]})
    exp = write(tmp_path / 'exp.json', {'experiment': 'x', 'suite': 'suite.json', 'baseline': 'full', 'blocks': 2,
                'arms': [{'label': 'full', 'profiles': ['full'], 'exposure': {'families': ['cce'], 'expect': 'absent'}},
                         {'label': 'prune', 'profiles': ['prune'], 'exposure': {'families': ['cce'], 'expect': 'present'}}]})
    cli(capsys, 'run', exp, '--home', home, '--confirm-spend')
    report = json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))
    assert report['exposure']['full']['covered'] == 4 and report['exposure']['full']['ok']
    assert report['exposure']['prune']['with_marker'] == 4 and report['exposure']['prune']['ok']


def test_unavailable_exposure_reader_does_not_lose_completed_attempt(tmp_path, capsys, monkeypatch):
    from tokenscope import sources

    home = tmp_path / 'home'
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': [
        {'id': 'task', 'cmd': [sys.executable, '-c', 'pass'], 'llm': True}]})
    exp = write(tmp_path / 'exp.json', {'experiment': 'x', 'suite': 'suite.json', 'baseline': 'full', 'blocks': 2,
                'arms': [{'label': 'full'}, {'label': 'prune', 'exposure': {'families': ['cce'], 'expect': 'present'}}]})

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('disposable exposure reader unavailable')

    monkeypatch.setattr(sources, 'load_tool_results', unavailable)
    cli(capsys, 'run', exp, '--home', home, '--confirm-spend')
    r = json.loads(cli(capsys, 'report', 'x', '--home', home, '--json', '--resamples', 100))
    assert r['missing_runs'] == [] and r['invalid_runs'] == []
    assert r['exposure']['prune']['missing_evidence'] == 2 and not r['exposure']['prune']['ok']
    assert r['exposure']['prune']['covered'] is None and r['exposure']['prune']['with_marker'] is None


def _state_fixture(home, profile, timestamp):
    path = home / 'profiles' / profile / 'state.db'
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, id INTEGER PRIMARY KEY)')
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        db.execute('INSERT INTO sessions VALUES (?,NULL,NULL,NULL,NULL,?)', ('session', timestamp))
        db.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)', ('session', 'tool', 'result', 'cid', None, 'read_file', timestamp, 1))
        db.commit()
    return path


def test_real_corrupt_history_is_unknown_even_with_other_covered_profile(tmp_path):
    from tokenscope import evalharness as ev

    now = time.time()
    _state_fixture(tmp_path, 'good', now)
    corrupt = tmp_path / 'profiles' / 'bad' / 'state.db'
    corrupt.parent.mkdir(parents=True)
    corrupt.write_bytes(b'not a SQLite database')
    attempt = dict(started_at=now - 1, ended_at=now + 1)
    declaration = {'families': ['cce'], 'expect': 'absent'}
    assert ev.exposure_evidence(tmp_path, attempt, declaration, ['good', 'bad']) is None
    # The global session metadata scan also reads the bad profile even when
    # the arm restricts its tool-results scan to the good one.
    assert ev.exposure_evidence(tmp_path, attempt, declaration, ['good']) is None


def test_real_exclusive_sqlite_lock_is_unknown(tmp_path, monkeypatch):
    from tokenscope import evalharness as ev

    # The lock is real and is waited for; SQLite's own 5 s for each reader would add nothing but time.
    monkeypatch.setattr(sqlite3, 'connect', functools.partial(sqlite3.connect, timeout=0.2))
    now = time.time()
    path = _state_fixture(tmp_path, 'locked', now)
    _state_fixture(tmp_path, 'good', now)
    attempt = dict(started_at=now - 1, ended_at=now + 1)
    declaration = {'tools': ['read_file'], 'expect': 'present'}
    with closing(sqlite3.connect(path)) as writer:
        writer.execute('BEGIN EXCLUSIVE')
        assert ev.exposure_evidence(tmp_path, attempt, declaration, ['locked']) is None
        assert ev.exposure_evidence(tmp_path, attempt, declaration, ['good']) is None
        writer.rollback()
    assert ev.exposure_evidence(tmp_path, attempt, declaration, ['locked'])['with_marker']


def test_hermes_exposure_does_not_read_unrelated_agent_metadata(tmp_path, monkeypatch):
    from tokenscope import evalharness as ev, sources

    now = time.time()
    _state_fixture(tmp_path, 'good', now)

    def unexpected(*args, **kwargs):
        raise AssertionError('Hermes exposure does not use ingested agent histories')

    monkeypatch.setattr(sources, 'agent_sessions', unexpected)
    evidence = ev.exposure_evidence(tmp_path, dict(started_at=now - 1, ended_at=now + 1),
                                    {'tools': ['read_file'], 'expect': 'present'}, ['good'])
    assert evidence['with_marker'] and evidence['covered']


def test_resume_preflights_all_saved_evidence_before_any_pending_child(tmp_path, capsys):
    from tokenscope import compressexp as cx, outcomes

    home = tmp_path / 'home'
    count = tmp_path / 'child-count.txt'
    child = "from pathlib import Path\nwith Path(%r).open('a') as f: f.write('run\\n')\n" % str(count) + CHILD
    write(tmp_path / 'suite.json', {'suite': 's1', 'config': {'label': 'c'}, 'tasks': [
        {'id': 'task', 'cmd': [sys.executable, '-c', child, str(home)], 'llm': True}]})
    exp = write(tmp_path / 'exp.json', {'experiment': 'x', 'suite': 'suite.json', 'baseline': 'full', 'blocks': 2,
                'arms': [{'label': 'full', 'profiles': ['full'], 'exposure': {'families': ['cce'], 'expect': 'absent'}},
                         {'label': 'prune', 'profiles': ['prune'], 'exposure': {'families': ['cce'], 'expect': 'present'}}]})
    cli(capsys, 'run', exp, '--home', home, '--confirm-spend')
    sched = cx.schedule(cx.load(exp)[0])
    directory = home / 'tokenscope' / 'eval'
    # Recreate a partial old run: the earliest block is pending, the latest
    # completed block predates exposure capture. Only disposable outcomes are
    # removed so the old runner would genuinely invoke its pending child.
    (directory / (sched[0]['run_id'] + '.json')).unlink()
    outcomes.store_path(home).unlink()
    legacy_path = directory / (sched[-1]['run_id'] + '.json')
    legacy = json.loads(legacy_path.read_text())
    saved = legacy['attempts'][0].pop('exposure_evidence')
    before = count.read_bytes()
    missing = object()
    for bad in (missing, None, {**saved, 'covered': 'true'}, {**saved, 'declaration_sha256': 'wrong'}):
        if bad is not missing:
            legacy['attempts'][0]['exposure_evidence'] = bad
        write(legacy_path, legacy)
        code = main(['compress-experiment', 'run', str(exp), '--home', str(home), '--confirm-spend'])
        output = capsys.readouterr()
        assert code == 3 and 'exposure evidence' in output.err and '--restart --force' in output.err
        assert count.read_bytes() == before
        assert not (directory / (sched[0]['run_id'] + '.json')).exists()
