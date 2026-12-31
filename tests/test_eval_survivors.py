"""`eval`: verdicts, exit codes and bounds at their edges. Each test failed against a planted fault that the other tests let through."""
import json
import os
import sys

import pytest

from tokenscope import evalharness as ev
from tokenscope import outcomes
from tokenscope.cli import main
from tokenscope.diagnose import DEFAULT_WEIGHTS
from tokenscope.measure import UNBOUNDED

PY = sys.executable


def attempt(cost, i, task='t', passed=True, wall=10.0, **more):
    c = dict(status='unknown' if cost is None else 'known', weighted=cost, ttfc_s=[], calls=1, failed_calls=0,
             weighted_bounds=[0, None] if cost is None else [cost, cost], **more)
    return dict(task=task, attempt=i, passed=passed, started_at=100.0 * i, ended_at=100.0 * i + wall, cost=c)


def run(costs, **kw):
    return dict(run_id='r', label='x', suite_sha256='h' * 64, pricing=ev.pricing.record({}, ['default']),
                attempts=[attempt(c, i, **kw) for i, c in enumerate(costs)])


def compare(base, head):
    return ev.compare_runs(base, head)


@pytest.mark.parametrize('head,verdict', [(1100, 'regression'), (1095, 'no detectable change'), (1060, 'no detectable change'),
                                          (900, 'improvement'), (905, 'no detectable change')])
def test_ten_percent_either_way_is_the_smallest_change_that_counts(head, verdict):
    r, code = compare(run([1000] * 10), run([head] * 10))
    assert r['metrics']['cost_per_attempt']['verdict'] == verdict
    assert code == (1 if verdict == 'regression' else 0) and (r['overall'] == 'regression') == (verdict == 'regression')


@pytest.mark.parametrize('nb,nh,judged', [(10, 10, True), (9, 20, False), (20, 9, False)])
def test_no_verdict_below_ten_attempts_on_either_side(nb, nh, judged):
    m = compare(run([1000] * nb), run([500] * nh))[0]['metrics']
    for key in ('cost_per_attempt', 'cost_per_accepted', 'pass_rate', 'wall_time_s'):
        assert (m[key]['verdict'] != 'inconclusive') == judged, key
    assert (m['cost_per_accepted']['relative_change'] is not None) == judged


@pytest.mark.parametrize('head,verdict', [([0] * 10, 'no detectable change'), ([5] + [0] * 9, 'inconclusive'), ([5] * 10, 'regression')])
def test_against_a_base_that_used_nothing_only_a_clear_rise_gives_a_direction(head, verdict):
    m = compare(run([0] * 10), run(head))[0]['metrics']['cost_per_attempt']
    assert m['verdict'] == verdict and m.get('reason') == ('the base used nothing' if verdict == 'inconclusive' else None)


def test_a_large_difference_that_may_be_noise_says_so():
    m = compare(run([100] * 9 + [2000]), run([400] * 10))[0]['metrics']['cost_per_attempt']
    assert (m['verdict'], m['reason']) == ('inconclusive', 'the difference is large but its interval includes 0')


def test_nothing_accepted_leaves_the_cost_per_accepted_attempt_open():
    m = compare(run([1000] * 10, passed=False), run([1000] * 10, passed=False))[0]['metrics']['cost_per_accepted']
    assert m['verdict'] == 'inconclusive' and 'no accepted attempt' in m['reason']
    assert (m['base'], m['head'], m['base_bounds'], m['change_pct_bounds']) == (None, None, None, None)


@pytest.mark.parametrize('gaps,said', [(2, 'use that their source counted and stored no call for'), (1, 'calls whose usage is not known')])
def test_why_a_comparison_with_missing_numbers_is_inconclusive(gaps, said):
    head = run([1000] * 8 + [None] * 2)
    for a in head['attempts'][-gaps:]:
        a['cost']['capture_gap'] = None
    m = compare(run([1000] * 10), head)[0]['metrics']['cost_per_attempt']
    assert m['verdict'] == 'inconclusive' and m['reason'] == f'2 attempts include {said}' and m['unknown_attempts'] == [0, 2]


