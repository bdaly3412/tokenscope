import json
import sqlite3
import time
from contextlib import closing

import pytest

from tokenscope import cachebust, core
from tokenscope.cachebust import Fingerprinter
from tokenscope.cli import main
from tokenscope.observer import Observer

MARK = 'SECRET-MARKER-9f3a'
TOOLS = [{'type': 'function', 'function': {'name': n, 'description': f'{MARK} {n}', 'parameters': {}}}
         for n in ('read_file', 'terminal')]


def pre(i, system='sys', tools=TOOLS, history=None, session='s1'):
    history = history if history is not None else [f'm{j}' for j in range(i + 1)]
    return {'session_id': session, 'api_request_id': f'r{i}', 'started_at': 100.0 + i, 'system_prompt': system,
            'request_messages': [{'role': 'system', 'content': system}] + [{'role': 'user', 'content': h} for h in history],
            'request': {'body': {'tools': tools}}}


def post(i, read, write, start, end=None, session='s1'):
    usage = {'input_tokens': 10, 'cache_read_tokens': read, 'cache_write_tokens': write, 'output_tokens': 5}
    return {'api_request_id': f'r{i}', 'session_id': session, 'started_at': start, 'ended_at': end or start + 1,
            'usage': usage}


def run(path, steps):
    """steps: (pre-payload, post-payload) per call, through the real observer queue."""
    fp = Fingerprinter(b'k' * 32, 3600)
    obs = Observer(path)
    for p, q in steps:
        obs.fingerprint_callback(fp)(**p)
        obs.callback('post_api_request')(**q)
    assert obs.close(timeout=15)


def causes(path, **kw):
    return [b['cause'] for b in sorted(cachebust.report(path, **kw)['top'], key=lambda b: b['started_at'])]


def two_calls(tmp_path, second_pre, gap=5.0):
    path = tmp_path / 'l.sqlite3'
    run(path, [(pre(0), post(0, 0, 50_000, 100)), (pre(1), post(1, 50_000, 100, 110)),
               (second_pre, post(2, 0, 60_000, 120 + gap))])
    return path


def test_no_raw_text_in_ledger_bytes(tmp_path):
    path = two_calls(tmp_path, pre(2, system=MARK * 50, history=['m0', MARK]))
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    blob = b''.join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith('l.sqlite3'))
    assert MARK.encode() not in blob and b'"description"' not in blob
    assert (tmp_path / 'l.sqlite3').stat().st_size > 0
    with core.reader(path) as db:
        row = dict(db.execute('SELECT * FROM cache_fingerprints WHERE api_request_id = "r2"').fetchone())
    assert row['tools_diff'] == '{"added":[],"removed":[]}' and row['tool_count'] == 2
    assert all(len(row[k]) == 32 for k in ('system_hash', 'tools_hash', 'history_hash'))


def test_system_prompt_change(tmp_path):
    r = cachebust.report(two_calls(tmp_path, pre(2, system='changed')))
    assert causes(tmp_path / 'l.sqlite3') == ['system_prompt'] and r['by_cause']['system_prompt']['write_tokens'] == 60_000


def test_tool_set_change_names_tool_diff(tmp_path):
    path = two_calls(tmp_path, pre(2, tools=TOOLS[:1]))
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'tool_set' and top['tool_diff'] == {'added': [], 'removed': ['terminal']}


def test_history_rewrite(tmp_path):
    assert causes(two_calls(tmp_path, pre(2, history=['m0', 'REWRITTEN', 'm2']))) == ['history_rewrite']


def test_appended_history_is_not_a_rewrite(tmp_path):
    # same prefix, so a write with no evidence for any segment stays unknown rather than blamed
    assert causes(two_calls(tmp_path, pre(2))) == ['unknown']


def test_idle_ttl_wins_and_lists_changed(tmp_path):
    path = two_calls(tmp_path, pre(2, system='changed'), gap=900)
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'idle_ttl' and top['also_changed'] == ['system_prompt'] and top['gap_s'] > 300
    assert causes(path, ttl=10_000) == ['system_prompt']


