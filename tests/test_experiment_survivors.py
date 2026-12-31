"""`experiment`: what turns into a verdict, what withholds one, and where each threshold lies. Each test failed against a
planted fault that the other tests let through."""
import pytest
from test_experiment import EXP, STEADY, T, DAY, build, in_projects, measured, row, sessions
from test_experiment_quality import rows_with_ids, tasks

from tokenscope import experiment as ex

S = EXP['started_at']
HALF = [(500.0, 1)] * 10
CHEAPER = ((1000, 0, 1000), (1000, 800, 0))
SAME = ((1000, 0, 1000), (1000, 0, 1000))


def rep(rows, exp=EXP, now=T + 12 * DAY, tmp='.', **kw):
    return ex.report(exp, rows, in_projects(rows), {}, tmp, now=now, **kw)


# ---- what a window counts --------------------------------------------------------------------------------------------

def window(rows, **kw):
    return ex.window_metrics(rows, {}, {}, T, T + DAY, **kw)


def test_the_limits_of_a_session_and_an_idle_rebuild():
    """Over the cap is more than 160,000 tokens; an idle rebuild follows more than an hour and writes 30,000 or more."""
    big = lambda size: window([row('p', 's', T, size, 0, 0)])['sessions_over_cap']
    assert (big(160_000), big(160_001)) == (0, 1)
    idle = lambda gap, wrote: window([row('p', 's', T, 50_000, 0, 0, end=T + 1), row('p', 's', T + 1 + gap, 50_000, 0, wrote)])['idle_rebuilds']
    assert [idle(3600, 30_000), idle(3601, 30_000), idle(3601, 29_999)] == [0, 1, 0]


def test_auxiliary_and_failed_calls_are_not_sessions_or_answers():
    answer = row('p', 's', T, 1000, 0, 0)
    extra = [row('p', 'aux-only', T + 1, 9000, 0, 0, kind='auxiliary'), dict(row('p', 'failed-only', T + 2, 9000, 0, 0), outcome='failed')]
    alone, both = window([answer]), window([answer, *extra])
    assert both['sessions'] == 2 and both['_sessions'] == 1  # a session with no answer is not one that counts towards a verdict
    assert both['prompt_mean'] == alone['prompt_mean'] == 1000 and both['wu_per_call'] == alone['wu_per_call']


def test_a_session_with_unknown_usage_has_no_hourly_rate():
    calls = [row('p', 's', T, 1000, 0, 0), row('p', 's', T + 3600, 1000, 0, 0)]
    assert window(calls)['wu_per_session_hour'] is not None
    assert window([calls[0], dict(calls[1], output_tokens=None)])['wu_per_session_hour'] is None


@pytest.mark.parametrize('at,counted', [(T - 1, 0), (T, 1), (T + DAY, 0)])
def test_a_compression_belongs_to_the_window_it_began_in(at, counted):
    events = [dict(ts=at, before=2000, after=100, cw_after=100, rebuild=True, unreported=False, profile='p')]
    assert window([], events=events)['compression_events'] == counted


# ---- compare: when there is no direction -----------------------------------------------------------------------------

def test_too_few_sessions_stay_too_little_data_unless_calls_were_deleted():
    few = measured(STEADY[:9])
    assert ex.compare(few, measured(STEADY))['verdict'] == 'too little data'
    gone = measured(STEADY[:9], no_longer_stored_before=T)
    v = ex.compare(gone, measured(STEADY))
    assert v['verdict'] == ex.DELETED and 'too few are left' in v['note']


def test_deleted_calls_leave_no_verdict_even_with_plenty_left():
    v = ex.compare(measured(STEADY, no_longer_stored_before=T), measured(HALF))
    assert v['verdict'] == ex.DELETED and 'no change can be shown or ruled out' in v['note']


@pytest.mark.parametrize('side', ['before', 'after', 'both'])
def test_a_main_call_without_a_session_id_on_either_side_stops_every_claim(side):
    flaw = lambda hit: dict(calls_without_session=1) if hit else {}
    v = ex.compare(measured(STEADY, **flaw(side != 'after')), measured(HALF, **flaw(side != 'before')))
    assert v['verdict'] == ex.NO_IDS and ('2 main calls' if side == 'both' else '1 main call ') in v['note']


@pytest.mark.parametrize('side', ['before', 'after'])
def test_calls_counted_but_not_in_the_ledger_on_either_side_stop_a_saving(side):
    flaw = lambda hit: dict(calls_not_in_ledger=2) if hit else {}
    v = ex.compare(measured(STEADY, **flaw(side == 'before')), measured(HALF, **flaw(side == 'after')))
    assert v['verdict'] == 'inconclusive (total use disagrees)' and '2 calls that Hermes counted are not in the ledger' in v['note']


