"""The decision date of an experiment (#275): no verdict before it, the same one at every look after it, and what a moved or missing date means."""
import importlib.util
import json
from pathlib import Path

import pytest
from test_experiment import DAY, EXP, build, in_projects
from test_experiment_quality import CHEAPER, rows_with_ids, tasks
from test_findings import BROKEN, STEADY, World
from test_json_schemas import SCHEMAS, check
from test_reingest import clock  # noqa: F401 - a fixture
from test_short_retention import BOT, CHANGE, judge, write

from tokenscope import experiment as ex, findings, history
from tokenscope.cli import main

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('experiment_looks', ROOT / 'benchmarks' / 'experiment_looks.py')
looks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(looks)
S = EXP['started_at']


def dated(at, set_at=S, moved=(), **more):
    return dict(EXP, stopped_at=None, decision=dict(at=at, set_at=set_at, moved=list(moved)), **more)


def rep(exp, now, rows=None, ts=None):
    rows = rows_with_ids(build(*CHEAPER)) if rows is None else rows
    return ex.report(exp, rows, in_projects(rows), {}, '.', now=now, tasks=tasks('b', 30, 27) + tasks('a', 30, 30) if ts is None else ts)


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    return World(tmp_path / 'home', monkeypatch, capsys)


# --- the rate -----------------------------------------------------------------------------------------------------------

def test_looking_daily_finds_no_more_than_looking_once():
    """10 ledgers in which nothing changed, and one for which every report is made, also those that the script knows the answer of."""
    looks.looks(1, 4, '.', check=True)
    r = looks.run(10, per_day=4, seed=9)
    assert r['no_claim_before_the_date'] and r['dated_is_one_look']
    f = r['false_improved']
    assert f['dated'] == f['one_look'] and f['cost_only']['no_date']['times'] > f['cost_only']['one_look']['times']


def test_a_report_without_outcomes_and_control_says_no_more_than_the_cost_claim(monkeypatch):
    monkeypatch.setattr(ex, 'BOOT', looks.BOOT)
    seen = set()
    for seed, factor in [(s, f) for s in range(6) for f in (1, .6)]:
        rows, meta, _, sessions = looks.world(seed, 6, factor)
        mine = sessions['changed']
        claim = looks.fell(looks.units(mine, -14, 0), looks.units(mine, 0, 14), ex.THRESHOLD)
        r = ex.report(looks.experiment(14), [r for r in rows if r['profile'] == 'changed'], meta, {}, '.', now=looks.CHANGE + 14 * DAY)
        assert r['verdict'].startswith('improved') is (claim and 'rebuild' not in r['vs_same_length']['note']), (seed, factor, r['verdict'])
        seen.add(claim)
    assert seen == {True, False}


def test_the_committed_report_supports_what_the_docs_say():
    r = json.loads((ROOT / 'benchmarks' / 'reports' / 'experiment-looks.json').read_text(encoding='utf-8'))
    f = r['false_improved']
    assert r['worlds'] >= 2000 and r['no_claim_before_the_date'] and r['dated_is_one_look'] and f['dated'] == f['one_look']
    assert f['dated']['improved_any']['range95'][1] <= r['stated_rate'] and f['dated']['improved']['range95'][1] <= r['stated_rate']
    assert f['cost_only']['no_date']['share'] > 2.5 * f['cost_only']['one_look']['share']


# --- before and after the date ------------------------------------------------------------------------------------------

@pytest.mark.parametrize('shapes, passed', [(CHEAPER, 30), (CHEAPER[::-1], 30), ((CHEAPER[0],) * 2, 30), (CHEAPER, 5)])
def test_no_claim_before_the_date(shapes, passed):
    """Cheaper, dearer, the same, or worse work: the figures are there, and nothing says improved, worse or rejected."""
    rows, ts = rows_with_ids(build(*shapes)), tasks('b', 30, 30) + tasks('a', 30, passed)
    exp = dated(S + 3 * DAY)
    early, late = rep(exp, S + DAY, rows, ts), rep(exp, S + 3 * DAY, rows, ts)
    said = [early['verdict'], *(early[k]['verdict'] for k in ('vs_same_length', 'vs_14d_baseline', 'neutral_control'))]
    assert not [v for v in said if v.startswith(ex.CLAIMS) or 'regressed' in v] and early['verdict'] == ex.NOT_DUE
    assert early['vs_same_length']['rel'] == late['vs_same_length']['rel'] is not None
    assert early['quality']['cost_per_accepted']['result'] == 'unclear' and early['decision']['state'] == 'waiting'
    assert late['verdict'].startswith(ex.CLAIMS) and late['decision']['state'] == 'due'
    text = ex.render(early)
    assert f'VERDICT: not due yet (the verdict comes on {ex._date(S + 3 * DAY)})' in text and 'keep the change' not in text
    # a pass rate that has fallen is a warning, and no verdict
    assert any('This is a warning and no verdict' in s for s in early['next']) is (passed == 5)
    assert findings._period_state(early['verdict']) == 'inconclusive'


