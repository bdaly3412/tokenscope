"""#270 and #274: a budget, a routing policy and a re-priced task answer with the calls that are known to be missing.

OpenCode rows and totals go through the real ingest from a synthetic database. One uncached prompt token costs one unit.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_capture import ingest
from test_json_schemas import SCHEMAS
from test_json_schemas import check as valid
from test_measurement_integrity import DAY, cli

from tokenscope import capture, gate, sdk
from tokenscope.cli import main

SIZES = ('input_tokens', 'cache_write_tokens')


def small_day(tmp_path, beyond, at=600, since=20):
    """One call of 100 tokens `at` seconds ago, in a session whose own total has `beyond` more; recorded for `since` days."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - since * DAY, 1, 0), ('s', now - at, 100, beyond)])
    return home


def resize(home, **columns):
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:
        done = db.execute(f"UPDATE session_capture SET {', '.join(f'{k} = ?' for k in columns)} WHERE session = ?",
                          (*columns.values(), capture.digest('s'))).rowcount
    assert done == 1


def gate_of(capsys, home, *args, code=0):
    d = cli(capsys, 'check', '--home', home, '--json', *args, code=code)
    assert valid(SCHEMAS / 'check.json', d) == []
    return d['rules'][0]


# ---- check -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('beyond, status, code', [(0, 'ok', 0), (500, 'ok', 0), (900, 'ok', 0), (901, 'unknown', 4), (5000, 'unknown', 4)])
def test_a_limit_holds_only_with_the_use_that_was_not_stored(tmp_path, capsys, beyond, status, code):
    home = small_day(tmp_path, beyond)
    r = gate_of(capsys, home, '--max-day', '1000', '--strict', code=code)
    assert (r['status'], r['observed'], r['observed_max']) == (status, 100, 100 + beyond)
    assert (r.get('capture_gap_sessions'), r.get('capture_gap_at_most')) == ((1, beyond) if beyond else (None, None))
    assert ('agent:opencode counted more use in 1 session than its recorded calls hold' in r['reason']) is bool(beyond)
    assert main(['check', '--home', str(home), '--max-day', '1000', '--strict']) == code
    out = capsys.readouterr().out
    assert f'exit {code}' in out and (not beyond or f'up to {beyond:,} units' in out.split('weighted_day', 1)[1])


def test_a_breach_on_recorded_use_stands_beside_a_gap(tmp_path, capsys):
    r = gate_of(capsys, small_day(tmp_path, 5000), '--max-day', '99', code=1)
    assert (r['status'], r['state'], r['observed_max']) == ('breach', 'breach', 5100) and 'counted more use' in r['reason']


def test_a_gap_of_unknown_size_leaves_no_upper_end(tmp_path, capsys):
    home = small_day(tmp_path, 5)
    resize(home, input_tokens=None)
    r = gate_of(capsys, home, '--max-day', '1e12', '--strict', code=4)
    assert (r['status'], r['observed_max'], r['capture_gap_at_most']) == ('unknown', None, None) and 'not known' in r['reason']


def test_a_gap_counts_in_every_window_that_its_session_touches(tmp_path, capsys):
    home = small_day(tmp_path, 5000, at=2 * DAY)
    d = cli(capsys, 'check', '--home', home, '--json', '--max-5h', '1000', '--max-day', '1000', '--max-week', '1000')
    assert {r['rule']: r['status'] for r in d['rules']} == dict(weighted_5h='ok', weighted_day='ok', weighted_week='unknown')
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:  # the session went on until a minute ago
        db.execute('UPDATE session_capture SET last_at = ? WHERE session = ?', (time.time() - 60, capture.digest('s')))
    d = cli(capsys, 'check', '--home', home, '--json', '--max-5h', '1000', '--max-day', '1000', '--max-week', '1000')
    assert {r['status'] for r in d['rules']} == {'unknown'}