@pytest.mark.parametrize('side', ['before', 'after'])
def test_usage_unknown_on_one_side_is_said_to_be_unknown(side):
    """One session of unknown size on one side: the saving (or its absence) may be hidden by it."""
    hole = measured([(995.0, 1)] * 10, _units=[(995, 995, 995, 995, 1, 1)] * 9 + [(0, ex.UNBOUNDED, 0, ex.UNBOUNDED, 1, 1)])
    pair = (hole, measured(STEADY)) if side == 'before' else (measured(STEADY), hole)
    assert ex.compare(*pair)['verdict'] == 'inconclusive (some usage unknown)'


@pytest.mark.parametrize('per,verdict,note', [
    (1000, 'no detectable change', ''), (960, 'no detectable change', 'below the pre-declared 10% threshold'), (1500, 'worse', '')])
def test_what_a_change_below_the_threshold_says(per, verdict, note):
    v = ex.compare(measured(STEADY), measured([(float(per), 1)] * 10))
    assert (v['verdict'], v['note']) == (verdict, note)


@pytest.mark.parametrize('extra,verdict', [(15.0, 'improved'), (15.1, ex.OTHER_MODELS)])
def test_a_model_mix_may_move_fifteen_points(extra, verdict):
    after = measured(HALF, model_mix={'m': 100 - extra, 'n': extra})
    assert ex.compare(measured(STEADY), after)['verdict'] == verdict
    assert ex._swapped(measured(STEADY), after) is (verdict != 'improved')


def test_the_model_that_moved_most_is_the_shift():
    a, b = dict(model_mix={'x': 50, 'y': 30, 'z': 20}), dict(model_mix={'x': 70, 'y': 20, 'z': 10})
    assert ex.mix_shift(a, b) == ex.mix_shift(b, a) == 20


@pytest.mark.parametrize('before,after,note', [
    ((0, 10, 0, 10), (0, 0, 0, 0), ''), ((0, 9, 1, 10), (0, 0, 0, 0), 'unknown rebuild'),
    ((2, 8, 0, 10), (2, 8, 0, 10), ''), ((2, 8, 0, 10), (3, 7, 0, 10), 'share rose'),
    ((0, 8, 2, 10), (3, 7, 0, 10), 'unknown rebuild'), ((2, 8, 0, 10), (2, 0, 8, 10), 'unknown rebuild'),
    ((0, 0, 0, 0), (3, 7, 0, 10), 'no compression before'), ((0, 0, 0, 0), (0, 0, 0, 3), '3 compressions after the change')])
def test_when_compressions_hold_a_saving_back(before, after, note):
    v = ex.compare(measured(STEADY, before), measured(HALF, after))
    assert note in v['note'] and (v['verdict'] == 'improved') is (note == '')
    if not note:
        assert v['note'] == ''


@pytest.mark.parametrize('ctl_before,ctl_after,verdict', [
    (1000, 1000, 'improved'), (1000, 1050, 'improved'), (1000, 950, 'inconclusive (control moved similarly)'), (1000, 500, 'inconclusive (control moved similarly)'),
    (1000, 400, 'inconclusive (control moved similarly)')])
def test_a_control_that_fell_at_all_holds_a_saving_back(ctl_before, ctl_after, verdict):
    control = measured([(float(ctl_before), 1)] * 30), measured([(float(ctl_after), 1)] * 30)
    assert ex.compare(measured(STEADY), measured(HALF), control)['verdict'] == verdict


@pytest.mark.parametrize('side', [0, 1])
def test_a_control_with_calls_without_a_session_id_cannot_be_cleared(side):
    control = [measured(STEADY), measured(STEADY)]
    control[side] = measured(STEADY, calls_without_session=1)
    v = ex.compare(measured(STEADY), measured(HALF), tuple(control))
    assert v['verdict'] == 'inconclusive (control may have moved similarly)' and 'without a session id' in v['note']


def test_a_control_with_a_cost_of_unknown_size_before_may_have_moved():
    holed = measured(STEADY, _units=[(1000, 1000, 1000, 1000, 1, 1)] * 9 + [(0, ex.UNBOUNDED, 0, ex.UNBOUNDED, 1, 1)])
    v = ex.compare(measured(STEADY), measured(HALF), (holed, measured(STEADY)))
    assert v['verdict'].startswith('inconclusive (control') and 'moved similarly' in v['verdict']


@pytest.mark.parametrize('counts,why', [
    ((0, 100, 0, 100), False), ((100, 100, 100, 100), False), ((0, 100, 10, 100), True), ((100, 100, 90, 100), True),
    ((10, 100, 25, 100), False), ((10, 100, 26, 100), True)])
def test_when_two_periods_were_recorded_differently(counts, why):
    tb, nb, ta, na = counts
    assert (ex.recorded_differently((tb, nb), (ta, na)) is not None) is why


# ---- the guard of tasks ----------------------------------------------------------------------------------------------

def quality(n_before, n_after, passed=None):
    rows = rows_with_ids(build(*CHEAPER))
    ok = (lambda n: n) if passed is None else (lambda n: passed)
    return rep(rows, tasks=tasks('b', n_before, ok(n_before)) + tasks('a', n_after, ok(n_after)))['quality']


