"""Quality guard on `experiment report`: outcomes joined over the same before/after windows gate the verdict."""

import json

import pytest

from tokenscope import experiment as ex, findings, outcomes
from test_experiment import EXP, T, DAY, build, in_projects, on_models, row, sessions


def rows_with_ids(rows):
    for i, r in enumerate(rows):
        r['event_id'] = f'e{i}'
    return rows


def tasks(prefix, n, passed):
    """One outcome per session prefix0..prefix{n-1}; the first `passed` pass."""
    return [outcomes._task(f'{prefix}-t{i}', i < passed, sid=f'{prefix}{i}') for i in range(n)]


def rep(rows, ts, meta=None, **kw):
    return ex.report(EXP, rows, {**in_projects(rows), **(meta or {})}, {}, '.', now=T + 12 * DAY, tasks=ts, **kw)


S = T + 10 * DAY  # EXP['started_at']
CHEAPER = ((1000, 0, 1000), (1000, 800, 0))


def test_held_keeps_improved_and_reports_cost_per_success():
    r = rep(rows_with_ids(build(*CHEAPER)), tasks('b', 30, 27) + tasks('a', 30, 30))
    q = r['quality']
    assert q['status'] == 'held' and r['verdict'] == 'improved' and r['vs_same_length']['verdict'] == 'improved'
    assert (q['before']['outcomes'], q['before']['passed'], q['after']['passed']) == (30, 27, 30)
    # before: 2 calls x 1250 wu per session-task, 27 successes; after: 2 x 280, 30 successes
    assert q['before']['weighted_per_success'] == round(30 * 2500 / 27, 2) and q['after']['weighted_per_success'] == 560
    assert q['diff'] == 0.1 and q['interval'][0] >= -ex.QUALITY_MARGIN
    assert any(s.startswith('keep the change') for s in r['next'])


def test_regression_rejects_a_cost_improvement():
    r = rep(rows_with_ids(build(*CHEAPER)), tasks('b', 30, 30) + tasks('a', 30, 15))
    assert r['quality']['status'] == 'regressed' and r['quality']['interval'][1] < 0
    assert r['verdict'] == 'rejected (quality regressed)' and any(s.startswith('revert the change') for s in r['next'])


def test_regression_is_surfaced_without_a_cost_change():
    same = ((1000, 0, 1000), (1000, 0, 1000))
    r = rep(rows_with_ids(build(*same)), tasks('b', 30, 30) + tasks('a', 30, 15))
    assert r['verdict'] == 'no detectable change (quality regressed)'


def test_small_samples_are_unclear_not_held():
    r = rep(rows_with_ids(build(*CHEAPER)), tasks('b', 10, 10) + tasks('a', 10, 9))
    assert r['quality']['status'] == 'unclear' and r['verdict'] == 'improved per recorded call (quality unclear)'
    assert any(s.startswith('record more outcomes') for s in r['next'])


def test_too_few_outcomes_not_checked_with_counts():
    r = rep(rows_with_ids(build(*CHEAPER)), tasks('b', 5, 5) + tasks('a', 30, 30))
    q = r['quality']
    assert q['status'] == 'not checked' and '5 before / 30 after' in q['reason'] and q['diff'] is None
    assert r['verdict'] == 'improved per recorded call (quality not checked)'
    assert any('tokenscope outcome run' in s for s in r['next'])


def test_no_outcomes_and_unreadable_reason():
    rows = rows_with_ids(build(*CHEAPER))
    assert rep(rows, None)['quality']['reason'] == 'no outcomes recorded'
    assert rep(rows, None, outcomes_reason='outcomes unreadable: x')['quality']['reason'] == 'outcomes unreadable: x'


