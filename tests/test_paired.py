import math
import random

import pytest

from tokenscope import paired

# scipy.stats.t.ppf reference values
T975 = {1: 12.706204736174698, 2: 4.302652729749464, 3: 3.182446305284263, 5: 2.570581835636314,
        10: 2.2281388519649385, 29: 2.045229642132703, 100: 1.983971518523552}


@pytest.mark.parametrize('df,q', sorted(T975.items()))
def test_t_quantile_matches_reference(df, q):
    assert paired.t_quantile(0.975, df) == pytest.approx(q, abs=1e-7)
    assert paired.t_quantile(0.025, df) == pytest.approx(-q, abs=1e-7)
    assert paired.t_cdf(q, df) == pytest.approx(0.975, abs=1e-9)


def test_t_quantile_rejects_bad_p():
    for p in (0, 1, -1, 2):
        with pytest.raises(ValueError):
            paired.t_quantile(p, 3)


def test_log_ratios_skip_unusable_pairs():
    assert paired.log_ratios([(10, 5), (0, 5), (5, None), (float('inf'), 1), (-1, 2), (4, 4)]) == [math.log(0.5), 0.0]


def test_ratio_interval_known_values():
    d = [math.log(0.8), math.log(0.7), math.log(0.9), math.log(0.75)]
    iv = paired.ratio_interval(d)
    m = sum(d) / 4
    s = math.sqrt(sum((x - m) ** 2 for x in d) / 3)
    h = T975[3] * s / 2
    assert iv['n'] == 4 and iv['ratio'] == pytest.approx(math.exp(m))
    assert iv['interval'] == pytest.approx([math.exp(m - h), math.exp(m + h)])
    assert paired.verdict(iv) == 'saves' and paired.verdict(iv, threshold=0.25) == 'no detectable difference'
    assert paired.ratio_interval([0.1]) is None and paired.verdict(None) == 'too little data'
    assert paired.verdict(paired.ratio_interval([0.3, 0.4, 0.35])) == 'costs more'


def test_signflip_exact_and_monte_carlo():
    assert paired.signflip_p([1, 1, 1, 1]) == pytest.approx(2 / 16)  # all same sign: only the two extreme flips tie
    assert paired.signflip_p([1, -1]) == 1.0 and paired.signflip_p([]) is None
    d = [0.2 + 0.01 * i for i in range(20)]
    assert paired.signflip_p(d, reps=2000, seed=1) == paired.signflip_p(d, reps=2000, seed=1) < 0.001


def test_pairs_needed_and_detectable_saving_are_inverse():
    n = paired.pairs_needed(0.32, 0.2)
    assert 15 <= n <= 22  # normal approx: (1.96 + 0.84)^2 * 0.32^2 / ln(0.8)^2 = 16.1, t adds a little
    assert paired.detectable_saving(0.32, n) <= 0.2 < paired.detectable_saving(0.32, n - 1)
    assert paired.pairs_needed(0.32, 0.1) > 3 * n
    assert paired.pairs_needed(5, 0.001, cap=50) is None and paired.detectable_saving(0.3, 1) is None
    with pytest.raises(ValueError):
        paired.pairs_needed(0, 0.2)


def test_t_interval_covers_under_null_at_small_n():
    """The claim the module docstring makes, checked at a cheap scale: nominal 95% coverage at n=4 under normal noise."""
    rng = random.Random(7)
    hits = 0
    for _ in range(1500):
        lo, hi = paired.ratio_interval([rng.gauss(0, 0.32) for _ in range(4)])['interval']
        hits += lo <= 1 <= hi
    assert 0.935 <= hits / 1500 <= 0.965


def test_priced_and_corner_robustness():
    c = dict(input_tokens=1000, cache_read_tokens=800, cache_write_tokens=100, output_tokens=50)
    w = dict(uncached=1.0, cache_read=0.1, cache_write=1.25, output=5.0)
    assert paired.priced(c, w) == pytest.approx(100 + 80 + 125 + 250)
    assert paired.priced({**c, 'output_tokens': None}, w) is None
    half = {k: v // 2 for k, v in c.items()}
    r = paired.corner_robustness([(c, half)] * 3 + [(c, {k: v * 0.45 for k, v in c.items()})])
    assert len(r['corners']) == len(paired.CORNERS) == 12 and r['robust'] == 'saves'
    # arm writes 5k more cache to save 2k output: cheaper when output is dear and writes cheap, dearer the other way
    base = dict(input_tokens=0, cache_read_tokens=0, cache_write_tokens=0, output_tokens=10_000)
    rows = [(base, dict(input_tokens=5000, cache_read_tokens=0, cache_write_tokens=5000, output_tokens=8000 + 20 * i))
            for i in range(6)]
    r = paired.corner_robustness(rows)
    assert r['robust'] == 'depends on price' and {x['verdict'] for x in r['corners']} == {'saves', 'costs more'}


def test_pairs_needed_fast_and_minimal():
    import time
    t = time.time()
    assert paired.pairs_needed(5, 0.01) is None
    assert time.time() - t < 0.5
    for s in (0.1, 0.32, 0.6):
        for sv in (0.05, 0.1, 0.2, 0.4):
            n = paired.pairs_needed(s, sv)
            if n and n > 2:
                assert paired.detectable_saving(s, n) <= sv < paired.detectable_saving(s, n - 1) + 1e-12


def test_identical_ratios_are_no_variation_not_saves():
    iv = paired.ratio_interval([math.log(0.5)] * 6)
    assert iv['degenerate'] and paired.verdict(iv) == 'no variation'
    assert not paired.ratio_interval([math.log(0.5), math.log(0.51), math.log(0.49)])['degenerate']


def test_a_pair_that_cannot_be_priced_leaves_no_direction():
    """Five pairs that halve in cost and one whose arm did not report its output: that one could have cost anything."""
    c = dict(input_tokens=1000, cache_read_tokens=800, cache_write_tokens=100, output_tokens=50)
    half = [(c, {k: v * (.5 + i / 100) for k, v in c.items()}) for i in range(5)]
    assert paired.corner_robustness(half)['robust'] == 'saves'
    r = paired.corner_robustness([*half, (c, dict(c, output_tokens=None))])
    assert r['robust'] == 'inconclusive' and {x['n'] for x in r['corners']} == {5}
    nothing = dict.fromkeys(c, 0)
    assert paired.corner_robustness([*half, (nothing, nothing)])['robust'] == 'saves'  # no calls on either side: no ratio, nothing hidden