def test_a_gap_may_belong_to_any_route_of_its_ledger_and_to_no_other_profile(tmp_path, capsys):
    home = small_day(tmp_path, 5000)
    budgets = dict(routes={'p': {'max_weighted_day': 1000, 'max_weighted_week': 10_000}})
    (home / 'tokenscope').mkdir(exist_ok=True)
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps(budgets), encoding='utf-8')
    d = cli(capsys, 'check', '--home', home, '--json')
    assert [(r['route'], r['rule'], r['status']) for r in d['rules']] == [('p', 'weighted_day', 'unknown'), ('p', 'weighted_week', 'ok')]
    assert all('may be of this route' in r['reason'] for r in d['rules'])
    others = gate.evaluate(home, ['default'], dict(max_weighted_day=1000), time.time())
    assert 'counted more use' not in others[0]['reason'] and 'capture_gap_sessions' not in others[0]


@pytest.mark.parametrize('gap, rebuilds, waste', [
    ((29_999, 29_999), 'ok', 'ok'), ((30_000, 30_000), 'unknown', 'unknown'), ((90_000, 100), 'ok', 'ok'),
    ((90_000, None), 'unknown', 'unknown'), ((None, None), 'unknown', 'unknown')])
def test_a_missing_call_may_be_a_rebuild_if_it_is_large_enough(tmp_path, monkeypatch, gap, rebuilds, waste):
    home = small_day(tmp_path, 5)
    resize(home, **dict(zip(SIZES, gap)))
    whole = {'read': {'s'}}
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': whole})))
    budgets = dict(max_cache_rebuilds_per_day=0, max_waste_tokens_per_day=20_000)
    got = {r['rule']: r for r in gate.evaluate(home, None, budgets, time.time())}
    assert got['cache_rebuilds_per_day']['status'] == rebuilds and got['waste_tokens_per_day']['status'] == waste, got
    assert all('counted more use' in r['reason'] and r['capture_gap_sessions'] == 1 for r in got.values())


def test_waste_is_not_known_for_a_session_without_any_stored_call(tmp_path, monkeypatch):
    """Its tool output is not read either, so not even a small gap says that nothing was wasted."""
    home, now = tmp_path / 'h', time.time()
    ingest(home, tmp_path, [('old', now - 20 * DAY, 1, 0), ('s', now - 600, 100, 0), ('lost', now - 600, None, 50)])
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': {'read': {'s'}}})))
    (r, w) = gate.evaluate(home, None, dict(max_cache_rebuilds_per_day=0, max_waste_tokens_per_day=10**9), now)
    assert (r['status'], w['status']) == ('ok', 'unknown') and 'whose waste is not known' in w['reason']


def test_a_larger_gap_never_turns_unknown_or_breach_into_ok(tmp_path, monkeypatch):
    rng, home = random.Random(270), small_day(tmp_path, 5)
    monkeypatch.setattr(gate.sources, 'load_outputs', lambda *a, **k: ([], dict(hermes=set(), claude=set(), agents={'opencode': {'read': {'s'}}})))
    rank, seen = dict(ok=0, unknown=1, breach=1), set()
    for _ in range(40):
        budgets = dict({k: rng.choice((50, 500, 40_000, 200_000)) for k in gate.ROUTE_KEYS}, max_cache_rebuilds_per_day=rng.randint(0, 3),
                       max_waste_tokens_per_day=rng.choice((0, 40_000, 100_000)),
                       routes={'p': {'max_weighted_day': rng.choice((50, 500, 40_000))}})
        a, b = sorted(rng.choice((0, 10, 1000, 35_000, 150_000)) for _ in range(2)), sorted(rng.choice((0, 40, 31_000, 95_000)) for _ in range(2))
        steps = [dict(zip(SIZES, x)) for x in ((0, 0), (a[0], b[0]), (a[1], b[1]), (None, None))]
        before = breached = None
        for size in steps:
            resize(home, **size)
            rules = gate.evaluate(home, None, budgets, time.time())
            seen |= {r['status'] for r in rules}
            now = [rank[r['status']] for r in rules]
            assert before is None or all(x <= y for x, y in zip(before, now)), (budgets, size, rules)
            assert before is None or [r['status'] == 'breach' for r in rules] == breached  # a gap proves no breach
            before, breached = now, [r['status'] == 'breach' for r in rules]
    assert seen == {'ok', 'unknown', 'breach'}
