"""Experiments may only claim a direction that the missing numbers could not overturn (docs/measurement.md).

Rows go through the real writer and the verdict comes from the CLI. Expected numbers are worked out by hand: a call of N
uncached prompt tokens and no output costs N units.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_experiment import in_projects
from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope import compress, outcomes, sdk
from tokenscope import experiment as ex
from tokenscope.cli import main


class Lab:
    """One experiment that started two days ago, so it compares two days with the two days before."""

    def __init__(self, tmp_path, profiles=('default',), stopped=None):
        self.home, self.store, self.start = tmp_path / 'h', tmp_path / 'x.json', time.time() - 2 * DAY
        self.led, self.others = Ledger(self.home), {}
        self.profiles, self.stopped = list(profiles), stopped

    def at(self, side, i, k=0):
        """Time of call k of session i: sessions are 10 minutes apart, their calls 10 seconds."""
        return self.start + (3600 if side == 'a' else -DAY) + 600 * i + 10 * k

    def sessions(self, side, n, cost, led=None, tag=''):
        for i in range(n):
            (led or self.led).ok(f'{tag}{side}{i}', self.at(side, i), None if cost is None else usage(cost))

    def aux(self, sid, t, cost, task='title', led=None):
        led = led or self.led
        led.n += 1
        led.rows.append(('post_auxiliary_call', dict(api_request_id=f'x{led.n}', session_id=sid, started_at=t, ended_at=t + 1, provider='p',
                                                     model='m', aux_task=task, usage=None if cost is None else usage(cost))))

    def control(self, name='coder'):
        return self.others.setdefault(name, Ledger(self.home, name))

    def report(self, capsys, *extra):
        self.led.write()
        for led in self.others.values():
            led.write()
        return self.read(capsys, *extra)

    def record_projects(self):
        """state.db with the folder of every session of a Hermes ledger, one for all, and nothing else about them."""
        for led in (self.led, *self.others.values()):
            if led.path.exists():
                with closing(sqlite3.connect(led.path)) as db:
                    ids = db.execute('SELECT DISTINCT session_id FROM requests WHERE session_id IS NOT NULL').fetchall()
                with closing(sqlite3.connect(led.path.parent.parent / 'state.db')) as db, db:
                    db.execute('CREATE TABLE IF NOT EXISTS sessions (id PRIMARY KEY, model, cwd, git_repo_root, parent_session_id)')
                    db.executemany("INSERT OR IGNORE INTO sessions (id, cwd) VALUES (?, '/w/alpha')", ids)

    def read(self, capsys, *extra):
        self.record_projects()
        self.store.write_text(json.dumps({'experiments': [dict(
            name='e', lever='target_ratio', expected=None, profiles=self.profiles, note='', started_at=self.start, created_at=self.start,
            stopped_at=self.stopped, decision=dict(at=self.stopped or time.time(), set_at=self.start, moved=[]), config_at_start={p: {} for p in self.profiles})]}), encoding='utf-8')
        return cli(capsys, 'experiment', '--store', self.store, '--home', self.home, 'report', 'e', '--json', *extra)

    def sql(self, statement, *args):
        with sqlite3.connect(self.led.path) as db:
            return db.execute(statement, args).rowcount


def verdict(r):
    return r['vs_same_length']['verdict']


def improved(r):
    return verdict(r).startswith('improved')


# ---- 1: the limit for a failed call ------------------------------------------------------------------------------------

@pytest.mark.parametrize('failed', [usage(1500), None])
def test_hiding_a_large_failed_call_does_not_create_a_saving(tmp_path, capsys, failed):
    """130 per answer before; after, 30 x 100 + 1,500 = 150 per answer. Hidden, that call may still have used 1,500."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 130), lab.sessions('a', 30, 100)
    lab.led.fail('a0', lab.at('a', 0, 1), usage=failed)
    r = lab.report(capsys)
    assert not improved(r) and r['after']['failed_calls'] == 1


