"""Tasks, their calls and what may be concluded from them (docs/measurement.md, "Tasks" and "Claims").

Rows go through the real writer into SQLite and reports come from the CLI. Every expected number is worked out by hand from
the synthetic population. Unless a test says otherwise a call is uncached prompt tokens only, so it costs 1 unit per token.
"""
import json
import sqlite3
import time
from contextlib import closing

from test_measurement_integrity import Ledger, cli, usage

from tokenscope.cli import main

HOUR = 3600


def results(path, tasks):
    path.write_text('\n'.join(json.dumps(t) for t in tasks), encoding='utf-8')
    return path


def state(home, sessions, profile='default'):
    """sessions: (id, parent, started_at[, project root])."""
    d = home if profile == 'default' else home / 'profiles' / profile
    d.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(d / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        db.executemany('INSERT INTO sessions VALUES (?,NULL,NULL,?,?,?)', [(s[0], s[3] if len(s) > 3 else None, s[1], s[2]) for s in sessions])


def text(capsys, *args):
    assert main([str(a) for a in args]) == 0
    return capsys.readouterr().out


def line(out, start):
    return next(x for x in out.splitlines() if x.startswith(start))


def cohort(tmp_path, silent=0, missing=0, now=None):
    """10 accepted tasks of 1,000 units, `silent` rejected ones whose call reported no usage, `missing` rejected ones without calls."""
    home, t = tmp_path / 'h', (now or time.time()) - HOUR
    led = Ledger(home)
    for i in range(10):
        led.ok(f'a{i}', t + i, usage(1000))
    for i in range(silent):
        led.ok(f's{i}', t + 100 + i, None)
    led.write()
    tasks = [dict(id=f'a{i}', passed=True, session_id=f'a{i}') for i in range(10)]
    tasks += [dict(id=f's{i}', passed=False, session_id=f's{i}') for i in range(silent)]
    tasks += [dict(id=f'm{i}', passed=False, session_id=f'm{i}') for i in range(missing)]
    return home, results(tmp_path / 'r.jsonl', tasks)


# --- who is counted ----------------------------------------------------------------------------------------------------

def test_tasks_whose_calls_reported_no_usage_make_the_cost_a_lower_bound(tmp_path, capsys):
    """10 accepted at 1,000 and 90 rejected of unknown size: at least 10,000 / 10 per accepted task, and no interval."""
    home, f = cohort(tmp_path, silent=90)
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['weighted_per_success'] == 1000 and d['lower_bound'] is True
    assert d['weighted_per_success_text'].startswith('at least 1,000')
    assert d['weighted_per_success_bounds'] == [1000, None] and d['weighted_per_success_ci95'] is None
    assert d['links'] == dict(session=100, time=0, none=0)
    assert d['weighted_per_attempted_task'] == 100 and d['weighted_per_attempted_task_bounds'] == [100, None]
    assert 'at least 1,000' in line(text(capsys, 'outcomes', '--results', f, '--home', home), 'per accepted task')


def test_tasks_without_calls_are_named_beside_the_number(tmp_path, capsys):
    """The 10 tasks with calls cost 1,000 each; the 90 without could have cost anything, so the group has no upper end."""
    home, f = cohort(tmp_path, missing=90)
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['weighted_per_success'] == 1000 and d['weighted_per_success_bounds'] == [1000, None]
    assert d['weighted_per_success_ci95'] is None and d['links'] == dict(session=10, time=0, none=90)
    assert '90' in d['weighted_per_success_text']
    shown = line(text(capsys, 'outcomes', '--results', f, '--home', home), 'per accepted task')
    assert '1,000' in shown and '10 of 100 tasks' in shown and '90 have no calls' in shown and 'at least 1,000' in shown


def test_an_accepted_task_without_usage_or_calls_still_counts_as_accepted(tmp_path, capsys):
    """2,000 known units. Three accepted tasks have calls, one more has none: at least 2,000 / 4 for the group."""
    home, t = tmp_path / 'h', time.time() - HOUR
    led = Ledger(home)
    led.ok('a', t, usage(1000)), led.ok('b', t + 1, usage(1000)), led.ok('c', t + 2, None)
    led.write()
    f = results(tmp_path / 'r.jsonl', [dict(id=s, passed=True, session_id=s) for s in 'abcd'])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['weighted_per_success'] == round(2000 / 3, 2) and d['weighted_per_success_bounds'] == [500, None]


def test_when_no_call_reported_usage_the_cost_is_unknown_not_zero(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - HOUR
    led = Ledger(home)
    led.ok('a', t, None)
    led.write()
    f = results(tmp_path / 'r.jsonl', [dict(id='a', passed=True, session_id='a')])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['total_weighted'] is None and d['weighted_per_success'] is None and d['weighted_per_success_text'].startswith('unknown')
    assert d['total_weighted_bounds'] == [0, None]


def test_a_missing_cache_split_gives_both_ends(tmp_path, capsys):
    """100,000 prompt tokens without cache counters: 10,000 to 125,000 units, for 2 accepted tasks of 4."""
    home, t = tmp_path / 'h', time.time() - HOUR
    led = Ledger(home)
    led.ok('a', t, dict(prompt_tokens=100_000, input_tokens=100_000, output_tokens=0))
    for s in 'bcd':
        led.ok(s, t + 1, usage(0))
    led.write()
    state(home, [(s, None, t) for s in 'abcd'])
    f = results(tmp_path / 'r.jsonl', [dict(id=s, passed=s in 'ab', session_id=s) for s in 'abcd'])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['total_weighted_bounds'] == [10_000, 125_000] and d['weighted_per_success_bounds'] == [5000, 62_500]
    assert d['weighted_per_attempted_task_bounds'] == [2500, 31_250]


# --- coverage ----------------------------------------------------------------------------------------------------------

def test_a_task_that_began_before_the_record_is_a_lower_bound(tmp_path, capsys):
    """The task ran for 11 hours; the profile's record covers the last one."""
    home, t = tmp_path / 'h', time.time() - 2 * HOUR
    led = Ledger(home)
    led.ok('x', t, usage(1000))
    led.write()
    f = results(tmp_path / 'r.jsonl', [dict(id='w', passed=True, started_at=t - 10 * HOUR, ended_at=t + HOUR)])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    # tied by time only, so the 1,000 units may be another agent's: shown, but never "at least"
    assert d['lower_bound'] is False and d['weighted_per_success_bounds'] == [0, None] and d['partly_recorded_tasks'] == 1
    assert d['weighted_per_success'] == 1000 and 'at least' not in d['weighted_per_success_text']
    state(home, [('x', None, t - 10 * HOUR)])  # the same task tied by session: its call is its own
    f = results(tmp_path / 's.jsonl', [dict(id='w', passed=True, session_id='x')])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['lower_bound'] is True and d['weighted_per_success_text'].startswith('at least 1,000') and d['partly_recorded_tasks'] == 1


def test_coverage_of_a_session_uses_its_recorded_start_and_its_own_profile(tmp_path, capsys):
    """`default` has rows for 20 hours, `coder` for one. A session of `coder` that began 10 hours ago is only partly recorded; one
    that began after coder's first row is whole; when no start is recorded that is said, not guessed."""
    home, now = tmp_path / 'h', time.time()
    a, b = Ledger(home), Ledger(home, 'coder')
    a.ok('other', now - 20 * HOUR, usage(5))
    b.ok('first', now - HOUR, usage(5))
    for s in ('early', 'whole', 'silent'):
        b.ok(s, now - HOUR + 60, usage(1000))
    a.write(), b.write()
    state(home, [('early', None, now - 10 * HOUR), ('whole', None, now - HOUR + 50), ('silent', None, None)], 'coder')

    def one(s):
        return cli(capsys, 'outcomes', '--results', results(tmp_path / 'r.jsonl', [dict(id=s, passed=True, session_id=s)]), '--home', home, '--json')
    d = one('early')
    assert d['lower_bound'] is True and d['weighted_per_success_bounds'] == [1000, None] and d['partly_recorded_tasks'] == 1
    d = one('whole')
    assert d['lower_bound'] is False and d['weighted_per_success_bounds'] == [1000, 1000] and d['start_not_recorded_tasks'] == 0
    d = one('silent')
    assert d['partly_recorded_tasks'] == 0 and d['start_not_recorded_tasks'] == 1


# --- kinds of link -----------------------------------------------------------------------------------------------------

def test_a_link_by_time_is_shown_as_inferred(tmp_path, capsys):
    """The task's own call was 1,000 units. Another agent's 50,000-unit call ran in the same window, and nothing tells them apart."""
    home, t = tmp_path / 'h', time.time() - 2 * HOUR
    a, b = Ledger(home), Ledger(home, 'coder')
    a.ok('old', t - HOUR, usage(1)), b.ok('old2', t - HOUR, usage(1))
    a.ok('mine', t + 10, usage(1000))
    b.ok('theirs', t + 20, usage(50_000))
    a.write(), b.write()
    f = results(tmp_path / 'r.jsonl', [dict(id='w', passed=True, started_at=t, ended_at=t + 60)])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    assert d['weighted_per_success'] == 51_000 and d['links'] == dict(session=0, time=1, none=0)
    lo, hi = d['weighted_per_success_bounds']
    assert lo <= 1000 and hi is None and d['weighted_per_success_ci95'] is None
    out = text(capsys, 'outcomes', '--results', f, '--home', home)
    assert '1 tied by time only' in line(out, 'per accepted task') and '1 by time only' in line(out, 'tasks 1')


# --- baseline ----------------------------------------------------------------------------------------------------------

def compared(tmp_path, capsys, after, n=20):
    """n accepted tasks of 1,000 units, then the same ids again; `after(ledger, i, t)` returns the task's entry."""
    home, t = tmp_path / 'h', time.time() - 5 * HOUR
    led, cur = Ledger(home), []
    led.ok('old', t - 24 * HOUR, usage(1))  # recorded since the day before: no session below began earlier
    for i in range(n):
        led.ok(f'b{i}', t + i, usage(1000))
    for i in range(n):
        cur.append(after(led, i, t + 1000 + i))
    led.write()
    base = results(tmp_path / 'b.jsonl', [dict(id=f't{i}', passed=True, session_id=f'b{i}') for i in range(n)])
    args = ['outcomes', '--results', results(tmp_path / 'c.jsonl', cur), '--baseline', base, '--home', home]
    return cli(capsys, *args, '--json')['baseline'], line(text(capsys, *args), 'vs baseline')


def test_baseline_never_compares_the_survivors(tmp_path, capsys):
    """After the change 2 accepted tasks cost 500 and 18 rejected ones report no usage: at least 500, so no direction."""
    def after(led, i, t):
        led.ok(f'c{i}', t, usage(500) if i < 2 else None)
        return dict(id=f't{i}', passed=i < 2, session_id=f'c{i}')
    d, shown = compared(tmp_path, capsys, after)
    assert d['paired_tasks'] == 20 and d['difference'] is None and d['ci95'] is None and d['direction'] is None
    assert d['difference_bounds'] == [-500, None]
    assert '-500' not in shown.split('(')[0] and 'not established' in shown


def test_baseline_with_lost_links_has_no_direction(tmp_path, capsys):
    def after(led, i, t):
        if i < 2:
            led.ok(f'c{i}', t, usage(500))
        return dict(id=f't{i}', passed=i < 2, session_id=f'c{i}')
    d, _ = compared(tmp_path, capsys, after)
    assert d['paired_tasks'] == 20 and d['difference'] is None and d['direction'] is None and d['ci95'] is None


def test_baseline_states_a_direction_when_everything_is_known(tmp_path, capsys):
    def after(led, i, t):
        led.ok(f'c{i}', t, usage(500 + i))
        return dict(id=f't{i}', passed=True, session_id=f'c{i}')
    d, shown = compared(tmp_path, capsys, after)
    assert d['difference'] == -490.5 and d['direction'] == 'lower' and d['ci95'][1] < 0 and 'lower' in shown


def test_baseline_links_by_time_support_no_direction(tmp_path, capsys):
    def after(led, i, t):
        led.ok(f'c{i}', t, usage(500))
        return dict(id=f't{i}', passed=True, started_at=t - .2, ended_at=t + .2)
    d, _ = compared(tmp_path, capsys, after)
    assert d['difference'] == -500 and d['direction'] is None and d['ci95'] is None


def test_baseline_from_a_source_that_hides_failures_has_no_direction(tmp_path, capsys):
    """Transcripts never show failed calls: fewer units there may only mean fewer calls seen."""
    from tokenscope import sdk

    def seen(i, t):
        sdk.record(dict(agent='claude-code', event_id=f'cc-{i}', outcome='success', started_at=t, session_id=f'c{i}', model='m',
                        input_tokens=500, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0), tmp_path / 'h')
    seen('old', time.time() - 29 * HOUR)  # claude-code has its own record: it too began the day before

    def after(led, i, t):
        seen(i, t)
        return dict(id=f't{i}', passed=True, session_id=f'c{i}')
    d, _ = compared(tmp_path, capsys, after)
    assert d['difference'] == -500 and d['direction'] is None


def late_record(tmp_path, capsys, first_call, starts=None):
    """20 tasks before and after, all really 3 calls of 1,000 units, a minute apart. `coder`, which ran the later ones, was first
    recorded at t: of its tasks only the calls from then on are in the ledger. first_call(i): when task i began, from t."""
    home, t = tmp_path / 'h', time.time() - 5 * HOUR
    a, b = Ledger(home), Ledger(home, 'coder')
    for i in range(20):
        for k in range(3):
            a.ok(f'b{i}', t - 20 * HOUR + 200 * i + 60 * k, usage(1000))
    for i in range(20):
        for k in range(3):
            if first_call(i) + 60 * k >= 0:
                b.ok(f'c{i}', t + first_call(i) + 60 * k, usage(1000))
    a.write(), b.write()
    if starts:
        state(home, [(f'c{i}', None, t + first_call(i)) for i in range(20)], 'coder')
    sets = [results(tmp_path / f'{s}.jsonl', [dict(id=f't{i}', passed=True, session_id=f'{s}{i}') for i in range(20)]) for s in 'cb']
    args = ['outcomes', '--results', sets[0], '--baseline', sets[1], '--home', home]
    return cli(capsys, *args, '--json'), text(capsys, *args)


def test_sessions_that_may_have_begun_before_the_record_cannot_look_cheap(tmp_path, capsys):
    """Every later task began 70 to 109 seconds before the record did, so its first two calls are missing: 1,000 of 3,000 units."""
    d, out = late_record(tmp_path, capsys, lambda i: -70 - 2 * i if i else -10)  # task 0 lost one call and shows the pause
    assert d['baseline']['direction'] is None and d['maybe_started_before_record_tasks'] == 20
    assert d['weighted_per_success_bounds'][1] is None and d['weighted_per_success_ci95'] is None
    assert 'may have begun before' in out


def test_sessions_that_begin_long_after_the_record_did_can_be_compared(tmp_path, capsys):
    """The same tasks, one after another from an hour after coder's first row: only the task that holds that row is in doubt."""
    d, _ = late_record(tmp_path, capsys, lambda i: HOUR * bool(i) + 200 * i)
    assert d['start_not_recorded_tasks'] == 20 and d['maybe_started_before_record_tasks'] == 1


def test_a_recorded_start_settles_it(tmp_path, capsys):
    d, _ = late_record(tmp_path, capsys, lambda i: 200 * i + 1, starts=True)
    assert d['maybe_started_before_record_tasks'] == 0 and d['weighted_per_success_bounds'] == [3000, 3000]


# --- order of the report and conservation ------------------------------------------------------------------------------

def test_the_report_goes_from_the_total_to_the_single_attempt(tmp_path, capsys):
    """Task a: 1,000 answered + a failed attempt that reported nothing + a 500-unit auxiliary call. Task b (rejected): 1,500.
    At least 3,000 units, 2 tasks, 1 accepted, 3 answers, 4 attempts. A call of 700 without a session, made long before, belongs to no task."""
    home, t = tmp_path / 'h', time.time() - HOUR
    led = Ledger(home)
    led.ok('a', t, usage(1000)), led.fail('a', t + 1), led.ok('b', t + 2, usage(1500)), led.ok(None, t - 3 * HOUR, usage(700))
    led.rows.append(('post_auxiliary_call', dict(api_request_id='x', session_id='a', started_at=t + 4, ended_at=t + 5, provider='p',
                                                 model='m', aux_task='title', usage=usage(500))))
    led.write()
    state(home, [('a', None, t), ('b', None, t + 2)])
    f = results(tmp_path / 'r.jsonl', [dict(id='a', passed=True, session_id='a'), dict(id='b', passed=False, session_id='b')])
    d = cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')
    order = ['total_weighted', 'weighted_per_success', 'weighted_per_attempted_task', 'pass_rate', 'weighted_per_answered_response', 'weighted_per_attempt']
    assert [k for k in d if k in order] == order
    assert [d[k] for k in order] == [3000, 3000, 1500, .5, 1000, 750]
    assert [d[f'{k}_bounds'] for k in order if k != 'pass_rate'] == [[3000, None], [3000, None], [1500, None], [1000, None], [750, None]]
    assert d['diagnostic'] == ['weighted_per_answered_response', 'weighted_per_attempt'] and len(d['not_recorded']) == 2
    use = d['use']
    assert (use['total']['weighted'], use['tied']['weighted'], use['not_tied']['weighted']) == (3700, 3000, 700)
    assert (use['total']['calls'], use['tied']['calls'], use['not_tied']['calls']) == (5, 4, 1)
    out = text(capsys, 'outcomes', '--results', f, '--home', home)
    at = [out.index(x) for x in ('\ntotal', '\nper accepted task', '\nper attempted task', '\naccepted 1 of 2', 'per answered response', 'per attempt ')]
    assert at == sorted(at) and 'diagnostic' in line(out, 'per call') and 'not recorded' in out and 'tied to no task 700' in out


def test_use_in_a_period_leaves_out_earlier_calls(tmp_path, capsys):
    home, now = tmp_path / 'h', time.time()
    led = Ledger(home)
    led.ok('a', now - 72 * HOUR, usage(100)), led.ok('a', now - HOUR, usage(10)), led.ok('z', now - HOUR, usage(7))
    led.write()
    store = home / 'tokenscope' / 'outcomes.jsonl'
    store.write_text(json.dumps(dict(id='a', passed=True, session_id='a', recorded_at=now)) + '\n', encoding='utf-8')
    d = cli(capsys, 'outcomes', '--since', 1, '--home', home, '--json')
    assert d['total_weighted'] == 110  # the task cost what it cost, whenever that was
    assert (d['use']['total']['weighted'], d['use']['tied']['weighted'], d['use']['not_tied']['weighted']) == (17, 10, 7)