def test_tasks_outside_the_profile_or_unjoined_are_skipped_and_counted():
    extra = [outcomes._task('ctl', True, sid='cb0'), outcomes._task('ghost', True, sid='nope'),
             outcomes._task('old', True, start=S - 5 * DAY, end=S - 5 * DAY + 10)]
    rows = rows_with_ids(build(*CHEAPER))
    rows += rows_with_ids(sessions('p', 1, S - 5 * DAY, (1000, 0, 0), 'old'))  # before the before window
    for i, r in enumerate(rows):
        r['event_id'] = f'x{i}'
    q = rep(rows, tasks('b', 30, 30) + tasks('a', 30, 30) + extra)['quality']
    assert q['skipped'] == {'other profiles only': 1, 'not joined to the ledger': 1, 'outside both windows': 1}
    assert q['before']['outcomes'] == q['after']['outcomes'] == 30


def test_newcombe_matches_published_example(monkeypatch):
    # Newcombe (1998) method 10, 56/70 vs 48/80 at 95%: 0.0524 .. 0.3339
    monkeypatch.setattr(ex, 'Z90', 1.959964)
    d, lo, hi = ex.pass_rate_diff(48, 80, 56, 70)
    assert round(d, 4) == 0.2 and round(lo, 4) == 0.0524 and round(hi, 4) == 0.3339


@pytest.mark.parametrize('verdict,status,want', [
    ('improved', 'held', 'improved per recorded call (cost per accepted task unclear)'),
    ('improved (control not checked)', 'unclear', 'improved per recorded call (control not checked; quality unclear)'),
    ('inconclusive (model mix shifted)', 'not checked', 'inconclusive (model mix shifted)'),
    ('worse', 'regressed', 'worse (quality regressed)'),
    ('improved (control not checked)', 'regressed', 'rejected (quality regressed)'),
])
def test_gated(verdict, status, want):
    assert ex.gated(verdict, dict(status=status)) == want


def test_load_outcomes(tmp_path):
    assert ex.load_outcomes(tmp_path) == (None, 'no outcomes recorded')
    good = tmp_path / 'r.jsonl'
    good.write_text(json.dumps(dict(id='t1', passed=True, session_id='s')) + '\n')
    ts, why = ex.load_outcomes(tmp_path, [good])
    assert why is None and [t['id'] for t in ts] == ['t1']
    bad = tmp_path / 'bad.jsonl'
    bad.write_text('{nope\n')
    ts, why = ex.load_outcomes(tmp_path, [bad])
    assert ts is None and why.startswith('outcomes unreadable')


def test_empty_before_window_says_restart_not_wait():
    r = rep(rows_with_ids(build(*CHEAPER, n_before=0)), None)
    assert r['vs_same_length']['sessions'][0] == 0 and any(s.startswith('no ledger data before the start') for s in r['next'])
    assert not any(s.startswith('keep it running') for s in r['next'])
    thin = rep(rows_with_ids(build(*CHEAPER, n_before=3)), None)
    assert any(s.startswith('too few sessions up to the decision date: 3 before') for s in thin['next'])
    running = dict(EXP, stopped_at=None, decision=dict(at=S + 14 * DAY, set_at=S, moved=[]))
    rows = rows_with_ids(build(*CHEAPER, n_before=3))
    thin = ex.report(running, rows, in_projects(rows), {}, '.', now=T + 12 * DAY)
    assert any(s.startswith('keep it running: 3 sessions before') for s in thin['next'])


def test_outcomes_sharing_calls_must_not_decide_the_guard():
    """An answer must hold with and without outcomes that share calls; with too few others there is none."""
    ts = tasks('b', 30, 30) + tasks('a', 30, 30)
    dup = lambda n: [outcomes._task(f'dup{i}', True, sid=f'a{i}') for i in range(n)]
    q = rep(rows_with_ids(build(*CHEAPER)), ts + dup(1))['quality']
    assert q['status'] == 'held' and q['shared_calls'] == 2
    q = rep(rows_with_ids(build(*CHEAPER)), ts + dup(25))['quality']
    assert q['status'] == 'not checked' and q['shared_calls'] == 50 and 'not independent' in q['reason']