def test_failed_calls_count_when_runs_were_recorded_differently():
    """A transcript never shows a failed call: the base's failed calls are what make its share of transcript calls low."""
    base, head = run([1000] * 10, transcript_calls=1), run([500] * 10, transcript_calls=1)
    for a in base['attempts']:
        a['cost'].update(failed_calls=1)
    m = compare(base, head)[0]['metrics']['cost_per_attempt']
    assert m['verdict'] == 'inconclusive' and 'transcripts' in m['reason']


def test_a_run_from_before_transcripts_were_counted_is_still_compared():
    base = run([1000] * 10, transcript_calls=0)
    del base['attempts'][0]['cost']['transcript_calls']
    assert compare(base, run([500] * 10, transcript_calls=1))[0]['metrics']['cost_per_attempt']['verdict'] == 'improvement'


@pytest.mark.parametrize('cost,most', [(dict(status='unknown'), (0.0, UNBOUNDED)),
                                       (dict(status='known', weighted=7, failed_calls=1), (7, UNBOUNDED)),
                                       (dict(status='known', weighted=7, failed_calls=0), (7, 7))])
def test_an_old_manifest_without_bounds_is_open_where_something_is_unknown(cost, most):
    assert ev.cost_bounds(cost) == most


def test_a_task_that_regressed_is_named_alone():
    def two(passing):
        return dict(run_id='r', label='x', suite_sha256='h' * 64,
                    attempts=[attempt(1000, i, 'good') for i in range(10)] + [attempt(1000, 10 + i, 'bad', passed=passing) for i in range(10)])
    r, code = compare(two(True), two(False))
    assert r['regressed_tasks'] == ['bad'] and r['tasks']['good']['base_n'] == 10 and code == 1 and r['overall'] == 'regression'


def test_time_that_was_nothing_before_gives_no_percentage():
    walls = lambda base, head: compare(run([1] * 10, wall=base), run([1] * 10, wall=head))[0]['metrics']['wall_time_s']
    assert walls(0, 0)['verdict'] == 'no detectable change' and walls(0, 3)['verdict'] == 'inconclusive'
    assert walls(10, 20)['verdict'] == 'regression' and walls(20, 10)['verdict'] == 'improvement'


def test_first_chunk_time_measured_on_one_side_only_is_inconclusive():
    head = run([1] * 10)
    for a in head['attempts']:
        a['cost']['ttfc_s'] = [1.0]
    assert compare(run([1] * 10), head)[0]['metrics']['ttfc_s']['verdict'] == 'inconclusive'


def cli(capsys, *args):
    code = main(['eval', *map(str, args)])
    out = capsys.readouterr()
    return code, out.out, out.err


def manifest(tmp_path, name, sha='h', **cost):
    a = dict(task='t', passed=True, started_at=1.0, ended_at=2.0, cost=dict(status='known', weighted=5, ttfc_s=[], **cost))
    path = tmp_path / f'{name}.json'
    path.write_text(json.dumps(dict(version=1, run_id=name, label=name, suite='s', suite_sha256=sha, started='x', started_at=1,
                                    attempts=[dict(a, attempt=i) for i in range(10)])), encoding='utf-8')
    return path


def test_a_manifest_whose_bounds_cross_is_refused(tmp_path, capsys):
    good = manifest(tmp_path, 'good', weighted_bounds=[5, 5])
    code, _, err = cli(capsys, 'compare', good, manifest(tmp_path, 'bad', weighted_bounds=[5, 3]))
    assert code == 3 and 'not a readable eval manifest' in err
    assert cli(capsys, 'compare', good, manifest(tmp_path, 'open', weighted_bounds=[5, None]))[0] == 0


