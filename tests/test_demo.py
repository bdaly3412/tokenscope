import hashlib
import json
import sqlite3
from pathlib import Path

from tokenscope.cli import main


def digest(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob('*')) if p.is_file()}


def rows(root):
    with sqlite3.connect(Path(root) / 'tokenscope' / 'ledger.sqlite3') as db:
        return db.execute('SELECT session_id, model, started_at, input_tokens, cache_write_tokens FROM requests ORDER BY event_id').fetchall()


def demo(out, *extra):
    return main(['demo', '--out', str(out), '--anchor', 'fixed', *extra])


def test_deterministic_same_seed(tmp_path):
    assert demo(tmp_path / 'a') == 0 and demo(tmp_path / 'b') == 0
    assert rows(tmp_path / 'a') == rows(tmp_path / 'b') and len(rows(tmp_path / 'a')) > 50
    assert digest(tmp_path / 'a') == digest(tmp_path / 'b')  # ledgers, state.db, outcomes, README: every byte
    assert demo(tmp_path / 'c', '--seed', '8') == 0 and rows(tmp_path / 'c') != rows(tmp_path / 'a')
    assert sorted(digest(tmp_path / 'a')) == sorted(digest(tmp_path / 'c'))
    assert all(r[0].startswith('demo_') and r[1] in ('demo-large', 'demo-medium', 'demo-small') for r in rows(tmp_path / 'a'))


def test_content_shape(tmp_path):
    demo(tmp_path)
    files = set(digest(tmp_path))
    assert {'README.txt', 'state.db', 'tokenscope/ledger.sqlite3', 'tokenscope/outcomes.jsonl',
            'profiles/coder/state.db', 'profiles/reviewer/tokenscope/ledger.sqlite3'} <= files
    assert 'synthetic' in (tmp_path / 'README.txt').read_text(encoding='utf-8').lower()
    every = [x for p in ('', 'profiles/coder', 'profiles/reviewer') for x in rows(tmp_path / p)]
    assert sum(x[3] is None for x in every) == 3  # unknown-usage rows are NULL, not 0
    peak = max(x[3] or 0 for x in every)
    assert 120_000 < peak <= 155_000
    tasks = [json.loads(x) for x in (tmp_path / 'tokenscope' / 'outcomes.jsonl').read_text(encoding='utf-8').splitlines()]
    assert any(t['passed'] for t in tasks) and not all(t['passed'] for t in tasks)


def test_refuses_non_empty_dir(tmp_path, capsys):
    out = tmp_path / 'home'
    out.mkdir()
    (out / 'precious.txt').write_text('keep', encoding='utf-8')
    assert demo(out) == 2 and 'not empty' in capsys.readouterr().err
    assert demo(out, '--force') == 2  # --force only replaces a previous demo, never foreign data
    assert (out / 'precious.txt').read_text(encoding='utf-8') == 'keep' and not (out / 'README.txt').exists()
    assert not (tmp_path / 'tokenscope').exists()


def test_force_replaces_previous_demo(tmp_path):
    demo(tmp_path / 'd')
    before = digest(tmp_path / 'd')
    assert demo(tmp_path / 'd') == 2
    assert demo(tmp_path / 'd', '--force', '--seed', '9') == 0 and digest(tmp_path / 'd') != before


def test_end_to_end_profile_and_other_commands(tmp_path, capsys):
    out = tmp_path / 'demo'
    assert main(['demo', '--out', str(out)]) == 0  # default anchor: data ends now, so default windows show it
    capsys.readouterr()
    assert main(['profile', '--home', str(out), '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['schema'] == 'tokenscope.profile.v1'
    kinds = {f['kind'] for f in d['waste']['findings']}
    assert {'repeated_file_reads', 'idle_gap_cache_rebuilds'} <= kinds
    assert any(t['tool'].startswith('mcp:') for t in d['consumers']['tools'])
    assert d['inefficient_sessions'] and set(d['profiles']) == {'default', 'coder', 'reviewer'}
    assert d['usage']['unknown_usage_calls'] == 3 and d['usage']['cache_read_share_of_input_pct'] > 85
    o = d['outcomes']
    assert o['available'] and o['weighted_per_success'] > 0 and o['joined'] >= 5
    sid = d['inefficient_sessions'][0]['session']
    assert main(['profile', '--home', str(out), '--session', sid, '--json']) == 0
    s = json.loads(capsys.readouterr().out)
    assert s['mode'] == 'session' and len(s['timeline']) == s['totals']['calls'] and s['waste']['findings']
    assert main(['profile', '--home', str(out)]) == 0
    assert len(capsys.readouterr().out.splitlines()) <= 45
    for cmd in ('today', 'week', 'tools', 'waste', 'sessions', 'models', 'projects'):
        assert main([cmd, '--home', str(out)]) == 0
    capsys.readouterr()
    assert main(['report', '--home', str(out), '--out', str(tmp_path / 'r.html')]) == 0
    assert (tmp_path / 'r.html').stat().st_size > 1000