def test_task_spanning_the_start_is_skipped_so_cost_never_crosses():
    rows = rows_with_ids(build(*CHEAPER))
    rows.append(dict(rows[0], session_id='b0', started_at=S + 100, ended_at=S + 101, event_id='late'))  # b0 runs past the start
    q = rep(rows, tasks('b', 30, 30) + tasks('a', 30, 30))['quality']
    assert q['skipped'] == {'spans a window edge': 1} and q['before']['outcomes'] == 29


def test_unknown_usage_affected_call_still_makes_the_task_eligible():
    rows = rows_with_ids(build(*CHEAPER))
    for r in rows:  # session b0 runs on the control profile (known usage) and delegates one call of unknown usage to p
        if r['session_id'] == 'b0':
            r['profile'] = 'c'
    meta = dict(meta={'b0-child': dict(model=None, cwd=None, root=None, parent='b0', started=None)})
    rows.append(dict(rows[0], profile='p', session_id='b0-child', input_tokens=None, output_tokens=None, event_id='unk',
                     started_at=rows[0]['started_at'] + 5))
    q = rep(rows, tasks('b', 30, 30) + tasks('a', 30, 30), **meta)['quality']
    assert 'other profiles only' not in q['skipped'] and q['before']['outcomes'] == 30 and q['before']['partially_unknown'] == 1
    assert 'unknown usage: a lower bound' in ex.render(rep(rows, tasks('b', 30, 30) + tasks('a', 30, 30), **meta))


def test_all_fail_is_not_held_and_never_says_keep():
    r = rep(rows_with_ids(build(*CHEAPER)), tasks('b', 30, 0) + tasks('a', 30, 0))
    assert r['quality']['status'] == 'not checked' and r['quality']['reason'] == 'no verified successes on either side'
    assert r['verdict'] == 'improved per recorded call (quality not checked)' and not any(s.startswith('keep the change') for s in r['next'])


@pytest.mark.parametrize('after', [(1000, 800, 0), (1000, 0, 1000)])
def test_a_lower_pass_rate_on_other_work_rejects_nothing(after):
    """#212: the pass rate fell, but in another project. It is said, and the change is not blamed for it."""
    rows, ts = rows_with_ids(build((1000, 0, 1000), after)), tasks('b', 30, 30) + tasks('a', 30, 10)
    assert findings._period_state(rep(rows, ts)['verdict']) == 'rejected'
    r = rep(rows, ts, in_projects(rows, lambda sid: f'/w/{sid[0]}'))
    assert r['quality']['status'] == 'regressed' and r['verdict'] == 'inconclusive (project mix shifted) (quality regressed on other work)'
    assert findings._period_state(r['verdict']) == 'inconclusive' and not any('revert' in x for x in r['next'])


@pytest.mark.parametrize('after', [(1000, 800, 0), (1000, 0, 1000), (2000, 0, 2000)])
def test_a_lower_pass_rate_on_other_models_rejects_only_a_change_of_model(after):
    """#220: a model that changed on its own says nothing about the lever. When the model is the lever, it is the answer."""
    rows, ts = on_models(rows_with_ids(build((1000, 0, 1000), after))), tasks('b', 30, 30) + tasks('a', 30, 10)
    r = rep(rows, ts)
    assert r['quality']['status'] == 'regressed' and r['verdict'] == 'inconclusive (model mix shifted) (quality regressed on other models)'
    assert findings._period_state(r['verdict']) == 'inconclusive' and not any('revert' in x for x in r['next'])
    own = ex.report(dict(EXP, lever='model-choice'), rows, in_projects(rows), {}, '.', now=T + 12 * DAY, tasks=ts)
    assert findings._period_state(own['verdict']) == 'rejected' and any(x.startswith('revert the change: the pass rate fell') for x in own['next'])


