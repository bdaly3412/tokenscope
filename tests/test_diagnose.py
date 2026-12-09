import json
import sqlite3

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
