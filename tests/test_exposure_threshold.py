"""`compress-experiment`: the share of attempts an exposure check asks for is met when it is reached exactly."""
from tokenscope import compressexp as cx


def test_a_control_with_the_marker_in_exactly_one_attempt_in_five_passes():
    """docs/compress-experiment.md: `absent` needs at least 80% covered and at most 20% with the marker."""
    for n in (5, 10, 15):
        seen = [dict(with_marker=i < n // 5, covered=True) for i in range(n)]
        assert cx._exposure_summary('absent', seen)['ok'] is True, n
        seen[n // 5]['with_marker'] = True  # one more
        assert cx._exposure_summary('absent', seen)['ok'] is False, n