def test_unreadable_outcomes_reason_has_no_path_or_ids(tmp_path):
    bad = tmp_path / 'secret-dir' / 'r.jsonl'
    bad.parent.mkdir()
    bad.write_text(json.dumps(dict(id='secret-id', passed=True)) + '\n' + json.dumps(dict(id='secret-id', passed=False)) + '\n')
    ts, why = ex.load_outcomes(tmp_path, [bad])
    assert ts is None and 'secret' not in why and why.startswith('outcomes unreadable (InputError)')


def test_all_unknown_usage_task_counts_for_pass_rate_not_cost():
    rows = rows_with_ids(build(*CHEAPER))
    for r in rows:
        if r['session_id'] == 'a0':
            r['input_tokens'] = r['output_tokens'] = None
    r = rep(rows, tasks('b', 30, 30) + [outcomes._task('a-t0', False, sid='a0')] + tasks('a', 30, 30)[1:])
    a = r['quality']['after']
    assert (a['outcomes'], a['passed'], a['cost_unknown']) == (30, 29, 1) and 'not joined to the ledger' not in r['quality']['skipped']
    assert 'no usage reported count for pass rate only' in ex.render(r)


def test_time_window_tasks_join_by_affected_profile_window():
    rows = rows_with_ids(build(*CHEAPER))
    first = {}
    for r in rows:
        first.setdefault(r['session_id'], r['started_at'])
    ts = [outcomes._task(f'w{sid}', True, start=t0 - 1, end=t0 + 1) for sid, t0 in sorted(first.items()) if sid[0] in 'ab']
    q = rep(rows, ts)['quality']
    assert q['before']['outcomes'] == q['after']['outcomes'] == 30 and not q['skipped']


def test_margin_rows_do_not_change_cost_verdict():
    rows = rows_with_ids(build(*CHEAPER))
    early = rows_with_ids(sessions('p', 3, S - 15 * DAY, (1000, 0, 0), 'early'))  # before the 14d baseline, inside the 2-day margin
    for i, r in enumerate(early):
        r['event_id'] = f'm{i}'
    plain, extra = rep(rows, None), rep(rows + early, None)
    for k in ('vs_same_length', 'vs_14d_baseline', 'before', 'after', 'baseline_14d'):
        assert plain[k] == extra[k], k


def test_render_shows_verdict_quality_and_next():
    text = ex.render(rep(rows_with_ids(build(*CHEAPER)), tasks('b', 30, 27) + tasks('a', 30, 30)))
    lines = text.splitlines()
    assert lines[1] == 'VERDICT: improved' and lines[2].startswith('cost vs same-length before: improved')
    assert 'quality: held' in text and 'before: 27/30 passed (90.0%)' in text and 'NEXT: keep the change' in text


# ---- which difference and which reason cost per accepted task gives, and which tasks are in doubt ------------------------

WINDOWS = (S - DAY, S, S + DAY)
SAME_COST = ((1000, 0, 1000),) * 2
BOTH = tasks('b', 30, 30) + tasks('a', 30, 30)


def recorded(rows):
    """state.db with the start of every session: without it, the sessions at the start of the record may have begun before it."""
    meta = in_projects(rows)
    for r in rows:
        if m := meta.get(r['session_id']):
            m['started'] = min(r['started_at'], m['started'] or r['started_at'])
    return meta


def judged(shapes=CHEAPER, extra=(), more=(), change=None, meta=None, **kw):
    rows = rows_with_ids(build(*shapes)) + [dict(r, event_id=f'x{i}') for i, r in enumerate(extra)]
    if change:
        for r in rows:
            change(r)
    return ex.quality([*BOTH, *more], rows, (meta or recorded)(rows), {}, ['p'], WINDOWS, **kw)


def test_the_difference_in_cost_per_accepted_task_has_its_sign_and_an_ordered_interval():
    """after - before, whichever way it went."""
    def half(r):  # so that resamples differ
        if r['session_id'] in {f'a{i}' for i in range(15)}:
            r['input_tokens'] = r['cached_input_tokens'] = 2000
    fell = judged(change=half)['cost_per_accepted']
    rose = judged(CHEAPER[::-1])['cost_per_accepted']
    assert (rose['result'], rose['diff'], rose['interval']) == ('rose', 1940, (1940, 1940))
    lo, hi = fell['interval']
    assert fell['result'] == 'fell' and lo < fell['diff'] < hi < 0
    same = judged(SAME_COST)['cost_per_accepted']  # everything known and no claim: the difference is given all the same
    assert (same['result'], same['diff'], same['interval'], same['reason']) == ('unclear', 0, (0, 0), None)