@pytest.mark.parametrize('nb,na,judged', [(10, 10, True), (9, 30, False), (30, 9, False)])
def test_ten_outcomes_on_each_side_are_enough_to_check(nb, na, judged):
    assert (quality(nb, na)['status'] != 'not checked') is judged


def test_without_a_passed_task_there_is_nothing_to_check():
    q = quality(12, 12, passed=0)
    assert q['status'] == 'not checked' and q['reason'] == 'no verified successes on either side'


def test_no_result_is_read_from_a_damaged_outcome_store():
    q = dict(status='held', reason=f'{ex.outcomes.DAMAGED}: unreadable', cost_per_accepted=dict(result='fell'))
    assert ex.gated('improved', q) == 'inconclusive (outcome store damaged)'
    assert ex.gated('worse', q) == 'worse'


@pytest.mark.parametrize('verdict,status,cost,other,want', [
    ('improved', 'held', 'fell', None, 'improved'), ('improved', 'held', 'rose', None, 'rejected (cost per accepted task rose)'),
    ('improved', 'held', 'unclear', None, 'improved per recorded call (cost per accepted task unclear)'),
    ('improved', 'unclear', 'fell', None, 'improved per recorded call (quality unclear)'),
    ('improved', 'regressed', 'fell', 'work', 'improved (quality regressed on other work)'),
    ('improved', 'held', 'fell', 'work', 'improved'), ('worse', 'held', 'rose', None, 'worse')])
def test_what_the_tasks_allow_a_cost_verdict_to_say(verdict, status, cost, other, want):
    assert ex.gated(verdict, dict(status=status, cost_per_accepted=dict(result=cost)), other) == want


def test_no_verdict_while_the_newest_usage_is_not_read():
    rows = build(*CHEAPER)
    assert rep(rows)['verdict'].startswith('improved')
    r = rep(rows, missing='the newest usage of Codex is missing')
    assert r['verdict'] == ex.NOT_READ and r['next'][0] == 'the newest usage of Codex is missing'
    assert not any(x.startswith(('keep the change', 'run longer')) for x in r['next'])
    assert rep([], missing='x')['verdict'] == 'too little data'


def test_a_stop_in_the_future_does_not_stretch_the_periods():
    exp = dict(EXP, stopped_at=S + 30 * DAY)
    assert rep(build(*CHEAPER), exp, now=S + DAY)['days_elapsed'] == 1
    assert rep(build(*CHEAPER), dict(EXP, started_at=S + 2 * DAY, stopped_at=None), now=S)['days_elapsed'] == 0


@pytest.mark.parametrize('verdict,says', [
    ('improved', 'keep the change'), ('rejected (quality regressed)', 'revert the change: the pass rate fell'),
    ('worse (quality regressed)', 'revert the change: the pass rate fell'),
    ('rejected (cost per accepted task rose)', 'revert the change: each call is cheaper'), ('worse', 'nothing saved so far'),
    ('no detectable change', 'nothing saved so far')])
def test_the_next_step_follows_the_verdict(verdict, says):
    r = dict(name='e', verdict=verdict, quality=dict(status='held'), config_warnings=[], running=True, lever='x', decision=dict(state='due'),
             vs_same_length=dict(verdict='no detectable change'))
    got = ex.next_steps(r)
    assert len(got) == 1 and got[0].startswith(says), got
    warned = ex.next_steps(dict(r, config_warnings=['w'], quality=dict(status='unclear')), missing='not read')
    assert warned[0] == 'not read' and warned[1].startswith('check the lever') and warned[2].startswith('record more outcomes')


# ---- the store -------------------------------------------------------------------------------------------------------

def test_the_first_result_of_an_experiment_is_the_one_that_is_kept(tmp_path):
    store = tmp_path / 'x.json'
    for name in ('a', 'b'):
        ex.start(store, name, 'target_ratio', 'now', None, None, tmp_path)
    result = dict.fromkeys(ex.RESULT, 1)
    ex.keep_result(store, 'b', tmp_path, result)
    ex.keep_result(store, 'b', tmp_path, dict(result, verdict=2))  # the ledger has lost rows since
    assert ex.find(store, 'b')['result']['verdict'] == 1 and 'result' not in ex.find(store, 'a')


def test_stopping_an_experiment_that_does_not_exist_says_so(tmp_path):
    with pytest.raises(ValueError, match='no experiment named'):
        ex.stop(tmp_path / 'x.json', 'nope')


@pytest.mark.parametrize('lever,then,says', [
    ('other_key', {}, ['lever \'other_key\' is not one of the snapshot keys; config not checked']),
    ('target_ratio', {'target_ratio': ex.UNREADABLE}, ['p: config.yaml was unreadable at start (lever state unknown)'])])
