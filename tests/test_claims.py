"""claims.py and the counting rules of measure.py against independent references: brute force over every admissible value."""
import itertools
import math
import random

import pytest

from tokenscope import claims, measure, outcomes

W = dict(uncached=1.0, cache_read=0.1, cache_write=1.25, output=5.0)
INF = math.inf


def interval(dear, cheap, seed, reps):
    """(base, diff, lo, hi) of one exact population, written without claims.py: percentiles of a seeded resample of whole units."""
    ratio = lambda s, empty: sum(c for c, _ in s) / sum(n for _, n in s) if sum(n for _, n in s) else empty
    rng, out = random.Random(seed), []
    for _ in range(reps):
        a, b = rng.choices(cheap, k=len(cheap)), rng.choices(dear, k=len(dear))
        out.append(ratio(a, INF) - ratio(b, 0.0))
    out.sort()
    return ratio(dear, 0.0), ratio(cheap, INF) - ratio(dear, 0.0), out[int(.05 * reps)], out[int(.95 * reps) - 1]


def reference(dear, cheap, threshold, seed, reps):
    base, diff, _, hi = interval(dear, cheap, seed, reps)
    return base > 0 and hi < 0 and -diff / base >= threshold - 1e-12


def side(rng, base, hidden):
    """Units with a true cost and an interval that contains it; some units have count 0 (consumed, answered nothing)."""
    out = []
    for _ in range(rng.randint(4, 9)):
        c = rng.uniform(.7, 1.3) * base
        lo, hi = (c * rng.uniform(.5, 1), c * rng.uniform(1, 1.4)) if rng.random() < hidden else (c, c)
        out.append((lo, hi, rng.choice((0, 1, 1, 2))))
    return out


def test_a_claim_holds_for_every_value_the_missing_numbers_could_have():
    rng, made = random.Random(7), 0
    for seed in range(400):
        dear, cheap = side(rng, 100, .3), side(rng, rng.choice((30, 60, 90)), .3)
        if not claims.cheaper(dear, cheap, .1, seed, 60):
            continue
        made += 1
        for _ in range(8):  # any fill, including both ends
            pick = lambda s: [(rng.choice((lo, hi, rng.uniform(lo, hi))), n) for lo, hi, n in s]  # noqa: B023
            assert reference(pick(dear), pick(cheap), .1, seed, 60)
    assert made > 50  # otherwise the loop above says nothing


def test_with_nothing_missing_it_is_the_ordinary_test():
    rng, seen = random.Random(3), set()
    for seed in range(300):
        dear, cheap = side(rng, 100, 0), side(rng, rng.choice((30, 60, 90)), 0)
        got = claims.cheaper(dear, cheap, .1, seed, 60)
        exact = [(a, n) for a, _, n in dear], [(a, n) for a, _, n in cheap]
        assert got == reference(*exact, .1, seed, 60)
        assert claims.worst_case(dear, cheap, seed, 60) in (None, pytest.approx(interval(*exact, seed, 60)))
        seen.add(got)
    assert seen == {True, False}


def test_widening_any_interval_never_creates_a_claim():
    rng = random.Random(11)
    for seed in range(400):
        dear, cheap = side(rng, 100, .2), side(rng, rng.choice((60, 85, 95)), .2)
        before = claims.cheaper(dear, cheap, .1, seed, 60)
        s = rng.choice((dear, cheap))
        k = rng.randrange(len(s))
        s[k] = (s[k][0] * rng.choice((0, .5)), rng.choice((INF, s[k][1] * 2)), s[k][2])
        assert before or not claims.cheaper(dear, cheap, .1, seed, 60)


TWO = [(9, 9, 1)] * 2


@pytest.mark.parametrize('dear, cheap', [([], [(1, 1, 1)] * 2), (TWO, []), (TWO[:1], [(1, 1, 1)] * 2), (TWO, [(1, 1, 1)]),  # one unit shows no spread
                                         ([(0, 9, 1)] * 2, [(0, 0, 1)] * 2), (TWO, [(1, 1, 1), (1, INF, 1)]),
                                         ([(9, 9, 0)] * 2, [(1, 1, 1)] * 2), (TWO, [(1, 1, 0)] * 2)])