@pytest.mark.parametrize('context, saved', [(None, False), (8000, True)])
def test_a_recorded_context_size_bounds_a_failed_call(tmp_path, capsys, context, saved):
    """100,000 -> 10,000 per call and one failed call. It used at most 1,570,000 units, or 8,000 x 1.25 + 320,000 = 330,000
    with a recorded 8,000-token context. Drawn three times, that is 167,000 or 43,000 per answer: above or below 100,000."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 100_000), lab.sessions('a', 30, 10_000)
    lab.led.fail('a0', lab.at('a', 0, 1))
    if context:
        (lab.home / 'tokenscope').mkdir(parents=True)
        (lab.home / 'tokenscope' / 'limits.json').write_text(json.dumps(dict(context_windows=dict(m=context))), encoding='utf-8')
    r = lab.report(capsys)
    assert improved(r) == saved
    # 100,000 x 30 answers - 300,000 already used: the one failed call would have to have used 2,700,000
    assert r['vs_same_length']['break_even_per_failed_call'] == 2_700_000


# ---- 2 and 3: calls without a session id ---------------------------------------------------------------------------------

@pytest.mark.parametrize('lost', [False, True])
def test_calls_that_lost_their_session_keep_cost_and_count(tmp_path, capsys, lost):
    """100 per answer before; 85 + 15 auxiliary after: no change, whichever calls say which session they belong to."""
    lab = Lab(tmp_path)
    lab.sessions('b', 60, 100), lab.sessions('a', 60, 85)
    for i in range(60):
        lab.aux(f'a{i}', lab.at('a', i, 1), 15)
    if lost:
        for _, payload in lab.led.rows[:30]:
            payload['session_id'] = None
    r = lab.report(capsys)
    assert not improved(r)
    b = r['before']
    assert (b['calls'], b['answered_calls'], b['consumed_per_answered_call_at_least'], b['wu_per_call']) == (60, 60, 100, 100)
    assert b['calls_without_session'] == (30 if lost else 0) and b['sessions'] == (30 if lost else 60)


def test_one_call_without_a_session_is_a_unit_that_can_be_absent(tmp_path, capsys):
    """Per answer 100 -> 85 + 20 auxiliary = 105, which is dearer, plus a single auxiliary call of 30,000 before that has
    no session. The whole fall from 1,100 to 105 rests on that call: a third of the resamples do not contain it."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 100), lab.sessions('a', 30, 85)
    for i in range(30):
        lab.aux(f'a{i}', lab.at('a', i, 1), 20)
    lab.aux(None, lab.at('b', 0, 1), 30_000)
    r = lab.report(capsys)
    assert r['before']['consumed_per_answered_call_at_least'] == 1100 and not improved(r)


def test_calls_without_a_session_do_not_make_enough_sessions(tmp_path, capsys):
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 1000), lab.sessions('a', 30, 100)
    for _, payload in lab.led.rows[30:]:
        payload['session_id'] = None
    r = lab.report(capsys)
    assert verdict(r) == 'too little data' and '30 calls without a session id' in r['vs_same_length']['note']


# ---- 4 and 5: what is an answer ------------------------------------------------------------------------------------------