def lost_task(passed, **kw):
    return outcomes._task('gone', passed, sid='gone', **kw)


@pytest.mark.parametrize('shapes, task, spare, says', [
    # 30 accepted before at 2500 units: 31 accepted may cost 77,500, of which 30 x 560 are known to be spent
    (CHEAPER, lost_task(True), 60700, 'to have used less than 60,700 units each'),
    (CHEAPER, lost_task(False, start=S + 100, end=S + 101), 58200, 'to have used less than 58,200 units each'),
    (CHEAPER[::-1], lost_task(True, start=S + 100, end=S + 101), 0, 'no cost of theirs would make it a fall'),
    (CHEAPER, lost_task(True, start=S - 100, end=S - 99), None, 'what they cost is unknown')])
def test_a_task_without_calls_says_how_little_it_would_have_to_have_used(shapes, task, spare, says):
    c = judged(shapes, more=[task])['cost_per_accepted']
    assert c['result'] == 'unclear' and c['diff'] is None and c['tasks_without_calls'] == 1
    assert c['break_even_per_unjoined_task'] == spare and c['reason'].startswith('1 tasks have no calls') and c['reason'].endswith(says)


def loose(at, **kw):
    return row('p', None, at, 1000, 0, 0, **kw)


@pytest.mark.parametrize('at, before, after', [
    (S + 200, 1, 0),    # inside the period after the change: one task before it may have made it
    (S, 1, 0),          # the change itself belongs to the period after it
    (S - 100, 0, 0),    # inside the period before: every start after the change is recorded
    (S - DAY - 5, 0, 0),
    (S + DAY, 1, 1)])   # after both periods: either side
def test_a_call_without_a_session_id_outside_a_period_may_be_one_of_its_tasks(at, before, after):
    q = judged(extra=[loose(at)])
    assert q['unplaced'] == dict(before=before, after=after)
    c = q['cost_per_accepted']
    if before + after:
        assert c['result'] == 'unclear' and c['reason'].startswith(f'{before + after} tasks may also have run outside')
    else:
        assert c['reason'] == 'calls without a session id may belong to these tasks'


def test_a_session_of_unknown_start_may_have_made_a_call_before_its_period():
    assert judged(extra=[loose(S - 100)], meta=in_projects)['unplaced'] == dict(before=0, after=1)


def test_an_auxiliary_call_without_a_session_id_puts_no_task_outside_its_period():
    q = judged(SAME_COST, extra=[loose(S + 200, kind='auxiliary')])
    assert q['unplaced'] == dict(before=0, after=0)
    assert q['cost_per_accepted']['reason'] == 'auxiliary calls without a session id may belong to these tasks'


def test_use_that_the_source_counted_and_stored_no_call_for_is_the_reason():
    c = judged(SAME_COST, gaps={('p', 'a0'): (50.0,)})['cost_per_accepted']
    assert c['reason'] == 'sessions of these tasks have use that their source counted and stored no call for'


def test_a_session_that_state_db_does_not_list_may_have_been_delegated_by_a_task():
    orphan = row('p', 'orph', S + 300, 100, 0, 0)
    hermes = lambda rows: {k: dict(v, profile='p') for k, v in recorded(rows).items()}
    q = judged(extra=[orphan], meta=lambda rows: {k: v for k, v in hermes(rows).items() if k != 'orph'})
    c = q['cost_per_accepted']
    assert c['result'] == 'unclear' and c['reason'].startswith('1 session may have been delegated by these tasks')
    assert judged(extra=[orphan], meta=hermes)['cost_per_accepted']['reason'] != c['reason']  # listed, without a parent: nobody's