def test_nothing_to_compare_is_no_claim(dear, cheap):
    assert claims.worst_case(TWO, [(1, 1, 1)] * 2) == (9, -8, -8, -8) and claims.cheaper(TWO, [(1, 1, 1)] * 2)
    assert claims.worst_case(dear, cheap) is None and not claims.cheaper(dear, cheap)
    assert not claims.cheaper(TWO, [(1, 1, 1)] * 2, maybe=([], [(1, INF, 1)]))  # nor when it may be one of them


@pytest.mark.parametrize('dear, cheap, base, diff', [
    ([], [], 100, -50), ([(1, 1, 1)], [], 501 / 6, 50 - 501 / 6), ([(900, 900, 1), (7, 7, 0)], [], 100, -50),  # a cheap one weakens the dear side
    ([], [(200, 200, 1)], 100, 75 - 100), ([], [(1, 1, 1)], 100, -50), ([], [(100, 100, 0)], 100, 70 - 100)])  # a dear one the cheap side
def test_a_unit_that_may_not_belong_is_there_only_where_it_weakens_the_claim(dear, cheap, base, diff):
    got = claims.worst_case([(100, INF, 1)] * 5, [(0, 50, 1)] * 5, maybe=(dear, cheap))
    assert got[:2] == pytest.approx((base, diff)) and got[2] <= got[1] <= got[3] and got[2] < 0


def test_equal_costs_are_no_claim_and_a_saving_at_the_threshold_is_one():
    cheap = lambda cost: [(cost, cost, 1)] * 5
    assert not claims.cheaper(cheap(100), cheap(100)) and claims.cheaper(cheap(100), cheap(99)) and claims.cheaper(cheap(.1), cheap(.09))
    assert claims.cheaper(cheap(100), cheap(90), .1) and not claims.cheaper(cheap(100), cheap(90.1), .1)


def test_failed_call_limit_does_not_depend_on_the_calls():
    blank = dict(input_tokens=None, output_tokens=None, cached_input_tokens=None, cache_write_tokens=None)
    full = 1_000_000 * 1.25 + 64_000 * 5
    assert measure.claim_bounds(dict(blank, outcome='failed'), W) == (0, full)
    assert measure.claim_bounds(dict(blank, outcome='failed'), W, 2.0, context=200_000) == (0, 2 * (250_000 + 320_000))
    assert measure.claim_bounds(dict(blank, outcome='success'), W) == (0, INF)  # an answer has no assumed limit
    assert measure.claim_bounds(dict(blank, outcome='stream_handoff'), W) == (0, INF)
    known = dict(input_tokens=10, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0, outcome='failed')
    assert measure.claim_bounds(known, W) == (10, 10)
    # the assumed limit covers every call that fits the assumed context and answer
    assert max(measure.bounds(dict(input_tokens=10**6, output_tokens=64_000, cached_input_tokens=r, cache_write_tokens=w), W)[1]
               for r, w in ((0, 0), (0, 10**6), (10**6, 0), (5 * 10**5, 5 * 10**5))) <= full


def test_tally_and_total_agree_with_every_way_of_filling_the_gaps():
    for flags in itertools.chain.from_iterable(itertools.product((True, False, None), repeat=n) for n in range(5)):
        count, unknown = measure.tally(flags)
        truths = {sum(f) for f in itertools.product(*[(True, False) if f is None else (f,) for f in flags])}
        assert unknown == flags.count(None)
        assert (count is None) == (bool(flags) and unknown == len(flags))
        assert (min(truths), max(truths)) == ((count or 0), (count or 0) + unknown)
    assert measure.total([]) == 0 and measure.total([0, None]) == 0 and measure.total([None]) is None and measure.total([2, None, 3]) == 5


def test_an_interval_is_within_a_limit_only_as_a_whole():
    judge = lambda lo, hi: measure.compliance((lo, hi), 10)
    assert [judge(*x) for x in ((0, 10), (10, 10), (10, 11), (0, INF), (11, INF), (10.1, 10.1))] == ['ok', 'ok', 'unknown', 'unknown', 'breach', 'breach']