@pytest.mark.parametrize('outcome', ['failed', '', 'stream_handoff'])
def test_only_answers_are_counted_as_answers(tmp_path, capsys, outcome):
    """130 per answer before; after, 30 answers of 100 and 30 calls of 100 that were not (known to be) answered: 200."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 130), lab.sessions('a', 30, 100)
    for i in range(30):
        lab.led.fail(f'a{i}', lab.at('a', i, 1), usage=usage(100))
    lab.report(capsys)
    assert lab.sql("UPDATE requests SET outcome = ? WHERE outcome = 'failed'", outcome) == 30
    r = lab.read(capsys)
    assert not improved(r) and r['after']['answered_calls'] == 30
    assert r['after']['outcome_unknown_calls'] == (30 if outcome == '' else 0)


def test_losing_outcomes_before_the_change_does_not_make_answers_look_dearer(tmp_path, capsys):
    """100 per answer on both sides. Without the outcome of half of the earlier calls, 60 x 100 / 30 would read as 200."""
    lab = Lab(tmp_path)
    lab.sessions('b', 60, 100), lab.sessions('a', 60, 85)
    for i in range(60):
        lab.aux(f'a{i}', lab.at('a', i, 1), 15)
    assert not improved(lab.report(capsys))
    assert lab.sql("UPDATE requests SET outcome = '' WHERE session_id IN (" + ','.join(f"'b{i}'" for i in range(30)) + ')') == 30
    assert not improved(lab.read(capsys))


# ---- 6: counts that depend on a counter -----------------------------------------------------------------------------------

def test_counts_over_a_limit_are_unknown_when_nothing_was_reported(tmp_path, capsys):
    lab = Lab(tmp_path)
    for i in range(30):
        for k in (0, 720):  # two hours apart: an idle gap
            lab.led.ok(f'b{i}', lab.at('b', i, k), usage(200_000, 0, 50_000 if k and i < 10 else 0))
            lab.led.ok(f'a{i}', lab.at('a', i, k), None)
    lab.led.ok('b99', lab.at('b', 99), None)
    r = lab.report(capsys)
    pick = lambda m: [m[k] for k in ('sessions_over_cap', 'sessions_over_cap_unknown', 'idle_rebuilds', 'idle_rebuilds_unknown', 'idle_rebuild_tokens')]
    assert pick(r['before']) == [30, 1, 10, 0, 500_000]
    assert pick(r['after']) == [None, 30, None, 30, None]
    assert verdict(r) == 'inconclusive (some usage unknown)' and r['vs_same_length']['rel'] is None
    assert main(['experiment', '--store', str(lab.store), '--home', str(lab.home), 'report', 'e']) == 0
    assert 'at least 30' in capsys.readouterr().out


# ---- 7: compression ------------------------------------------------------------------------------------------------------

def compressed(lab, side, n, cost, later='kept', led=None):
    """n sessions: a call, a compression, then a later call that kept the cache, lost it or reported nothing, or no call."""
    led = led or lab.led
    lab.sessions(side, n, cost, led)
    for i in range(n):
        lab.aux(f'{side}{i}', lab.at(side, i, 1), 0, 'compression', led)
        state = later(i) if callable(later) else later
        if state:
            led.ok(f'{side}{i}', lab.at(side, i, 2), dict(kept=usage(cost, cost // 2), rebuilt=usage(cost), silent=None)[state])


def test_compressions_without_a_later_call_do_not_show_that_the_cache_survived(tmp_path, capsys):
    lab = Lab(tmp_path)
    compressed(lab, 'b', 30, 1000), compressed(lab, 'a', 30, 100, later=None)
    r = lab.report(capsys)
    assert verdict(r) == 'improved (rebuild not assessed)' and '30 compressions' in r['vs_same_length']['note']
    assert r['verdict'] == 'improved per recorded call (rebuild not assessed; quality not checked)'
    assert r['after']['compression_unobserved'] == 30 and r['before']['compression_unobserved'] == 0


@pytest.mark.parametrize('silent, saved', [(3, True), (7, False)])
def test_unreported_rebuilds_count_against_the_change(tmp_path, capsys, silent, saved):
    """5 of 30 rebuilt before: 17%. After, none did, but `silent` of 30 did not report cache reads: at worst 10% or 23%. Those
    calls did report input and output, so their cost has an upper end (125) and does not decide the verdict."""
    lab = Lab(tmp_path)
    compressed(lab, 'b', 30, 1000, later=lambda i: 'rebuilt' if i < 5 else 'kept')
    lab.sessions('a', 30, 100)
    for i in range(30):
        lab.aux(f'a{i}', lab.at('a', i, 1), 0, 'compression')
        lab.led.ok(f'a{i}', lab.at('a', i, 2), dict(input_tokens=100, prompt_tokens=100, output_tokens=0) if i < silent else usage(100, 50))
    r = lab.report(capsys)
    assert r['after']['compression_unreported'] == silent and improved(r) == saved


@pytest.mark.parametrize('lost', [False, True])
def test_losing_the_outcome_of_a_rebuilt_call_does_not_hide_the_rebuild(tmp_path, capsys, lost):
    """No rebuild in 30 before, 5 in 30 after. The later calls that rebuilt may have been the answers, recorded or not."""
    lab = Lab(tmp_path)
    compressed(lab, 'b', 30, 1000), compressed(lab, 'a', 30, 100, later=lambda i: 'rebuilt' if i < 5 else 'kept')
    r = lab.report(capsys)
    assert r['after']['compression_rebuild_share'] == 0.167 and not improved(r)  # 5 / 30
    if lost:
        assert [lab.sql("UPDATE requests SET outcome = '' WHERE session_id = ? AND started_at > ?", f'a{i}', lab.at('a', i, 2) - 1)
                for i in range(5)] == [1] * 5
        r = lab.read(capsys)
        assert r['after']['compression_unreported'] == 5 and not improved(r) and 'rebuild' in r['vs_same_length']['note']


def test_the_call_after_a_compression_may_lie_after_the_window(tmp_path, capsys):
    lab = Lab(tmp_path)
    lab.stopped = lab.start + DAY
    compressed(lab, 'b', 30, 1000), compressed(lab, 'a', 30, 100, later=None)
    for i in range(30):
        lab.led.ok(f'a{i}', lab.stopped + 60 * i, usage(100, 50))
    r = lab.report(capsys)
    assert r['after']['compression_rebuild_share'] == 0 and verdict(r) == 'improved'


def test_a_failed_call_after_a_compression_never_leaves_the_count_when_it_loses_its_usage():
    """The only later call failed and read nothing from cache. It got no answer, so it shows nothing either way."""
    row = lambda t, kind='main', **kw: dict(dict(profile='p', session_id='s', kind=kind, outcome='success', started_at=t, ended_at=t, aux_task=None,
                                                 input_tokens=100, cached_input_tokens=0, cache_write_tokens=0, output_tokens=0), **kw)
    first = [row(1), row(2, 'auxiliary', aux_task='compression')]
    for seen in (dict(), dict(input_tokens=None, cached_input_tokens=None)):
        (e,) = compress.events([*first, row(3, outcome='failed', **seen)])
        assert (e['after'], e['rebuild'], e['unreported']) == (None, None, False)
    kept = row(4, cached_input_tokens=90)
    (known,), (hidden,) = (compress.events([*first, row(3, outcome='failed', **s), kept]) for s in (dict(), dict(cached_input_tokens=None)))
    assert known['rebuild'] is True and (hidden['rebuild'], hidden['unreported']) == (None, True)


# ---- 8: the control ------------------------------------------------------------------------------------------------------

def with_control(tmp_path, capsys, before, after, n=30, **hide):
    """The profile falls from 1,000 to 500 per call; the control goes from `before` to `after`, with some usage hidden."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 1000), lab.sessions('a', 30, 500)
    led = lab.control()
    for side, cost in (('b', before), ('a', after)):
        lab.sessions(side, n, cost, led)
    for i, (_, payload) in enumerate(led.rows):
        if i % n < hide.get('b' if i < n else 'a', 0):
            payload['usage'] = None
    return verdict(lab.report(capsys))