def test_a_lever_that_cannot_be_checked_is_said(tmp_path, lever, then, says):
    exp = dict(EXP, lever=lever, config_at_start={'p': then})
    assert ex.config_warnings(exp, tmp_path)[:1] == says
    if lever == 'other_key':
        assert len(ex.config_warnings(exp, tmp_path)) == 1


@pytest.mark.parametrize('limit,says', [(None, []), (S + 100, ['`tokenscope experiment stop e` keeps the verdict. Run it by ']), (T - 100, ['the period before the change is no longer'])])
def test_start_says_how_long_the_change_can_be_judged(monkeypatch, limit, says):
    monkeypatch.setattr(ex, 'comparable', lambda *a: limit and dict(until=limit, gone_at=limit + DAY, profile='p', kept_seconds=7 * DAY))
    lines = ex.start_lines(EXP, '.', now=T)
    assert lines[0].startswith('the verdict comes on ')
    assert [x[:len(s)] for x, s in zip(lines[1:], says)] == says and len(lines) == 1 + 2 * len(says)


# ---- does a verified improvement still hold? -------------------------------------------------------------------------

E = S + DAY  # stopped
LATER = E + 7 * DAY


def monitored(tmp_path, later, others=(), control=None, later_model='m', thin=False, extra=(), tweak=None, **kw):
    """An experiment that saved (CHEAPER), then `later` calls of the same sessions' shape after it was stopped."""
    measured_rows = build(*CHEAPER)
    r = ex.report(EXP, measured_rows, in_projects(measured_rows), {}, tmp_path, now=E, control='c')
    assert r['vs_same_length']['verdict'] == 'improved'
    kept = ex.kept(EXP, measured_rows, in_projects(measured_rows), {}, tmp_path, r)
    rows = measured_rows + sessions('p', 30, E + 100, later, 'l') + sessions('c', 2 if thin else 30, E + 100, control or SAME[0], 'cl')
    rows = rows_with_ids(rows + list(extra)) if 'tasks' in kw else rows + list(extra)
    kept = dict(kept, **(tweak or {}))
    for x in rows:
        if x['started_at'] >= E:
            x['model'] = later_model
    return ex.monitor(EXP, kept, rows, in_projects(rows), {}, tmp_path, now=LATER, others=others, **kw)


def test_calls_that_cost_as_much_as_before_the_change_no_longer_hold(tmp_path):
    m = monitored(tmp_path, SAME[0])
    assert m['result'] == 'no_longer_holds' and 'no longer 10% below' in m['reason']


def test_calls_that_stayed_cheap_without_outcomes_cannot_be_told(tmp_path):
    m = monitored(tmp_path, CHEAPER[1])
    assert m['result'] == 'cannot_tell' and m['cost'] == 'improved' and 'pass rate: not checked' in m['reason']


@pytest.mark.parametrize('kw,doubt', [
    (dict(others=('e2',)), 'another change was recorded on these profiles (e2)'), (dict(later_model='n'), 'the model mix shifted'),
    (dict(control=(1000, 0, 2000)), 'the control profile c may have risen too')])
def test_what_else_could_explain_a_rise_is_said_instead(tmp_path, kw, doubt):
    m = monitored(tmp_path, SAME[0], **kw)
    assert m['result'] == 'cannot_tell' and f'but {doubt}' in m['reason']


# ---- frozen windows --------------------------------------------------------------------------------------------------

def test_a_frozen_window_keeps_no_upper_end_and_refuses_a_broken_one():
    rows = build(*CHEAPER)
    rows[0] = dict(rows[0], output_tokens=None)
    m = ex.window_metrics(rows, {}, {}, S - DAY, S)
    back = ex.thaw(ex.freeze(m))
    assert back['_units'] == m['_units'] and back['_spent'] == m['_spent'] and ex.UNBOUNDED in [u[1] for u in back['_units']]
    whole = ex.freeze(m)
    for broken in (dict(_units=[[1, 2]]), dict(_per_session=[[1]]), dict(_rebuild=[1])):
        with pytest.raises(ValueError):
            ex.thaw(dict(whole, **broken))


def lost(n, passed, at):
    """Outcomes with their own session and times, and no call of it in the ledger."""
    return [ex.outcomes._task(f'lost-{at}-{passed}-{i}', passed, sid=f'gone{i}', start=at, end=at + 1) for i in range(n)]


@pytest.mark.parametrize('after_passed,extra,status', [
    (30, [], 'held'), (30, lost(15, False, S + 100), 'unclear'), (30, lost(15, True, S + 100), 'held'),
    (30, lost(15, False, S - 100), 'held'), (15, [], 'regressed'), (15, lost(200, True, S + 100), 'unclear')])
def test_tasks_without_calls_are_set_against_held_and_regressed(after_passed, extra, status):
    """One may have been a task of its period: a failure after the change could undo 'held', a pass after it 'regressed'."""
    rows = rows_with_ids(build(*CHEAPER))
    q = rep(rows, tasks=tasks('b', 30, 30) + tasks('a', 30, after_passed) + extra)['quality']
    assert q['status'] == status