def test_idle_ttl_from_timing_without_fingerprints(tmp_path):
    path = tmp_path / 'l.sqlite3'
    for p in (post(0, 0, 50_000, 100), post(1, 50_000, 100, 110), post(2, 0, 60_000, 2000)):
        core.record(path, 'post_api_request', p)
    r = cachebust.report(path)
    assert r['fingerprint_rows'] == 0 and causes(path) == ['idle_ttl']


def test_unknown_without_fingerprints_and_never_zero(tmp_path):
    path = tmp_path / 'l.sqlite3'
    for p in (post(0, 0, 50_000, 100), post(1, 50_000, 100, 110), post(2, 0, 60_000, 115)):
        core.record(path, 'post_api_request', p)
    r = cachebust.report(path)
    assert causes(path) == ['unknown'] and r['by_cause']['unknown']['calls'] == 1
    assert r['by_cause']['system_prompt']['calls'] == 0 and r['main_calls'] == 3


def test_key_change_makes_hashes_incomparable(tmp_path):
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path)
    for i, key in enumerate((b'a' * 32, b'a' * 32, b'b' * 32)):
        fp = Fingerprinter(key, 3600)
        fp._prev.clear()
        obs.fingerprint_callback(fp)(**pre(i, system=f'sys{i}'))
        obs.callback('post_api_request')(**post(i, 0 if i in (0, 2) else 50_000, 50_000 if i < 2 else 60_000, 100 + 10 * i))
    assert obs.close(timeout=15)
    assert causes(path) == ['unknown']


def test_unserialisable_or_missing_segments_are_null_not_guessed():
    fp = Fingerprinter(b'k' * 32, 60)
    row = fp.row({'session_id': 's', 'api_request_id': 'r', 'request': {'body': {'tools': [object()]}}})
    assert row[4] is None and row[5] is None and row[6] is None  # system, tools, history all unknown
    assert fp.row({'api_request_id': 'r'}) is None


def test_cli_report_and_toggle(tmp_path, capsys):
    path = two_calls(tmp_path, pre(2, system='changed'))
    assert main(['--db', str(path), 'cachebust', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['by_cause']['system_prompt']['calls'] == 1
    assert main(['--db', str(path), 'cachebust']) == 0 and 'system_prompt' in capsys.readouterr().out
    assert main(['--db', str(path), 'cachebust', 'status']) == 0 and json.loads(capsys.readouterr().out)['enabled'] is False
    assert main(['--db', str(path), 'cachebust', 'on']) == 0 and json.loads(capsys.readouterr().out)['enabled'] is True
    assert cachebust.enabled(tmp_path) and len(cachebust.load_key(tmp_path, create=False)) == 32
    assert main(['--db', str(path), 'cachebust', 'off']) == 0 and not cachebust.enabled(tmp_path)


def test_fingerprints_expire_with_retention(tmp_path, monkeypatch):
    path = tmp_path / 'l.sqlite3'
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    run(path, [(pre(0), post(0, 0, 10, 100))])
    now += 8 * 86400
    assert Observer(path).close(timeout=15)
    with core.reader(path) as db:
        assert db.execute('SELECT count(*) FROM cache_fingerprints').fetchone()[0] == 0


@pytest.mark.parametrize('history', [30, 100])
def test_hook_cost_bound(history):
    """Loose CI bound (the documented numbers come from benchmarks/cachebust.py): the hook is opt-in because the
    realistic cost is above 1 ms, but it must stay far from the model-call scale."""
    from importlib import util
    from pathlib import Path
    spec = util.spec_from_file_location('bench', Path(__file__).parents[1] / 'benchmarks' / 'cachebust.py')
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    result = mod.run(calls=20, history=history)
    assert result['tools_json_bytes'] > 90_000 and result['p95_ms'] < 250