def test_what_can_still_be_put_right_is_said_before_the_date():
    rows = rows_with_ids(build(*CHEAPER))
    rows[0]['session_id'] = None
    assert rep(dated(S + 3 * DAY), S + DAY, rows)['verdict'] == ex.NO_IDS


def test_later_calls_change_nothing_after_the_date():
    """Dear calls after the date: with every later look taking in new days, one of them could turn the answer."""
    rows = rows_with_ids(build(*CHEAPER) + [dict(r, started_at=r['started_at'] + 2 * DAY, ended_at=r['ended_at'] + 2 * DAY, session_id='late' + r['session_id'])
                                            for r in build((1000, 0, 1000), (100_000, 0, 100_000)) if r['started_at'] >= S])
    first, *more = (rep(dated(S + DAY), S + d * DAY, rows) for d in (1, 2, 5, 20))
    assert first['verdict'] == 'improved' and first['days_elapsed'] == 1
    for r in more:
        assert all(r[k] == first[k] for k in ('verdict', 'vs_same_length', 'before', 'after', 'quality', 'neutral_control'))
    assert ex.window_start(dated(S + DAY), S + 20 * DAY) == S - DAY


def test_stopping_before_the_date_gives_no_verdict():
    r = rep(dict(dated(S + 3 * DAY), stopped_at=S + DAY), S + 9 * DAY)
    assert r['verdict'] == ex.STOPPED_EARLY and findings._period_state(r['verdict']) == 'inconclusive'
    assert 'stopped before it' in ex.summary(r)['note'] and any('new experiment' in s for s in r['next'])


# --- the date -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('set_at, moved, fixed', [
    (S - DAY, [], True), (S, [], True), (S + .09 * DAY, [], True), (S + .2 * DAY, [], False), (S + 5 * DAY, [], False),
    (S, [dict(at=S + .05 * DAY, was=S + 9 * DAY, to=S + DAY)], True),
    (S, [dict(at=S + .5 * DAY, was=S + 2 * DAY, to=S + DAY)], False),
    (S, [dict(at=S + 2 * DAY, was=S + 1.5 * DAY, to=S + 90 * DAY)], False),  # the first date had passed
    (S, [dict(at=S + .5 * DAY, was=S + 2 * DAY, to=S + 9 * DAY), dict(at=S + .6 * DAY, was=S + 9 * DAY, to=S + DAY)], False)])
def test_only_a_date_fixed_in_advance_verifies(set_at, moved, fixed):
    exp = dated(moved[-1]['to'] if moved else S + DAY, set_at, moved)
    r = rep(exp, max(exp['decision']['at'], S + 6 * DAY))
    assert r['decision']['fixed_in_advance'] is fixed
    assert r['verdict'] == ('improved' if fixed else f'improved ({ex.UNFIXED})')
    assert findings._period_state(r['verdict']) == ('verified' if fixed else 'unconfirmed')
    text = ex.render(r)
    assert all(f"moved from {ex._date(m['was'])} to {ex._date(m['to'])}" in text for m in moved)
    assert 'when figures could already be seen' in text or fixed


def test_an_experiment_of_an_earlier_version_is_judged_up_to_the_day_you_look():
    old = {k: v for k, v in EXP.items() if k != 'decision'}
    r = rep(dict(old, stopped_at=None), S + DAY)
    assert r['verdict'] == f'improved ({ex.UNFIXED})' and r['decision']['state'] == 'none' and 'started by an earlier version' in ex.render(r)
    assert rep(dict(old, stopped_at=None), S + 2 * DAY)['days_elapsed'] == 2
    assert 'no decision date' in ex.render_list([old])
    assert 'decision' not in findings.period(dict(old, note=''))


def test_a_stopped_experiment_of_an_earlier_version_is_not_kept_running():
    old = {k: v for k, v in EXP.items() if k != 'decision'}
    few = rows_with_ids(build(*CHEAPER, n_before=3, n_after=3))
    steps = {stop: ' '.join(rep(dict(old, stopped_at=stop), S + 2 * DAY, few)['next']) for stop in (None, S + 2 * DAY)}
    assert 'keep it running: 3 sessions before / 3 after' in steps[None] and 'keep it running' not in steps[S + 2 * DAY]
    assert 'it was stopped with too few sessions: 3 before / 3 after' in steps[S + 2 * DAY] and 'a new experiment' in steps[S + 2 * DAY]


