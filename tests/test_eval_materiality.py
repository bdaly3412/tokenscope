"""`eval compare`: a change of exactly the size that counts is one, although 0.9 - 1.0 is a little under 0.1 in floating point."""
import pytest

from tokenscope import evalharness as ev


def run(passed, n=100):
    cost = dict(status='known', weighted=1, weighted_bounds=[1, 1], ttfc_s=[])
    return dict(run_id='r', label='x', suite_sha256='h' * 64,
                attempts=[dict(task='t', attempt=i, passed=i < passed, started_at=0.0, ended_at=1.0, cost=cost) for i in range(n)])


@pytest.mark.parametrize('base,head,verdict,code', [(100, 90, 'regression', 1), (90, 100, 'improvement', 0),
                                                    (100, 91, 'no detectable change', 0)])
def test_ten_points_of_pass_rate_count(base, head, verdict, code):
    r, got = ev.compare_runs(run(base), run(head))
    assert (r['metrics']['pass_rate']['verdict'], got) == (verdict, code)