# ---- which profile is the control ------------------------------------------------------------------------------------

A, B = 1000, 2000


def mains(profile, *at, **kw):
    return [row(profile, 's', t, 1000, 0, 0, **kw) for t in at]


def controls(rows, lost, vague=()):
    return ex._controls(rows, lost, ['hit'], A, B, vague)


def test_the_control_is_the_busiest_unaffected_profile_by_main_calls_in_the_period():
    rows = [*mains('x', A, A + 1), *mains('y', A + 2), *mains('y', A + 3, A + 4, kind='auxiliary'), *mains('z', B, B + 1, B + 2),
            *mains('hit', A, A, A)]
    assert controls(rows, {}) == ['x']
    assert controls([], {}) == []


@pytest.mark.parametrize('began, end, counted', [(B - 1, B, True), (B, B + 1, False), (A - 1, A, True), (A - 2, A - 1, False)])
def test_missing_calls_count_when_their_session_touched_the_period(began, end, counted):
    rows = [*mains('x', A), *mains('y', A, A + 1)]
    assert controls(rows, {('x', 'l'): (5, began, end, 'x')}) == (['x', 'y'] if counted else ['y'])


def test_how_many_missing_calls_make_a_profile_a_possible_control():
    rows = [*mains('x', A), *mains('y', A, A + 1, A + 2)]
    assert controls(rows, {('x', 'l'): (1, A, A, 'x')}) == ['y']  # 2 at most, y made 3
    assert controls(rows, {('x', 'l'): (2, A, A, 'x')}) == ['x', 'y']  # as many may have been the busiest too
    assert controls(rows, {('x', 'l'): (1, A, A, 'x')}, vague={('x', 'l')}) == ['x', 'y']  # an unknown number
    assert controls(mains('hit', A), {('x', 'l'): (1, A, A, 'x')}) == ['x']  # no call of another profile in the ledger


@pytest.mark.parametrize('at, control, gone', [
    (A, 'x', True), (B - 1, 'x', True), (B, 'x', False), (A - 1, 'x', False), (A, 'hit', False), (A, None, False), (None, 'x', False)])
def test_when_the_control_noted_at_the_start_has_vanished(at, control, gone):
    exp = dict(profiles=['hit'], control_at_start=dict(profile=control, last_call_at=at))
    assert ex._vanished(exp, [], A, B) == ({(control, None): (1, at, at, control)} if gone else {})


@pytest.mark.parametrize('rows, gone', [
    (mains('x', A), False), (mains('x', B - 1), False), (mains('x', B), True), (mains('x', A - 1), True),
    (mains('y', A), True), (mains('x', A, kind='auxiliary'), True)])
def test_a_control_with_a_main_call_left_in_the_period_has_not_vanished(rows, gone):
    exp = dict(profiles=['hit'], control_at_start=dict(profile='x', last_call_at=A + 1))
    assert bool(ex._vanished(exp, rows, A, B)) is gone


@pytest.mark.parametrize('order, says', [
    (('steady', 'fell'), 'inconclusive (control moved similarly)'), (('thin', 'steady'), 'improved (control not checked)')])
def test_of_several_possible_controls_the_one_that_withholds_the_most_counts(monkeypatch, order, says):
    """Several only when calls are missing: any of them may have been the busiest, so the order must not matter."""
    rows = build(*CHEAPER)
    rows += sessions('steady', 30, S - DAY + 60, SAME[0], 'sb') + sessions('steady', 30, S + 60, SAME[0], 'sa')
    rows += sessions('fell', 30, S - DAY + 60, CHEAPER[0], 'fb') + sessions('fell', 30, S + 60, CHEAPER[1], 'fa')
    rows += sessions('thin', 2, S - DAY + 60, SAME[0], 'tb') + sessions('thin', 2, S + 60, SAME[0], 'ta')
    monkeypatch.setattr(ex, '_controls', lambda *a: list(order))
    r = rep(rows)
    assert r['vs_same_length']['verdict'] == says and r['neutral_control']['profile'] == next(n for n in order if n != 'steady')


# ---- what a report withholds -----------------------------------------------------------------------------------------

def test_before_the_date_no_fall_in_cost_per_task_is_reported():
    exp = dict(EXP, stopped_at=None, decision=dict(at=S + 14 * DAY, set_at=S, moved=[]))
    q = rep(rows_with_ids(build(*CHEAPER)), exp, tasks=tasks('b', 30, 30) + tasks('a', 30, 30))['quality']
    c = q['cost_per_accepted']
    assert (c['result'], c['reason']) == ('unclear', 'no answer before the decision date')


def test_usage_not_read_does_not_replace_not_due():
    exp = dict(EXP, stopped_at=None, decision=dict(at=S + 14 * DAY, set_at=S, moved=[]))
    assert rep(build(*CHEAPER), exp, missing='x')['verdict'] == ex.NOT_DUE


# ---- the advice ------------------------------------------------------------------------------------------------------