@pytest.mark.parametrize('ahead', (True, False))
def test_the_day_until_which_calls_are_stored_is_not_given_when_it_has_passed(monkeypatch, ahead):
    """0.10.0 kept what it ingested for seven days from the ingest, so older calls can still be there after the time a ledger keeps them."""
    until = S + (3 if ahead else 1) * DAY
    monkeypatch.setattr(ex, 'comparable', lambda *a: dict(until=until, gone_at=S + 7 * DAY, profile='agent:claude-code', kept_seconds=7 * DAY))
    old = dict({k: v for k, v in EXP.items() if k != 'decision'}, stopped_at=None)
    said = ' '.join(rep(old, S + 2 * DAY, rows_with_ids(build(*CHEAPER, n_before=3, n_after=3)))['next'])
    assert (f'stored whole until {ex._date(until)}' in said) is ahead
    assert ('agent:claude-code keeps its calls for 7 days, so those from before the change can go at any time' in said) is not ahead
    assert ex.KEEP in said


def cli(store, home, *args, code=0):
    try:
        assert main(['experiment', '--store', str(store), '--home', str(home), *map(str, args)]) == code
    except SystemExit as e:
        assert e.code == code


def test_the_default_date_is_two_weeks_or_what_fits(tmp_path, clock, capsys):  # noqa: F811
    for _ in write(clock, tmp_path / 'h', -4, 0, lambda d: 10000):
        pass
    (tmp_path / 'none').mkdir()
    store, start = tmp_path / 'x.json', ['--lever', 'x', '--from', 'now', '--profile']
    cli(store, tmp_path / 'none', 'start', 'free', *start, 'default')
    cli(store, tmp_path / 'h', 'start', 'week', *start, BOT)
    assert [e['decision'] for e in ex.load(store)] == [dict(at=CHANGE + d * DAY, set_at=CHANGE, moved=[]) for d in (14, 3)]
    cli(store, tmp_path / 'h', 'start', 'late', *start, BOT, '--decide', '4d', code=2)
    err = capsys.readouterr().err
    assert 'is too late: agent:bot keeps its calls for 7 days' in err and ex._date(CHANGE + 3 * DAY) in err and 'TOKENSCOPE_STUDY=1' in err
    for bad, why in (('0d', 'not after the start'), ('2020-01-01', 'not after the start'), ('soon', 'must be days after the start')):
        cli(store, tmp_path / 'h', 'start', 'bad', *start, BOT, '--decide', bad, code=2)
        assert why in capsys.readouterr().err
    assert [e['name'] for e in ex.load(store)] == ['free', 'week']


def test_the_verdict_can_be_read_for_a_day_before_the_calls_expire(tmp_path, clock):  # noqa: F811
    """At the default seven days: three days on each side, and the period before is whole until the fourth."""
    exp = dict(name='e', lever='x', expected=None, profiles=[BOT], note='', started_at=CHANGE, created_at=CHANGE, stopped_at=None,
               config_at_start={BOT: {}}, decision=dict(at=CHANGE + 3 * DAY, set_at=CHANGE, moved=[]))
    said = {day: judge(tmp_path, clock[0], exp) for day in write(clock, tmp_path, -5, 6, lambda d: 6000 if d >= 0 else 10000) if day > 0}
    assert [said[d]['verdict'] for d in (1, 2)] == ['too little data', ex.NOT_DUE]
    assert said[3]['verdict'].startswith('improved per recorded call (projects not known') and said[3]['comparable']['until'] == CHANGE + 4 * DAY
    assert said[4]['vs_same_length'] == said[3]['vs_same_length']
    part = said[5]['stored_comparison']
    assert said[5]['verdict'] == ex.DELETED and part['verdict'].startswith('improved per') and ex.UNFIXED in part['verdict']


def test_a_profile_that_has_lost_calls_gets_a_date_that_reaches_no_further_back(tmp_path, monkeypatch):
    for keep, gone, days in ((None, 0, 14), (90 * DAY, 0, 14), (7 * DAY, S - 2 * DAY, 2), (7 * DAY, S - 100, 3), (None, S - 5 * DAY, 5), (3600, 0, .5 * (1 - 1 / 7) / 24)):
        monkeypatch.setattr(history, 'keeps', lambda *a, keep=keep, gone=gone: {'p': (keep, gone)})
        assert ex._decide_at(None, S, S, tmp_path, ['p']) == pytest.approx(S + days * DAY)