@pytest.mark.parametrize('hide', [dict(), dict(a=1), dict(b=1), dict(a=5), dict(b=5), dict(a=30), dict(b=30), dict(a=30, b=30)])
def test_hiding_usage_of_a_control_that_fell_too_never_clears_the_result(tmp_path, capsys, hide):
    v = with_control(tmp_path, capsys, 1000, 500, **hide)
    assert v == ('inconclusive (control may have moved similarly)' if hide else 'inconclusive (control moved similarly)')


@pytest.mark.parametrize('n, hide', [(30, dict(a=30)), (30, dict(a=1)), (5, dict())])
def test_a_control_that_cannot_be_checked_never_leaves_a_plain_improvement(tmp_path, capsys, n, hide):
    assert with_control(tmp_path, capsys, 1000, 1000, n=n, **hide) != 'improved'


def test_a_steady_control_clears_the_result(tmp_path, capsys):
    assert with_control(tmp_path, capsys, 1000, 1000) == 'improved'


def test_a_control_whose_compressions_show_nothing_is_not_a_check(tmp_path, capsys):
    lab = Lab(tmp_path)
    compressed(lab, 'b', 30, 1000), compressed(lab, 'a', 30, 100)
    compressed(lab, 'b', 30, 1000, led=lab.control()), compressed(lab, 'a', 30, 1000, later=None, led=lab.control())
    assert verdict(lab.report(capsys)) == 'improved (control not checked)'