def test_a_session_of_unknown_usage_is_the_reason():
    def hole(r):
        if r['session_id'] == 'a0':
            r['input_tokens'] = None
    assert judged(change=hole)['cost_per_accepted']['reason'] == 'some calls of these tasks reported no usage'


@pytest.mark.parametrize('start', [S - DAY + 30, None])  # before the first row of the record (S - DAY + 60), or not recorded
def test_a_task_that_may_have_begun_before_the_record_is_not_said_to_lack_usage(start):
    """Every call reported its usage. The cost has no upper end because the record may hold only part of the task."""
    def meta(rows):
        m = recorded(rows)
        for i in range(30):
            m[f'b{i}'] = dict(m[f'b{i}'], started=start)
        return m
    c = judged(SAME_COST, meta=meta)['cost_per_accepted']
    assert c['reason'] == 'these tasks may have run before the ledger\'s record of their profile began'


# ---- held and regressed with outcomes that are not independent, or in doubt -------------------------------------------

def graded(n_before, n_after, passed_after, extra=(), more=()):
    rows = rows_with_ids(build(*CHEAPER)) + [dict(r, event_id=f'x{i}') for i, r in enumerate(extra)]
    ts = [*tasks('b', n_before, n_before), *tasks('a', n_after, passed_after), *more]
    return ex.quality(ts, rows, recorded(rows), {}, ['p'], WINDOWS)


@pytest.mark.parametrize('dups, status', [(2, 'unclear'), (3, 'not checked')])
def test_ten_outcomes_that_share_no_calls_must_be_left(dups, status):
    q = graded(12, 12, 12, more=[outcomes._task(f'dup{i}', True, sid=f'a{i}') for i in range(dups)])
    assert (q['status'], q['shared_calls']) == (status, 2 * dups)


@pytest.mark.parametrize('n, status', [(10, 'unclear'), (11, 'regressed')])
def test_ten_outcomes_must_be_left_without_the_doubtful_ones(n, status):
    q = graded(n, n, 0, extra=[loose(S + DAY)])
    assert q['unplaced'] == dict(before=1, after=1) and q['status'] == status
    if status == 'unclear':
        assert q['reason'].endswith('because 2 may also have run outside their side of the change')


def test_an_unclear_status_names_what_stands_against_a_clear_one():
    """Without the lost tasks the fall would be clear, so they are the reason. With nothing to blame there is no 'because'."""
    assert graded(30, 30, 30)['status'] == 'held'
    lost = [outcomes._task(f'l{i}', False, sid=f'gone{i}', start=S + 100, end=S + 101) for i in range(15)]
    q = graded(30, 30, 30, more=lost)
    assert q['status'] == 'unclear' and q['reason'].endswith('because 15 tasks have no calls in the ledger')
    assert graded(12, 12, 11)['reason'] == 'cannot yet rule out a pass-rate drop over 10 points'


def test_outcomes_that_name_no_session_leave_no_cost_per_accepted_task():
    by_time = [outcomes._task(f'w{i}', True, start=S + i * 600 - 1, end=S + i * 600 + 100) for i in range(1, 31)]
    rows = rows_with_ids(build(*CHEAPER))
    q = ex.quality(tasks('b', 30, 30) + by_time, rows, recorded(rows), {}, ['p'], WINDOWS)
    c = q['cost_per_accepted']
    assert (c['result'], c['diff'], c['interval']) == ('unclear', None, None) and c['reason'].startswith('30 outcomes name no session')


def test_a_delegated_session_and_its_parent_are_not_two_outcomes():
    def meta(rows):
        m = recorded(rows)
        m['a1'] = dict(m['a1'], parent='a0')
        return m
    rows = rows_with_ids(build(*CHEAPER))
    assert ex.quality(BOTH, rows, meta(rows), {}, ['p'], WINDOWS)['shared_calls'] == 2
