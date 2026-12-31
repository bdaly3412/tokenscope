import json
import sqlite3
from contextlib import closing

import pytest

from tokenscope import core, demo
from tokenscope.cli import main
from tokenscope.core import record
from tokenscope.diagnose import diagnose


def call(db, n, sid, start, end, inp, write=0, read=0, out=10, **extra):
    usage = {'input_tokens': inp - read - write, 'cache_read_tokens': read, 'cache_write_tokens': write,
             'output_tokens': out, 'prompt_tokens': inp}
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start,
                                           'ended_at': end, 'usage': usage, **extra})


def test_diagnose_synthetic(tmp_path):
    db, state = tmp_path / 'l.sqlite3', tmp_path / 'state.db'
    with sqlite3.connect(state) as c:
        c.execute('CREATE TABLE sessions (id TEXT, model TEXT)')
        c.execute("INSERT INTO sessions VALUES ('s1', 'claude-opus-5-5[1m]')")
    call(db, 1, 's1', 100, 101, 1000, write=1000, out=2)
    call(db, 2, 's1', 110, 111, 250_000, read=200_000, write=40_000)  # 9s gap rebuild
    call(db, 3, 's1', 4000, 4001, 260_000, write=50_000)  # ~65min gap
    call(db, 4, 's2', 0, 1, 100, model='m')
    r = diagnose(db, state, multipliers={'opus': 2}, cap=200_000)
    assert r['model_resolved_from_state_db'] == 3
    assert 'claude-opus-5-5[1m]' in r['weighted_units']['by_model']
    assert r['weighted_units']['label'] == 'proxy, not billing'
    top = r['context']['top_sessions'][0]
    assert top['peak_context'] == 260_000 and top['growth_factor'] == 260 and top['calls_over_200k'] == 2
    assert top['flag_no_compression_over_cap'] and '"s1"' not in json.dumps(r)
    gaps = r['cache_rebuilds']['by_idle_gap']
    assert gaps['<=5min']['calls'] == 1 and gaps['>1h']['calls'] == 1 and gaps['5-60min']['calls'] == 0


def test_missing_state_db_fails_soft_and_cli(tmp_path, capsys):
    db = tmp_path / 'l.sqlite3'
    call(db, 1, 's1', 0, 1, 100)
    assert diagnose(db, tmp_path / 'nope.db')['model_resolved_from_state_db'] == 0
    assert main(['--db', str(db), 'diagnose', '--cap', '50']) == 0
    assert json.loads(capsys.readouterr().out)['context']['flagged_sessions'] == 1


def _state(path, rows, cols='id TEXT, model TEXT, parent_session_id TEXT'):
    with sqlite3.connect(path) as c:
        c.execute(f'CREATE TABLE sessions ({cols})')
        c.executemany(f'INSERT INTO sessions VALUES ({",".join("?" * len(rows[0]))})', rows)


def _aux(db, n, sid, start, task='compression'):
    assert record(db, 'post_auxiliary_call', {
        'api_request_id': f'a{n}', 'session_id': sid, 'started_at': start, 'ended_at': start + 1,
        'aux_task': task, 'usage': {'input_tokens': 5, 'output_tokens': 1, 'prompt_tokens': 5}})


def test_compression_counted_and_child_joined_to_parent(tmp_path):
    db = tmp_path / 'l.sqlite3'
    call(db, 1, 'parent', 0, 1, 250_000)
    _aux(db, 2, 'parent', 2)
    r = diagnose(db)
    assert r['context']['compression_events'] == 1
    assert r['context']['top_sessions'][0]['compression_events'] == 1
    # post-compression child session: calls join the parent's session via parent_session_id
    call(db, 3, 'child', 10, 11, 100)
    state = tmp_path / 'state.db'
    _state(state, [('parent', 'm', None), ('child', 'm', 'parent')])
    top = diagnose(db, state)['context']
    assert top['sessions'] == 1 and top['top_sessions'][0]['calls'] == 2
    assert top['top_sessions'][0]['compression_events'] == 1


def test_weighted_and_multiplier_longest_match():
    from tokenscope.diagnose import DEFAULT_WEIGHTS, _multiplier, weighted
    row = {'input_tokens': 1000, 'cached_input_tokens': 300, 'cache_write_tokens': 200, 'output_tokens': 10}
    w = weighted(row, DEFAULT_WEIGHTS, 2)
    assert w == {'uncached': 1000.0, 'cache_read': 60.0, 'cache_write': 500.0, 'output': 100.0}
    assert _multiplier('claude-opus-5-5', {'opus': 2, 'opus-5': 3}) == 3
    assert _multiplier('claude-opus-5-5', {'opus-5': 3, 'opus': 2}) == 3
    assert _multiplier(None, {'opus': 2}) == 1.0 and _multiplier('x', {'opus': 2}) == 1.0


