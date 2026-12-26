"""Ground rule 3: a usage field nobody reported stays unknown in every report built on it, never 0."""

import json
from pathlib import Path

from tokenscope import compress
from tokenscope import experiment as ex
from tokenscope.core import record
from tokenscope.diagnose import diagnose
from tokenscope.summary import build, context_chats, context_meter

T = 1_800_000_000.0
SCHEMAS = Path(__file__).resolve().parents[1] / 'schemas'


def row(sid, t, p, r, w, out=10, kind='main', aux=None):
    return dict(profile='p', kind=kind, session_id=sid, started_at=t, ended_at=t + 1, model='m', aux_task=aux,
                input_tokens=p, cached_input_tokens=r, cache_write_tokens=w, output_tokens=out)


def put(home, n, t, inp, sid='s1'):
    """One main call in the home's ledger; inp=None records a call whose provider reported no usage."""
    usage = None if inp is None else {'input_tokens': inp, 'cache_read_tokens': 0, 'cache_write_tokens': 0,
                                      'output_tokens': 10, 'prompt_tokens': inp}
    assert record(home / 'tokenscope' / 'ledger.sqlite3', 'post_api_request',
                  {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': t, 'ended_at': t + 1, 'usage': usage})


def compaction(before, after, read, write):
    return compress.events([row('s', T, before, 0, 0), row('s', T + 1, 1, 0, 0, kind='auxiliary', aux='compression'),
                            row('s', T + 2, after, read, write)])[0]


def test_compress_event_keeps_unknown_fields_unknown():
    e = compaction(None, 40_000, None, None)
    assert (e['before'], e['after'], e['cw_after'], e['rebuild']) == (None, 40_000, None, None)
    e = compaction(100_000, None, 30_000, 5)
    assert (e['before'], e['after'], e['cw_after'], e['rebuild']) == (100_000, None, 5, None)
    d = compress.summarize([compaction(100_000, 40_000, None, None)])
    assert d['rebuild_share'] is None and d['median_cache_write_after'] is None and d['n_with_after'] == 0


def test_context_meter_uses_the_last_measured_call(tmp_path):
    put(tmp_path, 1, T, 150_000)
    put(tmp_path, 2, T + 60, None)
    m = context_meter(tmp_path)
    assert m['context_tokens'] == 150_000 and m['status'] == 'handoff now'
    (chat,) = context_chats(tmp_path, now=T + 120)
    assert chat['context_tokens'] == 150_000 and chat['age_s'] == 120  # the age of the reading shown


def test_no_measured_call_is_unknown_not_empty(tmp_path):
    put(tmp_path, 1, T, None)
    m = context_meter(tmp_path)
    assert m['status'] == 'unknown' and m['context_tokens'] is None and m['pct'] is None
    assert context_chats(tmp_path, now=T + 120) == []
    d = build(tmp_path, now=T + 120, home_dir=str(tmp_path))
    assert d['top_context'] is None and d['weighted'] is None
    for name in ('today', 'week'):
        types = json.loads((SCHEMAS / f'{name}.json').read_text())['properties']['top_context']['type']
        assert 'null' in types


def test_diagnose_leaves_unknown_calls_out_and_counts_them(tmp_path):
    put(tmp_path, 1, T, None)
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    r = diagnose(db)
    w, top = r['weighted_units'], r['context']['top_sessions'][0]
    assert w['total'] is None and w['unknown_usage_calls'] == 1 and w['by_model'] == {}
    assert top['calls'] == 1 and top['peak_context'] is None and top['first_context'] is None
    assert top['growth_factor'] is None and not top['flag_no_compression_over_cap']
    put(tmp_path, 2, T + 60, 250_000)
    put(tmp_path, 3, T + 90, 9, sid='s2')
    r = diagnose(db)
    w, (big, small) = r['weighted_units'], r['context']['top_sessions']
    assert w['total'] == 250_000 + 9 + 2 * 50 and w['unknown_usage_calls'] == 1
    assert big['peak_context'] == 250_000 and big['first_context'] is None and big['growth_factor'] is None
    assert small['peak_context'] == 9 and r['context']['calls_over']['200k'] == 1


def test_experiment_metrics_do_not_dilute_with_unknown_calls():
    known = [row('a', T, 1000, 0, 0), row('a', T + 3600, 1000, 0, 0)]
    unknown = [row('b', T, None, None, None, out=None), row('b', T + 3600, None, None, None, out=None)]
    m, clean = (ex.window_metrics(r, {}, {}, T - 1, T + 9000) for r in (known + unknown, known))
    for k in ('weighted', 'wu_per_call', 'wu_per_session_hour', 'prompt_mean', 'prompt_median', '_per_session'):
        assert m[k] == clean[k], k
    assert m['calls'] == 4 and m['unknown_usage_calls'] == 2 and clean['unknown_usage_calls'] == 0
    none = ex.window_metrics(unknown, {}, {}, T - 1, T + 9000)
    assert none['weighted'] is None and none['wu_per_call'] is None and none['prompt_mean'] is None
    assert none['wu_per_session_hour'] is None
    assert ex.compare(none, clean)['verdict'] == 'too little data'
