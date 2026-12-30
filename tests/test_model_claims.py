"""`counterfactual`, `route` and the outcome rules of `optimise` must not call a model or a profile cheaper, or good enough, from the
tasks and calls that happened to report (docs/measurement.md, "Claims"). Rows go through the real writer, reports through the CLI.

One call = 1,000 uncached prompt tokens = 1,000 units, times the model's multiplier: big 2, small 0.5.
"""
import json
import random
import time

import pytest
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import HOUR, state

MULT = '{"big": 2, "small": 0.5}'
FULL = usage(1000)


class Models:
    """`n` accepted tasks per model, one call each, plus auxiliary traffic on `big` that a policy could move."""

    def __init__(self, tmp_path, n=40, aux=20):
        self.home, self.t = tmp_path / 'h', time.time() - 5 * HOUR
        self.led, self.tasks, self.n = Ledger(self.home), [], 0
        self.call('first', 'big', at=self.t - HOUR)
        for model in ('big', 'small'):
            for i in range(n):
                self.task(f'{model}{i}', model)
        for i in range(aux):
            self.call(f'big{i % n}', 'big', kind='aux')

    def call(self, sid, model, use=FULL, at=None, kind='ok'):
        self.n += 1
        p = dict(api_request_id=f'q{self.n}', session_id=sid, started_at=at or self.t + self.n, ended_at=(at or self.t + self.n) + 1, provider='p', model=model)
        hook = dict(ok='post_api_request', aux='post_auxiliary_call', fail='api_request_error')[kind]
        self.led.rows.append((hook, dict(p, error_type='Timeout') if kind == 'fail' else dict(p, aux_task='title', usage=use)))

    def task(self, sid, model=None, passed=True, use=FULL, link=True, kind='ok'):
        if model:
            self.call(sid, model, use, kind=kind)
        self.tasks.append(dict(id=sid, passed=passed, recorded_at=self.t + 4 * HOUR, **(dict(session_id=sid) if link else {})))

    def write(self):
        self.led.write()
        (self.home / 'tokenscope' / 'outcomes.jsonl').write_text(''.join(json.dumps(t) + '\n' for t in self.tasks), encoding='utf-8')
        return self.home


def small(w, capsys, *args):
    d = cli(capsys, 'counterfactual', '--home', w.write(), '--from', 'big', '--to', 'small', '--multipliers', MULT, '--quality-target', .8, *args, '--json')
    return d, d['targets'][0]


def test_counterfactual_still_claims_when_everything_is_known(tmp_path, capsys):
    d, b = small(Models(tmp_path), capsys)
    assert b['verdict'].startswith('cheaper per verified success') and b['quality']['meets_target'] == 'meets' and d['cheapest_meeting_target'] == 'small'


def test_counterfactual_counts_tasks_of_the_target_that_reported_no_usage(tmp_path, capsys):
    """40 accepted tasks on small reported their usage, 30 rejected ones did not. They ran on small all the same: 40 of 70 pass, not 40 of 40."""
    w = Models(tmp_path)
    for i in range(30):
        w.task(f'bad{i}', 'small', passed=False, use=None)
    d, b = small(w, capsys)
    assert (b['quality']['target_passed'], b['quality']['target_tasks']) == (40, 70)
    assert b['quality']['meets_target'] == 'below' and d['cheapest_meeting_target'] is None


@pytest.mark.parametrize('how', ['no calls', 'by time', 'other model may dominate'])
def test_counterfactual_makes_no_claim_while_tasks_could_belong_to_the_target(how, tmp_path, capsys):
    """30 rejected tasks whose model is not established. If they ran on small, 40 of 70 passed there: neither cheaper nor good enough."""
    w = Models(tmp_path)
    for i in range(30):
        if how == 'no calls':
            w.task(f'bad{i}', passed=False)
        elif how == 'by time':
            w.call(f'elsewhere{i}', 'big')
            w.tasks.append(dict(id=f'bad{i}', passed=False, started_at=w.t + w.n - .2, ended_at=w.t + w.n + .2, recorded_at=w.t + 4 * HOUR))
        else:
            w.task(f'bad{i}', 'big', passed=False)
            w.call(f'bad{i}', 'small', None)
    d, b = small(w, capsys)
    assert b['verdict'].startswith('inconclusive') and b['quality']['meets_target'] != 'meets' and d['cheapest_meeting_target'] is None
    assert d['tasks_without_a_known_model'] == 30