# ---- 11: cost per accepted task --------------------------------------------------------------------------------------------

def with_tasks(tmp_path, capsys, unlink=(), late=0):
    """30 tasks a side, all accepted: 1,000 units each before and 500 after. `unlink`: tasks whose session has no calls."""
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 1000), lab.sessions('a', 30, 500)
    lines = [dict(id=f'{s}{i}', passed=True, session_id='gone' if f'{s}{i}' in unlink else f'{s}{i}') for s in 'ba' for i in range(30)]
    results = tmp_path / 'r.jsonl'
    results.write_text('\n'.join(map(json.dumps, lines)), encoding='utf-8')
    return lab.report(capsys, '--results', results)


def test_a_fall_in_cost_per_accepted_task_needs_every_task(tmp_path, capsys):
    r = with_tasks(tmp_path, capsys)
    cost = r['quality']['cost_per_accepted']
    assert (r['verdict'], cost['result'], cost['diff'], cost['interval']) == ('improved', 'fell', -500, [-500, -500])


def test_tasks_without_calls_block_the_claim_and_are_named(tmp_path, capsys):
    """Five later tasks lost their calls. 25 x 500 is known; 30 accepted tasks at the earlier 1,000 allow 30,000 in all, so
    the five would have to have used less than (30,000 - 12,500) / 5 = 3,500 each."""
    r = with_tasks(tmp_path, capsys, unlink=[f'a{i}' for i in range(5)])
    cost = r['quality']['cost_per_accepted']
    assert r['verdict'].startswith('improved per recorded call') and cost['result'] == 'unclear'
    assert cost['tasks_without_calls'] == 5 and cost['break_even_per_unjoined_task'] == 3500
    assert '5 tasks' in cost['reason'] and '3,500' in cost['reason'] and cost['reason'] in ex.render(r)


def test_losing_the_link_of_rejected_tasks_does_not_hold_quality(tmp_path, capsys):
    """30/30 accepted before, 24/30 after: the pass rate is not held. Without the six rejected tasks it would be 24/24."""
    for unlink in (False, True):
        lab = Lab(tmp_path / str(unlink))
        lab.sessions('b', 30, 1000), lab.sessions('a', 30, 500)
        lines = [dict(id=f'{s}{i}', passed=s == 'b' or i >= 6, session_id='gone' if unlink and s == 'a' and i < 6 else f'{s}{i}')
                 for s in 'ba' for i in range(30)]
        results = tmp_path / f'{unlink}.jsonl'
        results.write_text('\n'.join(map(json.dumps, lines)), encoding='utf-8')
        assert lab.report(capsys, '--results', results)['quality']['status'] != 'held'


