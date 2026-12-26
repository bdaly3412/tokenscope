"""measure.py against a brute-force oracle, exhaustively within small bounds, plus seeded metamorphic checks end to end.

The oracle enumerates every way the missing counters could have been filled in and prices each one with its own formula.
It imports nothing from TokenScope that computes a cost.
"""
import itertools
import json
import math
import random
import time
from fractions import Fraction

import pytest
from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope import experiment, measure

W = {'uncached': 1.0, 'cache_read': 0.1, 'cache_write': 1.25, 'output': 5.0}
EXACT = {'uncached': Fraction(1), 'cache_read': Fraction(1, 10), 'cache_write': Fraction(5, 4), 'output': Fraction(5)}
KEYS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens')
SMALL = (None, 0, 1, 2, 3, 4)


def completions(i, o, r, w, top):
    """Exact cost of every (input, output, read, write) that agrees with the reported counters, missing ones up to `top`."""
    span = range(top + 1)
    for ii, oo, rr, ww in itertools.product(*([x] if x is not None else span for x in (i, o, r, w))):
        if rr + ww <= ii:
            yield (ii - rr - ww) * EXACT['uncached'] + rr * EXACT['cache_read'] + ww * EXACT['cache_write'] + oo * EXACT['output']


def test_bounds_are_the_exact_extremes_for_every_small_row():
    """All 6^4 rows with counters missing or 0..4: the ends are reached, nothing lies outside, inf only when nothing caps it."""
    n = 0
    for values in itertools.product(SMALL, repeat=4):
        i, o, r, w = values
        lo, hi = measure.bounds(dict(zip(KEYS, values)), W)
        costs = list(completions(*values, top=9))
        n += 1
        if not costs:  # contradictory: cache parts above the input total
            assert (lo, hi) == (0.0, math.inf)
            continue
        assert lo == pytest.approx(float(min(costs)))
        if i is None or o is None:
            assert hi == math.inf
            assert max(completions(*values, top=9)) > max(completions(*values, top=8))  # and it does keep growing
        else:
            assert hi == pytest.approx(float(max(costs)))
        assert measure.usage_known(dict(zip(KEYS, values))) == (None not in values and r + w <= i)
    assert n == 1296


def test_hiding_a_counter_never_narrows_the_interval():
    for values in itertools.product(range(5), repeat=4):
        if values[2] + values[3] > values[0]:
            continue
        full = measure.bounds(dict(zip(KEYS, values)), W)
        assert full[0] == pytest.approx(full[1])
        for mask in itertools.product((0, 1), repeat=4):
            lo, hi = measure.bounds({k: None if m else v for k, v, m in zip(KEYS, values, mask)}, W)
            assert lo <= full[0] + 1e-9 and hi >= full[1] - 1e-9


ENDS = (0, 1, 2, 3, 5, math.inf)
SPANS = [(a, b) for a in ENDS for b in ENDS if a <= b and a != math.inf]


def points(span):
    return [x for x in range(int(span[0]), 41) if x <= span[1]]


def test_change_contains_every_possible_change_and_is_tight():
    for before, after in itertools.product(SPANS, SPANS):
        got = measure.change(before, after)
        possible = [Fraction(a - b, b) for b in points(before) if b for a in points(after)]
        if before[1] == 0:
            assert got is None
            continue
        assert min(possible) >= got[0] - 1e-9 and max(possible) <= got[1] + 1e-9
        if math.inf not in (*before, *after) and before[0]:
            assert got == pytest.approx((float(min(possible)), float(max(possible))))


def test_compliance_agrees_with_every_possible_total():
    for span, limit in itertools.product(SPANS, range(7)):
        over = {x > limit for x in points(span)}
        assert measure.compliance(span, limit) == {(True,): 'breach', (False,): 'ok'}.get(tuple(over), 'unknown')


def sessions(values, failed=0):
    """Metrics of a window with one answered call per session, straight from rows (no ledger): (value or None) per call."""
    rows = [dict(profile='p', session_id=f's{i}', kind='main', outcome='success', started_at=1000.0 + i, ended_at=1001.0 + i,
                 model='m', aux_task=None, input_tokens=v, output_tokens=None if v is None else 0,
                 cached_input_tokens=None if v is None else 0, cache_write_tokens=None if v is None else 0)
            for i, v in enumerate(values)]
    rows += [dict(rows[i % len(rows)], outcome='failed', started_at=5000.0 + i, **dict.fromkeys(KEYS)) for i in range(failed)]
    return experiment.window_metrics(rows, {}, {}, 0, 10_000)


def test_removing_evidence_never_creates_an_improvement():
    """Metamorphic, seeded: take a comparison that is NOT an improvement, hide after-side usage, and it stays one."""
    rng, checked = random.Random(7), 0
    for _ in range(60):
        before = [rng.randint(800, 1200) for _ in range(30)]
        after = [rng.choice((100, 100, 100, 6000)) for _ in range(30)]
        if experiment.compare(sessions(before), sessions(after))['verdict'].startswith('improved'):
            continue
        checked += 1
        hidden = [None if a == 6000 else a for a in after]  # exactly the calls that show the change did not help
        assert not experiment.compare(sessions(before), sessions(hidden))['verdict'].startswith('improved')
    assert checked >= 20