def advice(verdict='inconclusive (x)', state='due', sessions=(30, 30), quality='held', short=(), running=True, limit=None, before=None,
           **more):
    r = dict(name='e', verdict=verdict, quality=dict(status=quality), config_warnings=[], running=running, lever='x', comparable=limit, started_at=S, days_elapsed=1,
             before=before or dict(calls=60), decision=dict(state=state, at=S),
             vs_same_length=dict(verdict='too little data' if min(sessions) < 10 else verdict, sessions=sessions), **more)
    return ex.next_steps(r, short)


@pytest.mark.parametrize('state, sessions, calls, says', [
    ('due', (0, 30), 0, ['no ledger data before the start']),
    ('due', (0, 30), 60, ['too few sessions up to the decision date: 0 before / 30 after']),
    ('due', (3, 0), 0, ['too few sessions up to the decision date: 3 before']),
    ('none', (0, 0), 0, ['keep it running: 0 sessions before / 0 after']),
    ('waiting', (3, 3), 60, ['leave the change in place', 'keep it running']),
    ('stopped_early', (3, 3), 60, [])])
def test_what_to_do_with_too_few_sessions(state, sessions, calls, says):
    got = advice('too little data', state, sessions, before=dict(calls=calls))
    assert len(got) == len(says) and all(map(str.startswith, got, says)), got


KEPT = dict(profile='p', kept_seconds=7 * DAY)


@pytest.mark.parametrize('running, limit, said', [
    (True, dict(KEPT, until=S + 30 * DAY), 'Both periods are stored whole until'), (True, dict(KEPT, until=S), 'p keeps its calls for 7 days, so those'),
    (False, dict(KEPT, until=S + 30 * DAY), None), (True, None, None)])
def test_how_long_both_periods_are_stored_is_said_while_it_runs(running, limit, said):
    (got,) = advice('too little data', 'none', (3, 3), running=running, limit=limit)
    assert said in got if said else 'stored whole' not in got and 'keeps its calls' not in got


@pytest.mark.parametrize('verdict, more, says', [
    ('inconclusive (some usage unknown)', dict(short=['p']), 'calls that Hermes counted are not in the ledger of p'),
    ('inconclusive (some usage unknown)', dict(before=dict(calls=60, capture_gap_sessions=1)), 'the source counted use'),
    ('inconclusive (some usage unknown)', {}, 'some usage is unknown'),
    (ex.NO_IDS, {}, 'some calls name no session'),
    ('inconclusive (outcome store damaged)', {}, 'repair the outcome store'),
    ('inconclusive (total use disagrees)', {}, 'compare failed and auxiliary calls'),
    ('inconclusive (periods recorded differently)', {}, 'compare two periods that the same source recorded'),
    (f'{ex.SHIFTED}: other work)', {}, 'the two periods worked on different projects'),
    (ex.STOPPED_EARLY, {}, 'to get a verdict, make the change again'),
    (f'improved ({ex.UNFIXED})', {}, 'to verify it, start a new experiment'),
    ('inconclusive (control moved similarly)', {}, 'name an unaffected profile with --control, or judge a longer period'),
    ('inconclusive (control moved similarly)', dict(state='none'), 'run longer, or name an unaffected profile'),
    ('rejected (cost per accepted task rose)', {}, 'revert the change: each call is cheaper'),
    ('worse', dict(running=False), None), (ex.NOT_READ, {}, None),
    (ex.NO_IDS, dict(short=['p'], before=dict(calls=60, capture_gap_sessions=1)), 'some calls name no session')])
def test_each_verdict_has_one_next_step(verdict, more, says):
    got = advice(verdict, **more)
    assert got == [] if says is None else len(got) == 1 and got[0].startswith(says), got


@pytest.mark.parametrize('can, from_day, running, says', [
    (True, None, True, 'days --days 9` can still answer: its daily sums hold every day before and since the change'),
    (True, '2027-01-20', False, 'from 2027-01-20 on: its daily sums hold every day before and since the change, but its later period ends today, not when you stopped'),
    (False, None, True, 'cannot answer either: nothing kept')])
def test_what_history_can_still_answer_is_said(can, from_day, running, says):
    got = advice(ex.DELETED, running=running, history=dict(days=9, can=can, from_day=from_day, why='nothing kept'))
    assert len(got) == 3 and got[2].endswith(says.removeprefix('days --days 9` ')), got


@pytest.mark.parametrize('state, verdict, status, part', [
    ('due', 'worse', 'unclear', 'rule out a drop (only those of work done up to the decision date count)'),
    ('none', 'worse', 'unclear', 'cannot yet rule out a drop'),
    ('due', 'worse', 'not checked', 'record one outcome per agent session'),
    ('waiting', ex.NOT_DUE, 'regressed', 'This is a warning and no verdict')])
def test_what_to_do_about_outcomes(state, verdict, status, part):
    got = advice(verdict, state, quality=status, running=False)
    (line,) = [x for x in got if part in x]
    assert line.endswith(part) or state != 'none'


