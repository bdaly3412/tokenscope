"""Ground rule 3: a usage field nobody reported stays unknown in every report built on it, never 0."""

import json
from pathlib import Path

import pytest

from tokenscope import cli, compress
from tokenscope import experiment as ex
from tokenscope import gate
from tokenscope.core import record
from tokenscope.diagnose import diagnose
from tokenscope.summary import build, context_chats, context_meter

T = 1_800_000_000.0
pytestmark = pytest.mark.usefixtures('after_the_data')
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


@pytest.mark.parametrize('size', [None, 0])  # no prompt is empty: 0 is a provider that did not count, and read "0% ok"
def test_an_unreported_newest_call_makes_the_meter_unknown(tmp_path, size):
    put(tmp_path, 1, T, 150_000)
    put(tmp_path, 2, T + 60, size)  # an older reading must not be shown as the current one
    m = context_meter(tmp_path)
    assert m['status'] == 'unknown' and m['context_tokens'] is None and m['pct'] is None
    assert context_chats(tmp_path, now=T + 120) == []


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

def side(rows):
    return ex.window_metrics(rows, {}, {}, T - 1, T + 10_000_000)


def sessions(size, day=0, n=40, tag='s'):
    """n one-call sessions spread over four days, each with `size` prompt tokens."""
    return [row(f'{tag}{i}', T + (day + i % 4) * 86400 + i, size, 0, 0) for i in range(n)]


def shrunk():
    """A before/after pair that is a clear improvement when every call reported its usage."""
    return sessions(100_000), sessions(10_000, day=10, tag='a')


def compacted(sid, read, size=50_000):
    return [row(sid, T + 40 * 86400, 100_000, 0, 0), row(sid, T + 40 * 86400 + 1, 1, 0, 0, kind='auxiliary', aux='compression'),
            row(sid, T + 40 * 86400 + 2, size, read, 0)]


def test_fully_reported_saving_is_still_improved():
    b, a = shrunk()
    assert ex.compare(side(b), side(a))['verdict'] == 'improved'


def test_unreported_cache_read_after_a_compression_blocks_improved():
    b, a = shrunk()
    for half in (0, 1):
        pair = [b, a]
        pair[half] = pair[half] + compacted('c', None)
        v = ex.compare(*map(side, pair))
        assert v['verdict'] == 'inconclusive (some usage unknown)' and 'rebuild' in v['note'], half


def test_compression_with_no_later_call_does_not_block_improved():
    b, a = shrunk()
    tail = compacted('c', 0)[:2]
    assert ex.compare(side(b), side(a + tail))['verdict'] == 'improved (rebuild not assessed)'


def test_unreported_calls_block_the_claim_they_could_overturn():
    b, a = shrunk()
    lost = [row('u', T + 12 * 86400, None, None, None, out=None)]
    v = ex.compare(side(b), side(a + lost))
    assert v['verdict'] == 'inconclusive (some usage unknown)' and 'unknown usage' in v['note']
    assert v['rel'] is not None  # the measured change is still shown
    # before the change, a missing number can only make the saving larger: 40 x 100,000 over 41 calls is still > 10,000
    assert ex.compare(side(b + lost), side(a))['verdict'] == 'improved'
    # the same missing call does block the opposite claim
    assert ex.compare(side(a), side(b))['verdict'] == 'worse'
    assert ex.compare(side(a + lost), side(b))['verdict'] == 'inconclusive (some usage unknown)'


def test_active_days_counts_days_with_an_answer_whether_or_not_it_was_reported():
    m = side([row('a', T, 1000, 0, 0), row('a', T + 3 * 86400, None, None, None, out=None), failed('a', T + 6 * 86400)])
    assert m['active_days'] == 2


def test_unknown_verdict_gets_no_revert_advice():
    r = dict(name='x', verdict='inconclusive (some usage unknown)', quality=dict(status='held'), config_warnings=[],
             running=True, decision=dict(state='due'), vs_same_length=dict(verdict='inconclusive (some usage unknown)'))
    (step,) = ex.next_steps(r)
    assert 'unknown' in step and 'revert' not in step and '--control' not in step


def test_gate_names_the_unreported_call_not_the_age(tmp_path):
    put(tmp_path, 1, T - 3 * 86400, 1000)
    put(tmp_path, 2, T, None)
    (r,) = gate.evaluate(tmp_path, None, dict(max_context_pct=80), T + 60)
    assert r['status'] == 'unknown' and 'reported no prompt size' in r['reason'] and 'older' not in r['reason']

def failed(sid, t):
    return dict(row(sid, t, None, None, None, out=None), outcome='failed')


def test_a_failed_call_alone_does_not_block_improved_but_is_reported():
    """It is assumed to have used at most 1,570,000 units. In 40 sessions that is up to 39,250 per answer (117,750 in a resample
    with that session three times): enough to undo 100,000 -> 10,000, but not 1,000,000 -> 100,000."""
    b, a = shrunk()
    v = ex.compare(side(b), side(a + [failed('a0', T + 10 * 86400 + 50)]))
    assert v['verdict'] == 'inconclusive (some usage unknown)' and '1 failed call' in v['note']
    big, less = sessions(1_000_000), sessions(100_000, day=10, tag='a')
    v = ex.compare(side(big), side(less + [failed('a0', T + 10 * 86400 + 50)]))
    assert v['verdict'] == 'improved' and '1 failed call' in v['note']
    assert side(a + [failed('a0', T + 10 * 86400 + 50)])['unknown_usage_calls'] == 1  # still counted as unknown


def test_a_failed_retry_after_a_compression_is_skipped():
    rows = compacted('c', 0)
    rows.insert(2, failed('c', T + 40 * 86400 + 1.5))
    (e,) = compress.events(rows)
    assert (e['after'], e['rebuild'], e['unreported']) == (50_000, True, False)


def test_unreported_control_calls_leave_the_control_unchecked():
    b, a = shrunk()
    cb, ca = sessions(50_000, tag='x'), sessions(50_000, day=10, tag='y')
    checked = ex.compare(side(b), side(a), (side(cb), side(ca)))
    assert checked['verdict'] == 'improved'
    lost = [row('u', T + 12 * 86400, None, None, None, out=None)]
    v = ex.compare(side(b), side(a), (side(cb), side(ca + lost)))
    assert v['verdict'] == 'improved (control not checked)' and 'unknown usage' in v['note']


def test_context_command_says_why_it_is_unknown(tmp_path, capsys):
    cli.main(['context', '--home', str(tmp_path)])
    assert 'no main call recorded' in capsys.readouterr().out
    put(tmp_path, 1, T, 150_000)
    put(tmp_path, 2, T + 60, None)
    cli.main(['context', '--home', str(tmp_path)])
    assert 'latest main call reported no prompt size' in capsys.readouterr().out