def test_another_suite_needs_the_flag_and_is_then_reported(tmp_path, capsys):
    a, b = manifest(tmp_path, 'a', 'h1'), manifest(tmp_path, 'b', 'h2')
    assert cli(capsys, 'compare', a, b)[0] == 3
    code, out, _ = cli(capsys, 'compare', a, b, '--allow-suite-change', '--json')
    assert code == 0 and json.loads(out)['suite_changed'] is True
    code, out, _ = cli(capsys, 'compare', a, a, '--json')
    assert json.loads(out)['suite_changed'] is False


def suite(tmp_path, tasks, name='s.json', **config):
    path = tmp_path / name
    path.write_text(json.dumps(dict(suite='s1', config=dict(label='base', **config), tasks=tasks)), encoding='utf-8')
    return path


TASK = dict(id='t', cmd=[PY, '-c', 'pass'], llm=False)


@pytest.mark.parametrize('change', [dict(cmd=[PY, '']), dict(cmd=[PY, 3]), dict(cmd=[PY, 'a\0b']), dict(cmd='python'),
                                    dict(cwd=''), dict(cwd=3), dict(check=[''])])
def test_a_command_that_cannot_be_run_as_written_is_refused(change):
    with pytest.raises(ev.SuiteError):
        ev.validate(dict(suite='s1', config=dict(label='b'), tasks=[dict(TASK, **change)]))


@pytest.mark.parametrize('top,config', [(dict(suite='has space'), {}), ({}, dict(profiles=['ok', 'has space'])), ({}, dict(profiles=[]))])
def test_a_suite_or_profile_name_that_is_not_an_identifier_is_refused(top, config):
    with pytest.raises(ev.SuiteError):
        ev.validate(dict(dict(suite='s1', config=dict(label='b', **config), tasks=[TASK]), **top))


def test_the_order_of_keys_does_not_change_a_hash():
    a, b = dict(suite='s', tasks=[dict(id='t', cmd=['x'])]), dict(tasks=[dict(cmd=['x'], id='t')], suite='s')
    assert ev.suite_hash(a) == ev.suite_hash(b)
    assert ev.exposure_hash(dict(expect='present', tools=['x'])) == ev.exposure_hash(dict(tools=['x'], expect='present'))