def test_counterfactual_gives_no_change_from_the_calls_that_reported(tmp_path, capsys):
    w = Models(tmp_path)
    w.call('big0', 'big', None)
    _, b = small(w, capsys)
    assert b['cost']['lower_bound'] and b['cost']['change_vs_actual_pct'] == [None] * 3 and b['cost']['break_even_pass_rate'] == [None] * 3
    assert b['verdict'].startswith('inconclusive') and b['base_tasks'] == 40


def test_counterfactual_without_an_interval_makes_no_claim(tmp_path, capsys):
    """Two tasks on one session: their costs are not independent, so there is no interval, and a point is no evidence."""
    w = Models(tmp_path)
    w.tasks.append(dict(id='again', passed=True, session_id='big0', recorded_at=w.t + 4 * HOUR))
    _, b = small(w, capsys)
    assert b['actual']['per_success_ci95'] is None and b['verdict'].startswith('inconclusive')


# --- routing -----------------------------------------------------------------------------------------------------------

def recommend(w, capsys, *args):
    return cli(capsys, 'route', 'recommend', '--home', w.write(), '--multipliers', MULT, '--quality-target', .7, '--days', 1, *args, '--json')


def test_route_recommend_still_recommends_when_everything_is_known(tmp_path, capsys):
    d = recommend(Models(tmp_path), capsys)
    assert d['recommended'] and d['admissible_targets'] == ['small']


@pytest.mark.parametrize('how', ['usage not reported', 'only failed calls', 'no calls'])
def test_route_recommend_does_not_drop_the_rejected_tasks_of_a_target(how, tmp_path, capsys):
    """40 accepted and 30 rejected tasks on small: 40 of 70 is below the 70% target, whatever the rejected ones left behind."""
    w = Models(tmp_path)
    for i in range(30):
        w.task(f'bad{i}', None if how == 'no calls' else 'small', passed=False, use=None, kind='fail' if how == 'only failed calls' else 'ok')
    d = recommend(w, capsys)
    assert not d['recommended'] and d['admissible_targets'] == [] and d['inadmissible_targets'][0]['model'] == 'small'


@pytest.mark.parametrize('kind', ['answer', 'failed'])
def test_a_saving_must_survive_the_calls_that_reported_nothing(kind, tmp_path, capsys):
    """20 auxiliary calls of 2,000 units would cost 500 to 625 on small: 27,500 saved at least. One more call that would move reported nothing. An answer has no
    upper end. A failed one is assumed to be at most 1,000,000 written and 64,000 out: 1,570,000 x 0.5 x 1.25 on small, far above the saving."""
    w = Models(tmp_path)
    w.call('big1', 'big', None, kind='aux')
    if kind == 'failed':
        w.led.rows[-1][1]['error'] = 'boom'
    d = recommend(w, capsys)
    assert not d['recommended'] and any('did not report' in r for r in d['reasons'])
    s = d['in_sample']
    assert s['saving_established'] is False and s['unknown_moved']['calls'] == 1
    assert s['unknown_moved']['simulated_at_most'] == (None if kind == 'answer' else 981_250)


def test_an_unreported_call_that_would_not_move_does_not_matter(tmp_path, capsys):
    """A policy that moves only auxiliary calls leaves a main call without usage where it was: it costs the same on both sides."""
    w = Models(tmp_path)
    w.call('nobody', 'big', None)  # a session of its own: without an id it could be any task's
    policy = tmp_path / 'p.json'
    policy.write_text(json.dumps(dict(rules=[dict(when=dict(kind='auxiliary'), route_to='small')])), encoding='utf-8')
    d = cli(capsys, 'route', 'simulate', policy, '--home', w.write(), '--multipliers', MULT, '--quality-target', .7, '--json')
    assert d['calls_unknown_usage_left_out'] == 1 and d['unknown_moved']['calls'] == 0 and d['saving_established'] is True
    assert d['quality']['gate'] == 'verified'


