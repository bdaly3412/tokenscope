"""claims.py and the counting rules of measure.py against independent references: brute force over every admissible value."""
import itertools
import math
import random

import pytest

from tokenscope import claims, measure

W = dict(uncached=1.0, cache_read=0.1, cache_write=1.25, output=5.0)
INF = math.inf


def reference(dear, cheap, threshold, seed, reps):
    """The claim for one exact population, written without claims.py: percentiles of a seeded resample of whole units."""
    ratio = lambda s, empty: sum(c for c, _ in s) / sum(n for _, n in s) if sum(n for _, n in s) else empty
    rng, out = random.Random(seed), []
    for _ in range(reps):
        a, b = rng.choices(cheap, k=len(cheap)), rng.choices(dear, k=len(dear))
        out.append(ratio(a, INF) - ratio(b, 0.0))
    out.sort()
    b = ratio(dear, 0.0)
    return b > 0 and out[int(.95 * reps) - 1] < 0 and (b - ratio(cheap, INF)) / b >= threshold - 1e-12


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
        assert got == reference([(a, n) for a, _, n in dear], [(a, n) for a, _, n in cheap], .1, seed, 60)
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


@pytest.mark.parametrize('dear, cheap', [([], [(1, 1, 1)]), ([(1, 1, 1)], []), ([(0, 9, 1)], [(0, 0, 1)]), ([(9, 9, 1)], [(1, INF, 1)]),
                                         ([(9, 9, 0)], [(1, 1, 1)]), ([(9, 9, 1)], [(1, 1, 0)])])
def test_nothing_to_compare_is_no_claim(dear, cheap):
    assert claims.worst_case(dear, cheap) is None and not claims.cheaper(dear, cheap)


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