def test_adding_failed_calls_never_strengthens_a_verdict():
    before, after = [1000] * 30, [500] * 30
    verdicts = [experiment.compare(sessions(before), sessions(after, failed=n))['verdict'].startswith('improved')
                for n in (0, 1, 5, 20, 60, 1000)]
    assert verdicts[0] and not verdicts[-1] and verdicts == sorted(verdicts, reverse=True)


def test_the_note_names_answered_calls_that_reported_nothing():
    v = experiment.compare(sessions([1000] * 30), sessions([500] * 30 + [None]))
    assert v['verdict'] == 'inconclusive (some usage unknown)' and v['note'].startswith('calls with unknown usage')


def population(home, seed):
    """Random ledgers in three profiles that reuse session ids. Returns the hand-kept truth: exact low end and call count."""
    rng, t = random.Random(seed), time.time() - 3 * 3600
    low, calls, failed, blind, ledgers = Fraction(0), 0, 0, 0, []
    for profile in ('default', 'coder', 'qa'):
        led = Ledger(home, profile)
        for i in range(rng.randint(20, 40)):
            sid = rng.choice(('s1', 's2', 's3', None))
            calls += 1
            kind = rng.random()
            if kind < 0.15:
                led.fail(sid, t + i)
                failed, blind = failed + 1, blind + 1
            elif kind < 0.25:
                led.ok(sid, t + i, None)
                blind += 1
            else:
                read, write, fresh, out = (rng.randint(0, 5000) for _ in range(4))
                led.ok(sid, t + i, usage(fresh + read + write, read, write, out))
                low += fresh + Fraction(read, 10) + Fraction(5 * write, 4) + 5 * out
        led.write()
        ledgers.append(led)
    return dict(low=low, calls=calls, failed=failed, blind=blind, ledgers=ledgers)


@pytest.mark.parametrize('seed', range(5))
def test_every_report_conserves_the_total_and_agrees(tmp_path, capsys, seed):
    home = tmp_path / 'h'
    truth = population(home, seed)
    models = cli(capsys, 'models', '--home', home, '--json')
    flat = cli(capsys, 'sessions', '--home', home, '--json', '--top', 1000)
    projects = cli(capsys, 'projects', '--home', home, '--json')
    assert models['calls'] == truth['calls'] and models['failed_calls'] == truth['failed']
    assert models['weighted_bounds'] == [math.floor(truth['low']), None]  # some call has no ceiling
    parts = flat['sessions'] + [flat['unattributed']]
    assert sum(p['calls'] for p in parts) == truth['calls']
    assert sum(p['weighted'] or 0 for p in parts) == pytest.approx(float(truth['low']), abs=len(parts))
    assert projects['total']['calls'] == truth['calls'] and projects['total']['unknown_usage_rows'] == truth['blind']
    assert projects['total']['weighted_bounds'] == models['weighted_bounds']
    split = sum(p['weighted'] or 0 for p in projects['projects']) + (projects['unattributed']['weighted'] or 0)
    assert split == pytest.approx(float(truth['low']), abs=len(projects['projects']) + 1)


def test_ingesting_the_same_events_again_changes_nothing(tmp_path, capsys):
    home = tmp_path / 'h'
    truth = population(home, 11)
    one = cli(capsys, 'models', '--home', home, '--json')
    for led in truth['ledgers']:
        random.Random(1).shuffle(led.rows)  # a different order must not matter either
        led.write()
    assert cli(capsys, 'models', '--home', home, '--json') == one


def test_all_usage_unknown_is_not_zero_anywhere(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    for i in range(50):
        led.fail('s', t + i)
    led.write()
    m = cli(capsys, 'models', '--home', home, '--json')
    assert m['weighted'] is None and m['weighted_bounds'] == [0, None] and m['failed_calls'] == 50
    d = cli(capsys, 'today', '--home', home, '--json')
    assert d['weighted_bounds'] == [0, None] or d['calls'] == 0  # just after midnight the calls belong to yesterday
    rule = cli(capsys, 'check', '--home', home, '--max-day', 1, '--strict', '--json', code=4)['rules'][0]
    assert rule['status'] == 'unknown'


def test_no_calls_is_an_exact_zero(tmp_path, capsys):
    home = tmp_path / 'h'
    led = Ledger(home)
    led.ok('s', time.time() - 3 * DAY, usage(1000))
    led.write()
    rule = cli(capsys, 'check', '--home', home, '--max-day', 1, '--json')['rules'][0]
    assert rule['status'] == 'ok' and rule['observed'] == 0


def test_large_counters_stay_exact(tmp_path, capsys):
    home, top, t = tmp_path / 'h', 2**31 - 1, time.time() - 600
    led = Ledger(home)
    for i in range(20):
        led.ok('s', t + i, usage(top, 0, 0, top))
    led.write()
    m = cli(capsys, 'models', '--home', home, '--json')
    assert m['weighted'] == 20 * 6 * top and m['weighted_bounds'] == [20 * 6 * top] * 2


def test_json_output_never_holds_infinity_or_nan(tmp_path, capsys):
    from tokenscope.cli import main
    home = tmp_path / 'h'
    population(home, 3)
    for cmd in ('models', 'sessions', 'projects', 'trend', 'today', 'week', 'windows', 'waste'):
        main([cmd, '--home', str(home), '--json'])
        json.loads(capsys.readouterr().out, parse_constant=lambda c: pytest.fail(f'{cmd} wrote {c}'))
