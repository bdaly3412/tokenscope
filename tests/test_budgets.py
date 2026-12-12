import json
import sqlite3
import time

import pytest

from tokenscope.budgets import percentile, round_up_2sf
from tokenscope.cli import main
from tokenscope.core import record

NOW = time.time()
DAY = 86400


def call(db, n, start, write=0):
    usage = {'input_tokens': 1000, 'cache_read_tokens': 0, 'cache_write_tokens': write, 'output_tokens': 10,
             'prompt_tokens': 1000 + write}
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': 's', 'started_at': start,
                                           'ended_at': start + 1, 'usage': usage, 'provider': 'p'})


def make_home(tmp_path, per_day, write=40_000):
    """per_day[k] = calls (each a cache rebuild when write > 0) in the 24h window ending k days ago."""
    home = tmp_path / 'hermes'
    (home / 'tokenscope').mkdir(parents=True)
    n = 0
    for k, count in enumerate(per_day):
        for i in range(count):
            n += 1
            call(home / 'tokenscope' / 'ledger.sqlite3', n, NOW - k * DAY - 600 - i, write)
    return home


def run(capsys, *args):
    code = main(['budgets', *args])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def suggest_json(capsys, home, *args):
    code, out, _ = run(capsys, 'suggest', '--home', str(home), '--json', *args)
    return code, json.loads(out)


def rule(data, key):
    return next(r for r in data['rules'] if r['key'] == key)


def test_percentile_and_rounding_maths():
    assert percentile([5, 1, 3, 2, 4], 100) == 5 and percentile([5, 1, 3, 2, 4], 50) == 3
    assert percentile(list(range(1, 101)), 95) == 95 and percentile([7], 1) == 7
    assert round_up_2sf(1234) == 1300 and round_up_2sf(1200) == 1200 and round_up_2sf(100 * 1.2) == 120
    assert round_up_2sf(3.61) == 3.7 and round_up_2sf(0.0123) == 0.013 and round_up_2sf(99.1) == 100
    assert round_up_2sf(3.6, integer=True) == 4 and round_up_2sf(12.0, integer=True) == 12
    assert isinstance(round_up_2sf(1234), int)


def test_suggest_percentile_headroom_and_exclusions(tmp_path, capsys):
    # 9 covered days with 1..9 rebuilds; the oldest day (50 rebuilds) starts before its window is covered
    home = make_home(tmp_path, [1, 2, 3, 4, 5, 6, 7, 8, 9, 50])
    code, data = suggest_json(capsys, home)
    d = rule(data, 'max_cache_rebuilds_per_day')
    assert code == 0 and d['periods_used'] == 9 and d['excluded_not_covered'] == 19 and d['excluded_unknown'] == 0
    assert d['percentile_value'] == 9 and d['limit'] == 11  # ceil(9 * 1.2 = 10.8)
    assert data['budgets']['max_cache_rebuilds_per_day'] == 11
    code, data = suggest_json(capsys, home, '--percentile', '50', '--headroom', '2')
    assert rule(data, 'max_cache_rebuilds_per_day')['limit'] == 10  # p50 of 1..9 is 5, x2
    assert data['percentile'] == 50 and data['headroom'] == 2


def test_unknown_period_is_excluded_and_counted(tmp_path, capsys):
    home = make_home(tmp_path, [1] * 10)
    with sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3') as db:
        db.execute("UPDATE requests SET input_tokens = NULL WHERE request_id = 'r3'")
    _, data = suggest_json(capsys, home)
    d = rule(data, 'max_weighted_day')
    assert d['excluded_unknown'] == 1 and d['periods_used'] == 8 and d['limit'] > 0  # 9 covered - 1 unknown


def test_not_enough_history_and_never_zero(tmp_path, capsys):
    code, data = suggest_json(capsys, make_home(tmp_path / 'a', [1, 1, 1]))
    assert 'max_weighted_day' not in data['budgets'] and 'max_cache_rebuilds_per_day' not in data['budgets']
    assert rule(data, 'max_weighted_day')['reason'] == 'not enough history: 2 covered days (need 7)'
    assert 'weeks' in rule(data, 'max_weighted_week')['reason']
    # plenty of history but never a rebuild: p95 is 0 -> no rebuild budget, other rules still suggested
    code, data = suggest_json(capsys, make_home(tmp_path / 'b', [1] * 10, write=0))
    assert code == 0 and 'max_cache_rebuilds_per_day' not in data['budgets'] and 'max_weighted_day' in data['budgets']
    assert '0' in rule(data, 'max_cache_rebuilds_per_day')['reason'] and all(v > 0 for v in data['budgets'].values())
    assert rule(data, 'max_context_pct')['limit'] is None