def test_a_task_recorded_before_both_windows_does_not_block(tmp_path, capsys):
    lab = Lab(tmp_path)
    lab.sessions('b', 30, 1000), lab.sessions('a', 30, 500)
    lines = [dict(id=f'{s}{i}', passed=True, session_id=f'{s}{i}') for s in 'ba' for i in range(30)]
    lines.append(dict(id='old', passed=False, session_id='expired', recorded_at=lab.start - 3 * DAY))
    results = tmp_path / 'r.jsonl'
    results.write_text('\n'.join(map(json.dumps, lines)), encoding='utf-8')
    assert lab.report(capsys, '--results', results)['verdict'] == 'improved'


# ---- 12: unequal recording -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('after_source', ['otlp-', 'cc-'])
def test_failures_that_the_later_source_cannot_record_are_not_a_saving(tmp_path, capsys, after_source):
    """Claude Code's OTLP export records failed calls; its transcripts never do. The after side is 85 per answer either way."""
    agent = 'agent:claude-code'
    lab = Lab(tmp_path, [agent])
    event = lambda source, side, i, cost, k=0, outcome='success': dict(
        agent='claude-code', event_id=f'{source}{side}{i}-{k}', outcome=outcome, started_at=lab.at(side, i, k), ended_at=lab.at(side, i, k) + 1,
        session_id=f'{side}{i}', model='m', input_tokens=cost, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0)
    events = [event('otlp-', 'b', i, 100, k, 'failure' if k else 'success') for i in range(30) for k in (0, 1)]
    events += [event(after_source, 'a', i, 85) for i in range(30)]
    assert sdk.record_many(events, lab.home) == (90, [])
    r = lab.read(capsys)
    if after_source == 'otlp-':
        assert verdict(r) == 'improved (projects not known)'  # neither an SDK nor an OTLP record names a folder
    else:
        assert verdict(r) == 'inconclusive (periods recorded differently)' and 'failed calls' in r['vs_same_length']['note']
        assert (r['before']['transcript_calls'], r['after']['transcript_calls']) == (0, 30)


def test_a_profile_that_only_exists_after_the_change_is_not_a_saving(tmp_path, capsys):
    """default stays at 1,000 per call. A second profile starts recording cheap calls after the change."""
    lab = Lab(tmp_path, ['default', 'coder'])
    lab.sessions('b', 30, 1000), lab.sessions('a', 30, 1000)
    lab.sessions('a', 60, 100, lab.control(), 'c')
    r = lab.report(capsys)
    assert verdict(r) == 'inconclusive (periods recorded differently)' and 'coder' in r['vs_same_length']['note']


# ---- the class: removing evidence never strengthens a verdict --------------------------------------------------------------

BLANK = dict.fromkeys(('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens'))


def strength(v):
    """(how strongly it says better, how strongly it says worse). 'rejected' says both: cheaper calls, a worse result."""
    if v.startswith('rejected'):
        return 1, 1
    better = 3 if v == 'improved' else 1 if v.startswith('improved per recorded call') else 2 if v.startswith('improved') else 0
    return better, int(v.startswith('worse') or '(quality regressed)' in v)


# the change in the random populations: whole days after 1970, as Windows cannot turn a time before it into a date
CHANGE = 20_000 * DAY