def test_a_moved_date_is_recorded_and_shown_everywhere(world):
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'one', '--lever', 'x', '--from', 'now', '--finding', fid, '--decide', '3d')
    started = world.now
    world.work(STEADY)
    e = world.life(fid)['experiments'][0]
    assert (e['verdict'], e['decision_at'], e['state']) == (ex.NOT_DUE, started + 3 * DAY, 'running') and 'the verdict comes on' in e['reason']
    out = world.experiment('decide', 'one', '1d')
    assert 'moved from' in out and f'improved ({ex.UNFIXED})' in out
    assert ex.find(world.store, 'one')['decision'] == dict(at=started + DAY, set_at=started, moved=[dict(at=world.now, was=started + 3 * DAY, to=started + DAY)])
    r = json.loads(world.experiment('report', 'one', '--json'))
    assert r['verdict'] == f'improved ({ex.UNFIXED})' and len(r['decision']['moved']) == 1
    assert world.life(fid)['experiments'][0]['verdict'] == r['verdict']  # what follows a finding knows the date from its own log
    world.experiment('stop', 'one')
    life = world.life(fid)
    assert life['state'] == 'unconfirmed' and 'moved from' in life['experiments'][0]['reason'] and 'moved from' in world.optimise('--explain', fid)
    assert 'is stopped' in world.experiment('decide', 'one', '2d', code=2)
    assert 'no experiment named' in world.experiment('decide', 'two', '2d', code=2)


def test_an_older_experiment_can_get_a_date(world):
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'one', '--lever', 'x', '--from', 'now', '--finding', fid)
    for path, cut in ((world.store, lambda s: json.dumps({'experiments': [{k: v for k, v in e.items() if k != 'decision'} for e in json.loads(s)['experiments']]})),
                      (findings.log_path(world.home), without_date)):
        path.write_text(cut(path.read_text(encoding='utf-8')), encoding='utf-8')
    world.work(STEADY)
    e = world.life(fid)['experiments'][0]
    assert e['verdict'] == f'improved ({ex.UNFIXED})' and e['decision_at'] is None
    world.experiment('decide', 'one', '2d')
    assert world.life(fid)['experiments'][0]['verdict'] == ex.NOT_DUE and ex.find(world.store, 'one')['decision']['moved'] == []
    world.work(STEADY)
    assert 'result recorded' in world.experiment('stop', 'one') and world.life(fid)['state'] == 'unconfirmed'


def without_date(text):
    o = json.loads(text)
    del o['exp']['decision']
    return json.dumps(dict(o, sum=findings._sum(o))) + '\n'


def test_a_result_is_followed_from_its_date_and_not_from_the_day_it_was_stopped(world):
    """Stopped two days late: those days are in neither period, so whether the improvement holds is asked of them too."""
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'one', '--lever', 'x', '--from', 'now', '--finding', fid)
    world.work(STEADY)
    world.work(BROKEN, days=2)
    assert ': improved' in world.experiment('stop', 'one')
    life = world.life(fid)
    assert life['state'] == 'no_longer_holds' and life['experiments'][0]['monitoring']['comparison'].startswith('2.0 days of calls since')
    assert not check(SCHEMAS / 'recommendations.json', world.doc())


def test_stop_says_that_it_was_too_early(world):
    world.work(BROKEN)
    world.experiment('start', 'one', '--lever', 'x', '--from', 'now', '--decide', '3d')
    world.work(STEADY)
    out = world.experiment('stop', 'one')
    assert 'no verdict: it was due on' in out
    kept = ex.find(world.store, 'one')['result']
    assert kept['verdict'] == ex.STOPPED_EARLY and 'stopped before it' in kept['note'] and ex.STOPPED_EARLY in world.cli('history', '--home', world.home, '--store', world.store, '--days', '7')


def test_the_digest_says_when_the_verdict_comes(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('digest_dates', ROOT / 'scripts' / 'tokenscope_digest.py')
    digest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(digest)
    rows = rows_with_ids(build(*CHEAPER))
    monkeypatch.setattr('tokenscope.sources.load_attempts', lambda *a, **k: rows)
    monkeypatch.setattr('tokenscope.sources.load_sessions', lambda *a, **k: in_projects(rows))
    for at, want in ((S + 3 * DAY, f'verdict not due yet (due {ex._date(S + 3 * DAY)})'), (S + DAY, 'verdict improved per recorded call (quality not checked) ')):
        ex.save(tmp_path / 'experiments.json', [dated(at)])
        assert want in '\n'.join(digest.extra_sections(tmp_path / 'home', tmp_path, None, 7, S + 1.5 * DAY))
