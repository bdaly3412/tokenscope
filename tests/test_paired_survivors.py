"""paired.py: the numbers a paired verdict rests on. Each test failed against a planted fault that the other tests let through."""
import math

import pytest

from tokenscope import paired


@pytest.mark.parametrize('df,p,q', [(1, 0.9, 3.077683537175253), (4, 0.95, 2.131846786326649), (30, 0.995, 2.749995653567231),
                                    (1, 0.999, 318.3088389855501)])
def test_t_quantiles_far_from_the_usual_ones(df, p, q):
    """Reference values of scipy.stats.t.ppf."""
    assert paired.t_quantile(p, df) == pytest.approx(q, rel=1e-9)


@pytest.mark.parametrize('k,n,upper', [(0, 10, 1 - 0.025 ** 0.1), (9, 10, 0.975 ** 0.1), (10, 10, 1.0)])
def test_the_upper_end_of_a_share(k, n, upper):
    """Clopper-Pearson, where it has a closed form: none or all but one of n; all of n has no end below 1."""
    assert paired.share_upper(k, n) == pytest.approx(upper, abs=1e-8)


def test_the_sign_flip_p_of_many_pairs_agrees_with_the_exact_one():
    """17 pairs are sampled, 16 are counted: alike data gives alike p, and the sample is two-sided."""
    d = [0.3, -0.1, 0.2, 0.4, -0.2, 0.1, 0.25, 0.05, -0.15, 0.35, 0.1, 0.2, -0.05, 0.15, 0.3, 0.1]
    exact, sampled = paired.signflip_p(d), paired.signflip_p([*d, 0.0], reps=20000)
    assert sampled == pytest.approx(exact, abs=0.005) and sampled == pytest.approx(paired.signflip_p([-x for x in d] + [0.0]), abs=1e-12)
    assert paired.signflip_p([1.0] * 17, reps=999) == pytest.approx(1 / 1000)  # never 0: the data itself is one of the flips


@pytest.mark.parametrize('sigma,saving,n', [(0.32, 0.2, 19), (0.32, 0.3, 9), (0.32, 0.15, 33), (0.32, 0.1, 75)])
def test_the_pairs_needed_are_those_of_the_design_note(sigma, saving, n):
    """docs/experiment-design.md, "Power, for cost alone": 9 tasks for a 30% saving, 18 to 19 for 20%, 33 for 15%, 75 for 10%."""
    assert paired.pairs_needed(sigma, saving) == pytest.approx(n, abs=1)
    assert paired.pairs_needed(sigma, saving, power=0.9) > paired.pairs_needed(sigma, saving, power=0.7)
    assert paired.pairs_needed(sigma, saving, alpha=0.01) > paired.pairs_needed(sigma, saving)


@pytest.mark.parametrize('bad', [(0, 0.2), (0.3, 0), (0.3, 1), (-1, 0.2)])
def test_impossible_questions_are_refused(bad):
    with pytest.raises(ValueError):
        paired.pairs_needed(*bad)


def test_a_cap_on_the_pairs_is_an_answer_of_none():
    need = paired.pairs_needed(0.32, 0.1)
    assert paired.pairs_needed(0.32, 0.1, cap=need) == need and paired.pairs_needed(0.32, 0.1, cap=need - 1) is None


@pytest.mark.parametrize('lo,hi,threshold,verdict', [
    (0.8, 0.89, 0.1, 'saves'), (0.8, 0.9, 0.1, 'no detectable difference'), (1.01, 1.2, 0.0, 'costs more'),
    (1.0, 1.2, 0.0, 'no detectable difference'), (0.8, 1.0, 0.0, 'no detectable difference')])
def test_a_ratio_interval_must_lie_wholly_past_its_line(lo, hi, threshold, verdict):
    assert paired.verdict(dict(interval=[lo, hi]), threshold) == verdict


def test_pairs_that_all_have_one_ratio_show_no_variation():
    iv = paired.ratio_interval([math.log(0.5)] * 5)
    assert iv['degenerate'] and paired.verdict(iv) == 'no variation'
    assert not paired.ratio_interval([-0.69, -0.70])['degenerate']


def test_price_corners_need_the_same_answer_everywhere():
    cell = lambda cr, out: dict(input_tokens=1000, cache_read_tokens=cr, cache_write_tokens=0, output_tokens=out)
    cheap = paired.corner_robustness([(cell(0, 100), cell(0, 40 + i)) for i in range(6)])
    assert cheap['robust'] == 'saves' and len(cheap['corners']) == 12 and all(c['n'] == 6 for c in cheap['corners'])
    # less output but no cache reads: which is dearer depends on what a read and an output token are priced at
    mixed = paired.corner_robustness([(cell(900, 100), cell(0, i)) for i in range(6)])
    assert mixed['robust'] != 'saves'
    assert paired.priced(cell(None, 1), paired.CORNERS[0]) is None