def test_failed_outcome_excluded_and_not_initialized(tmp_path):
    db = tmp_path / 'l.sqlite3'
    assert diagnose(tmp_path / 'none.sqlite3') == {'ledger': 'not_initialized'}
    call(db, 1, 's', 0, 1, 100)
    assert record(db, 'api_request_error', {'api_request_id': 'bad', 'session_id': 's', 'started_at': 5,
                                           'ended_at': 6, 'error_type': 'x', 'status_code': 500})
    assert diagnose(db)['context']['top_sessions'][0]['calls'] == 1


def test_state_db_without_model_column_and_unchanged(tmp_path):
    import hashlib
    db, state = tmp_path / 'l.sqlite3', tmp_path / 'state.db'
    call(db, 1, 's', 0, 1, 100)
    _state(state, [('s',)], cols='id TEXT')
    before = hashlib.sha256(state.read_bytes()).hexdigest()
    assert diagnose(db, state)['model_resolved_from_state_db'] == 0
    assert hashlib.sha256(state.read_bytes()).hexdigest() == before


def test_gap_none_negative_and_null_started(tmp_path):
    db = tmp_path / 'l.sqlite3'
    call(db, 1, 's', 100, 200, 100)
    call(db, 2, 's', 150, 151, 100, write=40_000)  # starts before previous ended: negative gap
    g = diagnose(db)['cache_rebuilds']['by_idle_gap']
    assert g['unknown']['calls'] == 1 and g['<=5min']['calls'] == 0
    db = tmp_path / 'z.sqlite3'
    call(db, 1, 's', 0, 0, 100)  # ended_at 0 is a real timestamp, not missing
    call(db, 2, 's', 100, 101, 100, write=40_000)
    g = diagnose(db)['cache_rebuilds']['by_idle_gap']
    assert g['<=5min']['calls'] == 1 and g['unknown']['calls'] == 0


def test_interleaved_parent_child_sorted_before_gaps(tmp_path):
    db, state = tmp_path / 'l.sqlite3', tmp_path / 'state.db'
    call(db, 1, 'parent', 0, 10, 100)
    call(db, 2, 'child', 20, 30, 100)
    call(db, 3, 'parent', 40, 50, 100, write=40_000)  # predecessor is the child call, gap 10s
    _state(state, [('parent', 'm', None), ('child', 'm', 'parent')])
    g = diagnose(db, state)['cache_rebuilds']['by_idle_gap']
    assert g['<=5min']['calls'] == 1 and g['unknown']['calls'] == 0


def test_state_db_unavailable_status(tmp_path):
    db = tmp_path / 'l.sqlite3'
    call(db, 1, 's', 0, 1, 100)
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'not a database' * 100)
    assert diagnose(db, bad)['state_db'] == 'unavailable'
    assert diagnose(db, tmp_path / 'nope.db')['state_db'] == 'unavailable'
    assert 'state_db' not in diagnose(db)


def test_cli_args_and_privacy(tmp_path, capsys):
    db, state = tmp_path / 'l.sqlite3', tmp_path / 'state.db'
    call(db, 1, 'secret-session-id', 0, 1, 100, model='m')
    _state(state, [('secret-session-id', 'm', None)])
    assert main(['--db', str(db), 'diagnose', '--state-db', str(state), '--weights', '{"output": 1}',
                 '--multipliers', '{"m": 2}']) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data['weighted_units']['weights']['output'] == 1 and data['weighted_units']['model_multipliers'] == {'m': 2}
    assert 'secret' not in out and 'session-id' not in out
    assert not {'prompt', 'content', 'messages'} & set(out.replace('"', ' ').replace(':', ' ').split())
    for bad in ('[1]', '{"a": "x"}', 'nope', '{"output": -1}', '{"output": NaN}',
                '{"output": Infinity}', '{"bogus": 1}'):
        with pytest.raises(SystemExit):
            main(['--db', str(db), 'diagnose', '--weights', bad])


def test_a_ledger_from_before_the_ttl_split_is_read_with_the_split_unknown(tmp_path, capsys):
    """Schema 1 to 3 has no 5m/1h columns, and `tokenscope demo` writes such a ledger: the split is unknown, not a crash."""
    path = tmp_path / 'ledger.sqlite3'
    with closing(sqlite3.connect(path)) as db:
        db.executescript(core.SCHEMA)
        db.execute(demo.INSERT, ('e', 'r', 's', 'm', 1, 2, 1000, 10, 0, 400))
        db.commit()
    before = path.read_bytes()
    flat = diagnose(path)
    split = diagnose(path, ttl_split=True)
    assert split['weighted_units']['total'] == flat['weighted_units']['total'] > 0
    known = split['weighted_units']['cache_write_ttl_split']
    assert (known['rows_with_cache_writes'], known['rows_split_known'], known['rows_flat']) == (1, 0, 1)
    assert main(['--db', str(path), 'diagnose', '--ttl-split']) == 0
    assert json.loads(capsys.readouterr().out)['weighted_units']['total'] == flat['weighted_units']['total']
    assert path.read_bytes() == before