@pytest.mark.parametrize('since, days, too_long, later', [(2, 7, False, True), (7, 7, False, False), (180, 180, False, False),
                                                          (181, 181, True, False)])
def test_history_compares_a_week_at_least_and_180_days_at_most(monkeypatch, since, days, too_long, later):
    now = T + 400 * DAY
    change = ex.history.day_of(now - since * DAY)
    seen = []
    monkeypatch.setattr(ex.history, 'unrecorded', lambda home, profiles, first, last, meta, now: seen.append((first, last)))
    h = ex._history('.', dict(EXP, started_at=now - since * DAY), {}, now)
    assert h['days'] == days and h['can'] is not too_long and (h['why'] or '').startswith('it compares 180 days') is too_long
    assert h['from_day'] == (ex.history.day_text(change + days) if later else None)
    assert seen == ([] if too_long else [(change - days, change + since)])


# ---- the decision date -----------------------------------------------------------------------------------------------

def keeps(monkeypatch, keep=None, gone=None):
    monkeypatch.setattr(ex.history, 'keeps', lambda *a: {'p': (keep, gone)})


@pytest.mark.parametrize('lost_for, reaches', [(None, None), (DAY - 1, None), (DAY, DAY), (3 * DAY, 3 * DAY)])
def test_calls_lost_before_the_change_limit_the_date_only_when_a_day_or_more_is_left(monkeypatch, lost_for, reaches):
    keeps(monkeypatch, gone=lost_for and S - lost_for)
    assert ex.latest_date('.', ['p'], S)[0] == (reaches and S + reaches)


def test_the_latest_date_is_refused_only_when_it_is_passed(monkeypatch):
    keeps(monkeypatch, keep=7 * DAY)
    last = ex.latest_date('.', ['p'], S)[0]
    assert last == S + 3 * DAY
    assert ex._decide_at(None, S, S, '.', ['p']) == last
    at = lambda days: ex._decide_at(f'{days}d', S, S, '.', ['p'])
    assert at(3) == last and at(3 + 1 / DAY) == last + 1  # the second that printing and reading a date can lose
    for late in (3 + 2 / DAY, 4):
        with pytest.raises(ValueError, match='too late'):
            at(late)
    with pytest.raises(ValueError, match='not after the start'):
        at(0)
    keeps(monkeypatch)
    assert at(400) == S + 400 * DAY and ex._decide_at(None, S, S, '.', ['p']) == S + ex.DECIDE_DAYS * DAY


def dated(set_at=S, at=S + 10 * DAY, moved=(), now=S + 2 * DAY):
    return ex.decision(dict(EXP, stopped_at=None, decision=dict(at=at, set_at=set_at, moved=list(moved))), now)


def test_what_the_report_says_about_the_date():
    d = dated()
    assert d['fixed_in_advance'] and d['note'] == f'{ex._date(S + 10 * DAY)}, in 8.0 days: until then there are figures and no verdict'
    assert dated(set_at=S + DAY)['fixed_in_advance'] and dated(set_at=S - DAY)['note'].endswith('no verdict')  # a tenth had passed, no more
    late = dated(set_at=S + DAY + 1)
    assert not late['fixed_in_advance']
    assert late['note'].endswith('; set 1.0 days after the change, when figures could already be seen')
    move = dict(at=S + 2 * DAY, was=S + 10 * DAY, to=S + 20 * DAY)
    note = dated(at=S + 20 * DAY, moved=[move])['note']
    assert note.endswith(f"; moved from {ex._date(S + 10 * DAY)} to {ex._date(S + 20 * DAY)} on {ex._date(S + 2 * DAY)}, "
                         '2.0 days after the change, when figures could already be seen') and '; set ' not in note
    assert dated(at=S + 20 * DAY, moved=[dict(move, at=S)])['note'].endswith('0.0 days after the change')


def test_a_move_counts_against_the_earlier_of_the_two_dates():
    """A tenth of the shorter period: a date that was pulled in after that was chosen with the figures in sight."""
    move = lambda was, to: dated(at=to, moved=[dict(at=S + 2 * DAY, was=was, to=to)])['fixed_in_advance']
    assert move(S + 30 * DAY, S + 25 * DAY) and not move(S + 30 * DAY, S + 15 * DAY) and not move(S + 15 * DAY, S + 30 * DAY)


@pytest.mark.parametrize('now, first', [(S + 10 * DAY - 1, 'the verdict comes on '), (S + 10 * DAY, 'judged up to ')])
def test_start_says_that_a_date_has_passed(monkeypatch, now, first):
    keeps(monkeypatch)
    lines = ex.start_lines(dict(EXP, stopped_at=None, decision=dict(at=S + 10 * DAY, set_at=S, moved=[])), '.', now=now)
    assert lines[0].startswith(first) and len(lines) == 1
    unfixed = ex.start_lines(dict(EXP, decision=dict(at=S + 10 * DAY, set_at=S + 2 * DAY, moved=[])), '.', now=now)
    assert unfixed[1].endswith(f'`improved ({ex.UNFIXED})`')


