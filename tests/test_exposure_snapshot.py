"""Exposure is evidence from a run, not a view of today's retained history."""
import json
import sqlite3
import sys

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
        assert 'stored evidence missing or invalid' in cli(capsys, 'report', 'x', '--home', home, '--resamples', 100)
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