def test_route_simulate_says_how_many_failed_calls_it_leaves_out(tmp_path, capsys):
    w = Models(tmp_path)
    w.call('big1', 'big', kind='fail')
    policy = tmp_path / 'p.json'
    policy.write_text(json.dumps(dict(rules=[dict(when=dict(kind='auxiliary'), route_to='small')])), encoding='utf-8')
    d = cli(capsys, 'route', 'simulate', policy, '--home', w.write(), '--multipliers', MULT, '--json')
    assert d['failed_calls_left_out'] == 1 and d['calls_priced'] == 101  # 1 + 80 + 20 answered


# --- optimise ----------------------------------------------------------------------------------------------------------

class Profiles:
    """`n` accepted tasks in each of two profiles: `default` at 3,000 units, `coder` at 1,000, one project."""

    def __init__(self, tmp_path, n=40):
        self.home, self.now = tmp_path / 'h', time.time()
        self.leds = {p: Ledger(self.home, p) for p in ('default', 'coder')}
        self.tasks, self.sessions = [], {'default': [], 'coder': []}
        for p, size in (('default', 3000), ('coder', 1000)):
            self.leds[p].ok('before', self.now - 60 * HOUR, usage(1))
            for i in range(n):
                self.task(p, f'{p}{i}', self.now - 40 * HOUR + i * 600, usage(size + i % 5))

    def task(self, profile, sid, at, use=None, passed=True, calls=True):
        if calls:
            self.leds[profile].ok(sid, at, use)
            self.sessions[profile].append((sid, None, at, '/repos/alpha'))
        self.tasks.append(dict(id=f't-{sid}', passed=passed, session_id=sid, recorded_at=self.now - HOUR))

    def findings(self, capsys, rule):
        for p, led in self.leds.items():
            led.write()
            state(self.home, self.sessions[p], p)
        (self.home / 'tokenscope' / 'outcomes.jsonl').write_text(''.join(json.dumps(t) + '\n' for t in self.tasks), encoding='utf-8')
        d = cli(capsys, 'optimise', '--home', self.home, '--days', 5, '--json')
        return [f for f in d['findings'] if f['rule'] == rule]


def test_r10_names_the_dearer_profile_when_everything_is_known(tmp_path, capsys):
    (f,) = Profiles(tmp_path).findings(capsys, 'R10')
    assert f['title'].startswith('default uses more per verified success than coder')


@pytest.mark.parametrize('how', ['usage not reported', 'no calls'])
def test_r10_does_not_compare_the_profiles_survivors(how, tmp_path, capsys):
    """40 more tasks of coder were rejected and reported nothing, or left no calls: coder may well be the dearer one."""
    w = Profiles(tmp_path)
    for i in range(40):
        w.task('coder', f'bad{i}', w.now - 30 * HOUR + i, passed=False, calls=how != 'no calls')
    assert not [f for f in w.findings(capsys, 'R10') if 'uses more' in f['title']]


def drift(tmp_path, later, extra=0, **kw):
    """One stratum in `coder`: 40 tasks of 3,000 units, then 40 of `later`, then `extra` rejected ones described by kw."""
    w = Profiles(tmp_path, n=0)
    for i in range(80):
        w.task('coder', f's{i}', w.now - 40 * HOUR + i * 600, usage((3000 if i < 40 else later) + i % 5))
    for i in range(extra):
        w.task('coder', f'x{i}', w.now - 10 * HOUR + i, passed=False, **kw)
    return w


def test_r16_reports_a_fall_when_everything_is_known(tmp_path, capsys):
    (f,) = drift(tmp_path, 1000).findings(capsys, 'R16')
    assert f['observation']['direction'] == 'lower'


@pytest.mark.parametrize('kw', [dict(), dict(calls=False)])
def test_r16_does_not_report_a_fall_from_the_tasks_that_reported(kw, tmp_path, capsys):
    """The later half also has rejected tasks of unknown cost: whether use per accepted task fell is not known."""
    fs = drift(tmp_path, 1000, extra=5, **kw).findings(capsys, 'R16')
    assert [f['status'] for f in fs] == ['collect_evidence'] and 'direction' not in fs[0]['observation']