@pytest.mark.parametrize('until, says', [(T + 20 * DAY, 'the period before the change is no longer stored whole: p keeps its calls for 7 days'),
                                         (T + 20 * DAY + 1, '`tokenscope experiment stop e` keeps the verdict')])
def test_start_says_when_the_period_before_is_already_gone(monkeypatch, until, says):
    monkeypatch.setattr(ex, 'comparable', lambda *a: dict(until=until, profile='p', kept_seconds=7 * DAY))
    assert ex.start_lines(EXP, '.', now=T + 20 * DAY)[1].startswith(says)


# ---- two earlier mixes -----------------------------------------------------------------------------------------------

class Folders:
    def current(self, stamp):
        return stamp.startswith('k:')


OLDER = 'the projects of these calls were recorded by an older version'
UNSTORED = 'the project of these calls is not recorded'


@pytest.mark.parametrize('earlier, later, says', [
    ([{'k:a': 100}, {'k:a': 100}], {'k:a': 100}, None),
    ([{'k:a': 100}, {'k:b': 100}], {'k:a': 100}, ex.OTHER_WORK),  # either one that differs is enough
    ([{'k:b': 100}, {'k:a': 100}], {'k:a': 100}, ex.OTHER_WORK),
    ([{'k:a': 50, 'k:b': 50}], {'k:c': 20, '': 80}, ex.OTHER_WORK),  # it differs whatever the unknown ones were
    ([{'k:a': 100}, {'k:a': 80, '': 20}], {'k:a': 100}, UNSTORED),
    ([{'k:a': 100}], {'k:a': 80, '': 10, 'old:a': 10}, UNSTORED),
    ([{'k:a': 100}], {'k:a': 80, '': 9, 'old:a': 11}, OLDER),
    ([{'k:a': 100}], {'k:a': 85, '': 15}, None),
    ([{'k:a': 90, '': 10}, {'k:a': 70, '': 10, 'old:b': 20}], {'k:a': 90, '': 10}, OLDER),
    ([{'k:a': 90, 'old:x': 10}, {'k:a': 74, 'k:b': 11, '': 15}], {'k:a': 90, 'old:x': 10}, ex.OTHER_WORK),
    ([{'k:a': 100}, {'k:b': 100}], {'k:a': 60, '': 40}, ex.OTHER_WORK),  # one of the two surely differs, unknown calls or not
    ([{'k:a': 70, 'k:b': 30}], {'k:a': 50, 'k:c': 20, '': 30}, ex.OTHER_WORK)])  # one project of several is enough
def test_whether_two_earlier_mixes_show_the_same_work_as_a_later_one(earlier, later, says):
    got = ex.work_doubt(earlier, later, Folders())
    assert got is None if says is None else got.startswith(says), got


# ---- monitor: what else it says --------------------------------------------------------------------------------------

def test_a_fall_in_the_pass_rate_ends_an_improvement_that_still_saves(tmp_path):
    m = monitored(tmp_path, CHEAPER[1], tasks=tasks('a', 30, 30) + tasks('l', 30, 10))
    assert (m['result'], m['quality']) == ('no_longer_holds', 'regressed') and m['reason'] == 'the pass rate fell since it was measured'


def test_a_saving_with_the_pass_rate_held_still_holds(tmp_path):
    m = monitored(tmp_path, CHEAPER[1], tasks=tasks('a', 30, 30) + tasks('l', 30, 30))
    assert m['result'] == 'holds' and not any('control' in x for x in m['notes'])


def test_a_control_with_too_few_calls_is_said_to_be_unchecked(tmp_path):
    m = monitored(tmp_path, CHEAPER[1], tasks=tasks('a', 30, 30) + tasks('l', 30, 30), thin=True)
    assert m['cost'] == 'improved (control not checked)' and m['result'] == 'cannot_tell' and 'control not checked: too little data' in m['notes']


@pytest.mark.parametrize('kw, result, says', [
    # one later call without a session id: how sure a rise is cannot be said
    (dict(extra=[row('p', None, E + 90, 1000, 0, 1000)]), 'cannot_tell', 'session ids missing'),
    # the mix of the measured period counts too, not only the one before the change
    (dict(tweak=dict(after_model_mix={'n': 100.0})), 'cannot_tell', 'but the model mix shifted')])
def test_more_that_keeps_a_rise_from_ending_an_improvement(tmp_path, kw, result, says):
    m = monitored(tmp_path, SAME[0], **kw)
    assert m['result'] == result and says in m['reason'], m


def test_a_control_that_rose_does_not_put_a_saving_that_is_still_there_in_doubt(tmp_path):
    m = monitored(tmp_path, CHEAPER[1], control=(2000, 0, 2000), tasks=tasks('a', 30, 30) + tasks('l', 30, 30))
    assert m['result'] == 'holds', m