@pytest.mark.parametrize('before, after, want, text', [
    ((100, 100), (50, 50), [-50, -50], 'between -50% and -50%'),
    ((100, 200), (100, 150), [-50, 50], 'between -50% and +50%'),
    ((100, INF), (100, 150), [-100, 50], 'between -100% and +50%'),  # no ceiling before: it may have been any amount more
    ((100, 200), (300, INF), [50, None], 'at least +50%'),
    ((0, 200), (100, 100), [-50, None], 'at least -50%'),  # it may have been nothing before
    ((300, 300), (100, 200), [-67, -33], 'between -67% and -33%'),  # rounded outwards
    ((0, 0), (5, 5), None, None)])
def test_a_change_is_as_wide_as_its_two_periods_allow(before, after, want, text):
    assert measure.pct_range(before, after) == want and (want is None or measure.pct_range_text(want) == text)


@pytest.mark.parametrize('pair, public, text', [((0, 0), [0, 0], '0'), ((1200, 1200), [1200, 1200], '1,200'), ((0.4, 1.2), [0, 2], 'between 0 and 2'),
                                                ((5, INF), [5, None], 'at least 5'), ((0, INF), [0, None], 'unknown')])
def test_an_interval_is_rounded_outwards_and_its_open_end_is_said(pair, public, text):
    assert measure.public(pair) == public and measure.span_text(public) == text


@pytest.mark.parametrize('part, rest, share', [((30, 50), (10, 70), .3), ((30, INF), (0, 0), 1), ((30, 30), (10, INF), 0), ((0, 9), (0, 0), 0)])
def test_the_least_share_is_the_least_part_against_the_most_of_the_rest(part, rest, share):
    assert measure.least_share(part, rest) == share


def test_a_cache_read_share_is_over_the_calls_that_reported_both_halves():
    row = lambda i, r, w=0: dict(input_tokens=i, cached_input_tokens=r, cache_write_tokens=w, output_tokens=None)
    assert measure.cache_read_share([row(100, 50), row(100, 0, None), row(300, 300)]) == .7  # a missing write or output does not matter
    left_out = [row(1000, None), row(None, 900), row(100, 60, 41)]  # half missing, or contradictory
    assert measure.cache_read_share([row(100, 60, 40), *left_out]) == .6
    assert measure.cache_read_share(left_out) is None and measure.cache_read_share([row(0, 0)]) is None


def test_only_a_group_that_reads_and_never_writes_is_silent_about_writes():
    row = lambda model, read, write: dict(profile='p', provider='x', model=model, cached_input_tokens=read, cache_write_tokens=write)
    rows = [row('mute', 5, 0), row('mute', 0, 0), row('wrote once', 5, 0), row('wrote once', 0, 1), row('no cache', 0, 0), row('unsaid', None, None)]
    silent = measure.silent_writers(rows)
    assert silent == {('p', 'x', 'mute')}
    assert [measure.cache_write(r, silent) for r in rows] == [None, None, 0, 1, 0, None]


def call(sid, n, cost, start, outcome='success', profile='a'):
    known = cost is not None
    return dict(event_id=f'{sid}-{n}', profile=profile, session_id=sid, kind='main', model='m', started_at=start, ended_at=start + 1, outcome=outcome,
                input_tokens=cost, output_tokens=0 if known else None, cached_input_tokens=0 if known else None, cache_write_tokens=0 if known else None)


OLD = call('old', 0, 0, -86400)  # the profile was recorded long before the calls below: none of their sessions began before that


def task(i, passed, sid=None, start=None, end=None):
    return dict(id=i, passed=passed, session_id=sid, start=start, end=end)


def test_claim_units_keep_every_task():
    rows = [OLD, call('s1', 0, 100, 1), call('child', 0, 10, 2), call('s2', 0, None, 3), call('s3', 0, None, 4, 'failed'), call('s4', 0, 7, 50)]
    tasks = [task('known', True, 's1'), task('silent answer', False, 's2'), task('failed call', True, 's3'), task('lost link', False, 'gone'),
             task('by time', True, start=49, end=51)]
    joined = outcomes.join(tasks, rows, {'child': dict(parent='s1')})
    assert [t['link'] for t in joined] == ['session', 'session', 'session', None, 'window']
    assert outcomes.claim_units(joined) == [(110, 110, 1), (0, INF, 0), (0, 1_570_000, 1), (0, INF, 0), (0, INF, 1)]