def test_a_failed_auxiliary_call_is_part_of_a_tasks_cost_in_optimise(tmp_path, capsys):
    """Failed auxiliary calls reported nothing: each may have used up to the assumed limit, so the later half is not shown to be cheaper."""
    w = drift(tmp_path, 1000)
    for i in range(40, 80):
        w.leds['coder'].rows.append(('post_auxiliary_call', dict(api_request_id=f'aux{i}', session_id=f's{i}', started_at=w.now - 5 * HOUR + i, ended_at=w.now - 5 * HOUR + i + 1,
                                                                 provider='p', model='m', aux_task='title', error='boom', error_type='Timeout')))
    assert not [f for f in w.findings(capsys, 'R16') if f['observation'].get('direction')]


def test_the_workload_line_of_optimise_keeps_tasks_that_reported_nothing(tmp_path, capsys):
    """40 accepted tasks of 1,000 units on coder; 40 rejected ones reported nothing; 5 more results name session s0 again, whose
    call counts once. 40,000 units over 45 accepted = 888.9, and at least that."""
    w = Profiles(tmp_path, n=0)
    for i in range(40):
        w.task('coder', f's{i}', w.now - 40 * HOUR + i * 600, usage(1000))
        w.task('coder', f'bad{i}', w.now - 40 * HOUR + i * 600 + 9, passed=False)
    w.tasks += [dict(id=f'again{i}', passed=True, session_id='s0', recorded_at=w.now - HOUR) for i in range(5)]
    w.findings(capsys, 'R10')
    v = cli(capsys, 'optimise', '--home', w.home, '--days', 5, '--json')['usage_context']['verified']
    assert v['weighted_per_verified_success'] == 888.9 and v['lower_bound'] is True
    from test_outcome_integrity import text
    assert 'Per verified success: at least 888.9' in text(capsys, 'optimise', '--home', w.home, '--days', 5)


def test_a_task_that_began_before_the_optimise_window_is_not_cut_short(tmp_path, capsys):
    """The later tasks used 3,000 units like the earlier ones, but 2,000 of each were spent before the window opened. Nothing fell."""
    w = drift(tmp_path, 1000)
    for i in range(40, 80):
        w.leds['coder'].ok(f's{i}', w.now - 6 * 24 * HOUR + i, usage(2000))
    assert not [f for f in w.findings(capsys, 'R16') if f['observation'].get('direction')]


# --- the class ---------------------------------------------------------------------------------------------------------

def test_erasing_evidence_never_creates_a_claim_about_a_model(tmp_path, capsys):
    """Blank a usage block or cut a link in random cohorts: no verdict, quality gate or recommendation appears that was not there."""
    rng, seen = random.Random(4), []

    def claims(w, k):
        w.home = tmp_path / k
        w.led = Ledger(w.home)
        w.led.rows = w.rows
        d, b = small(w, capsys)
        r = recommend(w, capsys)
        return dict(verdict=b['verdict'].split(' ')[0] if b['verdict'].startswith(('cheaper', 'more')) else None, meets=b['quality']['meets_target'] == 'meets',
                    below=b['quality']['meets_target'] == 'below', best=d['cheapest_meeting_target'], admissible=d and r['admissible_targets'] != [], recommended=r['recommended'])
    for n in range(12):
        w = Models(tmp_path / f's{n}', n=20, aux=6)
        rate = rng.choice((.75, .97, 1))
        for t in w.tasks:
            t['passed'] = rng.random() < rate
        w.rows = w.led.rows
        was = claims(w, f'{n}-0')
        for step in range(1, 5):
            if rng.random() < .5:
                rng.choice([p for h, p in w.rows if p.get('usage')])['usage'] = None
            else:
                rng.choice(w.tasks).pop('session_id', None)
            now = claims(w, f'{n}-{step}')
            assert all(not now[k] or now[k] == was[k] for k in now), (was, now)
            seen += [(k, bool(was[k]), bool(now[k])) for k in now]
            was = now
    assert {('meets', True, True), ('verdict', True, False), ('recommended', True, False)} <= set(seen)