def test_no_ledger_is_not_enough_history(tmp_path, capsys):
    home = tmp_path / 'hermes'
    (home / 'tokenscope').mkdir(parents=True)
    code, data = suggest_json(capsys, home)
    assert code == 3 and data['budgets'] == {} and all(r['limit'] is None for r in data['rules'])


def test_round_trip_write_then_check_passes(tmp_path, capsys):
    home = make_home(tmp_path, [3, 1, 2, 3, 1, 2, 3, 1, 2, 3])
    code, out, _ = run(capsys, 'suggest', '--home', str(home), '--write')
    path = home / 'tokenscope' / 'budgets.json'
    assert code == 0 and path.exists() and 'wrote' in out
    doc = json.loads(path.read_text(encoding='utf-8'))
    assert set(doc) <= {'max_weighted_5h', 'max_weighted_day', 'max_weighted_week', 'max_cache_rebuilds_per_day'}
    assert 'max_weighted_day' in doc and not any(k.startswith('_') for k in doc)  # schema only, no metadata
    assert main(['check', '--home', str(home), '--json']) == 0
    capsys.readouterr()
    code, out, err = run(capsys, 'show', '--home', str(home), '--json')
    shown = json.loads(out)
    assert code == 0 and shown['valid'] is True and shown['budgets']['max_weighted_day'] == doc['max_weighted_day']


def test_write_refuses_existing_unless_force(tmp_path, capsys):
    home = make_home(tmp_path, [2] * 10)
    path = home / 'tokenscope' / 'budgets.json'
    path.write_text('{"max_weighted_day": 1}')
    code, _, err = run(capsys, 'suggest', '--home', str(home), '--write')
    assert code == 2 and '--force' in err and path.read_text() == '{"max_weighted_day": 1}'
    listing = sorted(p.name for p in (home / 'tokenscope').iterdir())
    code, _, _ = run(capsys, 'suggest', '--home', str(home), '--write', '--force')
    assert code == 0 and json.loads(path.read_text())['max_weighted_day'] > 1
    assert sorted(p.name for p in (home / 'tokenscope').iterdir()) == listing  # nothing new: no stray temp file


def test_suggest_without_write_writes_nothing_and_explains(tmp_path, capsys):
    home = make_home(tmp_path, [2] * 10)
    code, out, _ = run(capsys, 'suggest', '--home', str(home))
    assert code == 0 and not (home / 'tokenscope' / 'budgets.json').exists()
    assert 'p95' in out and 'headroom' in out and 'not written' in out and 'periods used' in out


def test_nothing_to_write_exits_3_without_creating_file(tmp_path, capsys):
    home = make_home(tmp_path, [])
    code, _, err = run(capsys, 'suggest', '--home', str(home), '--write')
    assert code == 3 and 'nothing to write' in err and not (home / 'tokenscope' / 'budgets.json').exists()


def test_json_shape(tmp_path, capsys):
    _, data = suggest_json(capsys, make_home(tmp_path, [2] * 10))
    assert {'label', 'days', 'percentile', 'headroom', 'budgets', 'rules', 'written'} <= set(data) and data['written'] is None
    assert {'key', 'periods_used', 'excluded_not_covered', 'excluded_unknown', 'percentile_value', 'limit', 'reason'
            } <= set(data['rules'][0])


def test_show_missing_and_invalid(tmp_path, capsys):
    home = make_home(tmp_path, [1])
    code, _, err = run(capsys, 'show', '--home', str(home))
    assert code == 3 and 'no budgets.json' in err
    (home / 'tokenscope' / 'budgets.json').write_text('{"typo": 1}')
    code, out, err = run(capsys, 'show', '--home', str(home))
    assert code == 3 and 'unknown keys' in err
    code, out, _ = run(capsys, 'show', '--home', str(home), '--json')
    d = json.loads(out)
    assert code == 3 and d['exists'] is True and d['valid'] is False and 'unknown keys' in d['error']
    (home / 'tokenscope' / 'budgets.json').write_text('{"max_weighted_day": 5}')
    code, out, _ = run(capsys, 'show', '--home', str(home))
    assert code == 0 and 'valid' in out and 'max_weighted_day' in out


def test_bad_percentile_is_a_usage_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        main(['budgets', 'suggest', '--home', str(tmp_path), '--percentile', '101'])
    assert e.value.code == 2