def test_tasks_that_share_calls_are_one_unit_and_each_call_counts_once():
    rows = [OLD, call('p', 0, 100, 1), call('c1', 0, 10, 2), call('c2', 0, 1, 3), call('q', 0, 5, 4)]
    meta = {'c1': dict(parent='p'), 'c2': dict(parent='p')}
    joined = outcomes.join([task('p', True, 'p'), task('c1', True, 'c1'), task('c2', False, 'c2'), task('q', True, 'q')], rows, meta)
    assert sorted(outcomes.claim_units(joined)) == [(5, 5, 1), (111, 111, 2)]


def test_a_session_id_used_by_two_profiles_has_no_known_cost():
    rows = [call('p', 0, 100, 1), call('s', 0, 10, 2), call('s', 1, 10, 3, profile='b')]
    joined = outcomes.join([task('p', True, 'p'), task('s', True, 's')], rows, {'s': dict(parent='p')})
    assert outcomes.claim_units(joined) == [(100, INF, 1), (0, INF, 1)]


def test_erasing_task_evidence_never_creates_a_claim():
    """Blank a usage block, or lose a task's link, in a random cohort: no direction is claimed that was not claimed before."""
    rng, claimed, changed = random.Random(5), 0, 0
    for seed in range(300):
        rows, sides = [OLD], []
        for name, base in (('b', 100), ('a', rng.choice((50, 80, 100, 130)))):
            tasks = []
            for i in range(rng.randint(5, 9)):
                sid = f'{name}{i}'
                tasks.append(task(sid, rng.random() < .8, sid))
                rows += [call(sid, k, rng.randint(base // 2, base), len(rows), rng.choice(('success', 'success', 'failed'))) for k in range(rng.randint(1, 3))]
            sides.append(tasks)

        def verdicts(rows, sides, seed=seed):
            b, a = (outcomes.claim_units(outcomes.join(s, rows, {})) for s in sides)
            return claims.cheaper(b, a, .1, seed, 60), claims.cheaper(a, b, 0, seed, 60)
        full = verdicts(rows, sides)
        for _ in range(4):
            r2, s2 = list(rows), [list(s) for s in sides]
            if rng.random() < .5:
                k = rng.randrange(len(rows))
                r2[k] = dict(r2[k], **dict.fromkeys(measure.COUNTERS))
            else:
                s = rng.choice(s2)
                k = rng.randrange(len(s))
                s[k] = dict(s[k], session_id=None)
            less = verdicts(r2, s2)
            assert all(f or not x for f, x in zip(full, less, strict=True))
            changed += full != less
        claimed += any(full)
    assert claimed > 50 and changed > 20  # otherwise nothing was tested


def test_only_sessions_of_named_profiles_are_kept_apart():
    """A row without a profile owns no session id, and is not renamed to one of a profile called None."""
    rows = [dict(session_id='s', profile='a'), dict(session_id='s', profile=None), dict(session_id=None, profile='a'), dict(session_id=None, profile='b')]
    assert measure.separate_sessions(rows)[0] == rows
    got = measure.separate_sessions([*rows, dict(session_id='s', profile='b')])[0]
    assert [r['session_id'] for r in got] == ['s@a', 's', None, None, 's@b'] and got[0]['recorded_id'] == 's' and got[1:4] == rows[1:]


def test_a_report_without_one_ledger_has_no_upper_ends_and_shares_of_known_usage():
    report = dict(weighted_bounds=[5, 5], change_pct=3, change_pct_bounds=[1, 5], share_basis='total', sessions=dict(used_bounds=[1, 1]), models=[dict(used_bounds=[2, 9])])
    assert measure.incomplete(report, []) == report
    assert measure.incomplete(report, ['p']) == dict(
        weighted_bounds=[5, None], change_pct=None, change_pct_bounds=None, share_basis='known usage', sessions=dict(used_bounds=[1, 1]),
        models=[dict(used_bounds=[2, None], lower_bound=True)], unreadable_ledgers=['p'])
