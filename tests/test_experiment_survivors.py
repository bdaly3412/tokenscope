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


def monitored(tmp_path, later, others=(), control=None, later_model='m', **kw):
    """An experiment that saved (CHEAPER), then `later` calls of the same sessions' shape after it was stopped."""
    measured_rows = build(*CHEAPER)
    r = ex.report(EXP, measured_rows, in_projects(measured_rows), {}, tmp_path, now=E, control='c')
    assert r['vs_same_length']['verdict'] == 'improved'
    kept = ex.kept(EXP, measured_rows, in_projects(measured_rows), {}, tmp_path, r)
    rows = measured_rows + sessions('p', 30, E + 100, later, 'l') + sessions('c', 30, E + 100, control or SAME[0], 'cl')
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
