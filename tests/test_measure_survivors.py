"""measure.py: the bounds that claims stand on. Each test failed against a planted fault that the other tests let through."""
from tokenscope import measure as m
from tokenscope.diagnose import DEFAULT_WEIGHTS as W


def row(i=100, o=10, r=0, w=0, **more):
    return dict(input_tokens=i, output_tokens=o, cached_input_tokens=r, cache_write_tokens=w, **more)


def test_counters_that_contradict_each_other_support_no_total():
    for r, w in ((80, 30), (101, 0), (0, 101)):
        assert m.bounds(row(r=r, w=w), W) == (0.0, m.UNBOUNDED), (r, w)
    lo, hi = m.bounds(row(r=70, w=30), W)  # all of the prompt accounted for: one number
    assert lo == hi == 70 * W['cache_read'] + 30 * W['cache_write'] + 10 * W['output']


def test_a_failed_call_of_unknown_size_is_assumed_to_be_a_full_context_and_a_full_answer():
    """docs/measurement.md: 1,000,000 prompt tokens, all written to cache, and 64,000 of output."""
    full = 1_000_000 * max(W['uncached'], W['cache_read'], W['cache_write']) + 64_000 * W['output']
    assert m.failed_ceiling(W) == full
    assert m.claim_bounds(row(None, None, None, None, outcome='failed'), W) == (0.0, full)
    assert m.claim_bounds(row(None, None, None, None), W) == (0.0, m.UNBOUNDED)  # an answer without usage has no limit


def test_a_session_that_only_results_say_two_profiles_used_is_kept_apart():
    rows = [dict(session_id='s', profile='a')]
    out, results = m.separate_sessions(rows, [dict(session='s', profile='b'), dict(session='s', profile='a')])
    assert out[0]['session_id'] == 's@a' and [r['session'] for r in results] == ['s@b', 's@a']