def population(rng):
    """Rows of a profile and sometimes a control, before and after CHANGE, and sometimes one task per session."""
    rows, tasks = [], []

    def call(profile, sid, t, cost, kind='main', outcome='success', aux=None, read=0):
        rows.append(dict(event_id=f'e{len(rows)}', profile=profile, session_id=sid, kind=kind, outcome=outcome, aux_task=aux, model='m', started_at=t,
                         ended_at=t + 1, input_tokens=cost, output_tokens=0, cached_input_tokens=read, cache_write_tokens=0))
    size = rng.choice((100_000, 3_000_000))  # with large calls, one failed call of unknown size does not decide every comparison
    level = rng.choice((.3, .5, .75, 1, 1.5, 2.5))
    noisy, extra = rng.choice((0, .03, .03, .3)), rng.random() < .3
    squeezed, tasked = rng.random() < .4, rng.random() < .6
    for profile, change in (('p', level), *([('c', rng.choice((1, 1, level)))] if rng.random() < .4 else [])):
        for side, factor in (('b', 1), ('a', change)):
            for i in range(12):
                sid, t = f'{profile}{side}{i}', CHANGE + (-3 if side == 'b' else 0) * DAY + (i % 3) * DAY + 3600 + 60 * i
                cost = lambda: round(size * factor * rng.uniform(.8, 1.2))  # noqa: B023
                for k in range(rng.randint(1, 2)):
                    call(profile, sid, t + k, cost())
                if rng.random() < noisy:  # a failed call stays inside the limit that claims assume: 1,000,000 prompt tokens
                    call(profile, sid, t + 3, rng.choice((min(cost(), 1_000_000), 1_000_000)), outcome=rng.choice(('failed', 'failed', 'stream_handoff')))
                if extra and rng.random() < .5:
                    call(profile, rng.choice((sid, None)), t + 4, min(cost() // 4, 1_000_000), 'auxiliary', rng.choice(('success', 'success', 'failed')))
                if squeezed and rng.random() < .7:
                    call(profile, sid, t + 5, 1000, 'auxiliary', aux='compression')
                    if rng.random() < .8:
                        c = cost()
                        call(profile, sid, t + 6, c, read=0 if rng.random() < .2 else c // 5)
                if tasked and profile == 'p':
                    tasks.append(dict(outcomes._task(sid, rng.random() < rng.choice((.9, .9, .3)), sid), recorded_at=None))
    return rows, tasks or None


def test_removing_evidence_never_strengthens_a_verdict(monkeypatch, tmp_path):
    monkeypatch.setattr(ex, 'BOOT', 60)
    exp = dict(name='e', lever='x', expected=None, profiles=['p'], started_at=CHANGE, created_at=CHANGE, stopped_at=CHANGE + 3 * DAY,
               decision=dict(at=CHANGE + 3 * DAY, set_at=CHANGE, moved=[]), config_at_start={})
    judge = lambda rows, tasks: (lambda r: (r['vs_same_length']['verdict'], r['verdict']))(  # noqa: E731
        ex.report(exp, rows, in_projects(rows), {}, tmp_path, now=CHANGE + 4 * DAY, tasks=tasks))
    rng, seen, changed = random.Random(5), [], 0
    for n in range(150):
        rows, tasks = population(rng)
        full = judge(rows, tasks)
        seen += full
        for _ in range(4):
            less_rows, less_tasks = list(rows), tasks
            if tasks and rng.random() < .3:
                k = rng.randrange(len(tasks))
                less_tasks = [dict(t, session_id=None) if i == k else t for i, t in enumerate(tasks)]
            else:  # mostly one of the rows a verdict is likely to rest on: not an answer, the control, a call after a compression
                telling = [k for k, r in enumerate(rows) if r['outcome'] != 'success' or r['profile'] == 'c' or r['started_at'] % 60 == 6]
                k = rng.choice(telling) if telling and rng.random() < .7 else rng.randrange(len(rows))
                less_rows[k] = dict(rows[k], **(BLANK if rng.random() < .6 else {rng.choice(list(BLANK)): None}))
            less = judge(less_rows, less_tasks)
            changed += less != full
            for a, b in zip(full, less, strict=True):
                assert all(x >= y for x, y in zip(strength(a), strength(b), strict=True)), f'population {n}: {a!r} became {b!r}'
    count = lambda start: sum(v.startswith(start) for v in seen)
    assert count('improved') >= 30 and seen.count('improved') >= 10 and count('worse') >= 30 and changed >= 30  # otherwise nothing was tested