def test_a_task_declares_no_llm_and_costs_nothing(tmp_path, capsys):
    home = tmp_path / 'h'
    code, out, _ = cli(capsys, 'run', suite(tmp_path, [TASK]), '--home', home, '--run-id', 'r1', '--json')
    assert code == 0 and json.loads(out)['passed'] == 1
    m = json.loads((ev.eval_dir(home) / 'r1.json').read_text(encoding='utf-8'))
    c = m['attempts'][0]['cost']
    assert (c['status'], c['weighted'], c['weighted_bounds'], c['unknown_calls']) == ('known', 0, [0, 0], 0)
    assert [c[k] for k in ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens')] == [0, 0, 0, 0]
    if os.name == 'posix':  # a manifest names what was run: the folder is the user's own
        assert ev.eval_dir(home).stat().st_mode & 0o077 == 0
    code, out, _ = cli(capsys, 'run', suite(tmp_path, [TASK]), '--home', home, '--run-id', 'r2')
    assert code == 0 and out.startswith('r2: 1/1 attempts passed')


def test_a_run_id_with_a_manifest_is_never_written_over(tmp_path, capsys):
    home = tmp_path / 'h'
    path = suite(tmp_path, [TASK])
    assert cli(capsys, 'run', path, '--home', home, '--run-id', 'r1')[0] == 0
    before = (ev.eval_dir(home) / 'r1.json').read_bytes()
    outcomes.store_path(home).unlink()  # the manifest alone still holds the id
    code, _, err = cli(capsys, 'run', path, '--home', home, '--run-id', 'r1')
    assert code == 3 and 'already exists' in err and (ev.eval_dir(home) / 'r1.json').read_bytes() == before
    code, _, err = cli(capsys, 'run', path, '--home', home, '--run-id', 'r2', '--label', 'has space')
    assert code == 3 and 'label' in err and not (ev.eval_dir(home) / 'r2.json').exists()


def call(sid='s', t=10.0, profile='p', **more):
    return dict(dict(profile=profile, session_id=sid, started_at=t, ended_at=t + 1, provider='pr', model='m', kind='main',
                     input_tokens=10, cached_input_tokens=0, cache_write_tokens=0, output_tokens=0), **more)


def window(rows=(), failed=(), meta=None, **kw):
    return ev.window_cost(dict(started_at=10.0, ended_at=20.0), list(rows), list(failed), meta or {}, {}, **kw)


def test_the_attempt_window_includes_both_of_its_ends():
    c = window([call(t=10.0), call(t=20.0), call(t=20.5), call(t=9.5)])
    assert c['calls'] == 2 and c['weighted'] == 20 * DEFAULT_WEIGHTS['uncached']
    assert window([call()], meta={'s': dict(started=10.0)})['calls'] == 1  # a session that began with the attempt is its own
    old = window([call()], meta={'s': dict(started=9.0)})
    assert old['status'] == 'unknown' and old['weighted'] is None and old['weighted_bounds'] == [0.0, None] and old['excluded_calls'] == 1


@pytest.mark.parametrize('gaps,extra', [
    ({('p', 's'): (5, 0.0, 0)}, 5),                 # a session of the attempt's calls, whenever its own record began
    ({('p', 'other'): (5, 10.0, 0)}, 5),            # no call anywhere, began as the attempt did
    ({('p', 'other'): (5, 20.0, 0)}, 5),            # ... or as it ended
    ({('p', 'other'): (5, 20.5, 0)}, 0),            # ... but not after
    ({('p', 'old'): (5, 15.0, 0)}, 0),              # a session that began before the attempt belongs to another agent
])
def test_use_that_was_counted_and_not_stored_widens_only_the_most(gaps, extra):
    c = window([call(), call('old', 12.0)], meta={'old': dict(started=1.0)}, gaps=gaps)
    assert c['weighted'] == 10 and c['weighted_bounds'] == [10, 10 + extra] and c.get('capture_gap') == (extra or None)


def test_a_gap_of_unknown_size_leaves_no_upper_end():
    c = window([call()], gaps={('p', 's'): (UNBOUNDED, 0.0, 0)})
    assert c['weighted_bounds'] == [10, None] and 'capture_gap' in c and c['capture_gap'] is None


def test_failed_calls_are_paid_for_or_counted_as_unknown():
    blind = call(input_tokens=None, output_tokens=None, outcome='failed')
    c = window([call()], [call(t=11.0, outcome='failed'), blind])
    assert (c['weighted'], c['failed_calls'], c['failed_unknown_calls'], c['input_tokens']) == (20, 2, 1, 20)
    only = window(failed=[blind])
    assert only['status'] == 'unknown' and only['reason'] == 'only failed calls, which reported no usage'
    half = window([call(), call(t=11.0, output_tokens=None)])
    assert half['status'] == 'unknown' and half['unknown_calls'] == 1 and half['output_tokens'] is None


def test_only_answered_streamed_calls_give_a_first_chunk_time():
    row = lambda **m: dict(call(), timed=True, first_chunk_at=10.5, ended_at=12.0, **m)
    rows = [row(), row(outcome='failed'), dict(row(), first_chunk_at=None),  # measured, not an answer, not streamed
            dict(row(), timed=False), dict(row(), first_chunk_at=99.0)]      # not recorded, invalid
    assert ev._first_chunks(rows, 10.0, 20.0) == ([0.5], 2)


def test_what_the_calls_of_an_attempt_show():
    rows = [call(t=11.0, input_tokens=30), call(t=10.0, input_tokens=20), call(t=12.0, kind='auxiliary', input_tokens=90),
            call(t=13.0, outcome='failed', input_tokens=80)]
    seen = ev._evidence(rows, {})
    assert (seen['first_prompt_tokens'], seen['peak_prompt_tokens'], seen['compressions']) == (20, 30, 0)
    # one agent whose compressions are not recorded makes the count unknown
    assert ev._evidence(rows + [call(profile='agent:codex')], {})['compressions'] is None
