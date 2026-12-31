"""#273: an outcome can say whose session it means, when several profiles use the same session id."""
import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest
from test_json_schemas import SCHEMAS, check

from tokenscope import mcpserver, optimise, outcomes, sdk, sources
from tokenscope.cli import main
from tokenscope.core import record

NOW = time.time() - 7200
OF = {'default': 100, 'work': 1000, 'home': 10}  # units of each call of a profile
NO_LEDGER, NO_SESSION = 'the profile it names has no calls in the ledger', 'the profile it names has no calls of this session id'


def call(home, n, profile, sid, at=0):
    size = OF.get(profile, 50)
    folder = home if profile == 'default' else home / 'profiles' / profile
    assert record(folder / 'tokenscope' / 'ledger.sqlite3', 'post_api_request', {
        'api_request_id': f'r{n}', 'session_id': sid, 'started_at': NOW + at, 'ended_at': NOW + at + 1, 'provider': 'p', 'model': 'm',
        'usage': dict(input_tokens=size, prompt_tokens=size, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)})


def state(home, profile, *sessions):
    """sessions: (id, parent, start)"""
    folder = home if profile == 'default' else home / 'profiles' / profile
    folder.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(folder / 'state.db') as c:
        c.execute('CREATE TABLE IF NOT EXISTS sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        c.executemany('INSERT INTO sessions VALUES (?, NULL, NULL, NULL, ?, ?)', [(i, p, NOW + t) for i, p, t in sessions])


@pytest.fixture
def home(tmp_path):
    """Both 'default' and 'work' have a session s that delegated a child c, and one session of their own."""
    h = tmp_path / 'h'
    for n, p in enumerate(('default', 'work')):
        for i, (sid, at) in enumerate((('first', -100), ('s', 10), ('s', 20), ('c', 30), (f'own-{p}', 40))):
            call(h, 10 * n + i, p, sid, at)
        state(h, p, ('first', None, -100), ('s', None, 10), ('c', 's', 30), (f'own-{p}', None, 40))
    return h


def write(tmp_path, *tasks):
    path = tmp_path / 'r.jsonl'
    path.write_text(''.join(json.dumps({'passed': True, **t}) + '\n' for t in tasks), encoding='utf-8')
    return path


def report(capsys, home, *args):
    args = ['outcomes', '--home', str(home), *map(str, args)]
    assert main([*args, '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert check(SCHEMAS / 'outcomes.json', d) == []
    assert main(args) == 0
    return d, capsys.readouterr().out


def one(capsys, home, tmp_path, **task):
    return report(capsys, home, '--results', write(tmp_path, dict(id='t', **task)))[0]


def outcome(capsys, command, home, *args):
    code = main(['outcome', command, '--home', str(home), *map(str, args)])
    return code, capsys.readouterr()


def test_two_profiles_that_share_an_id_each_join_their_own_calls(home, tmp_path, capsys):
    tasks = [dict(id='a', session_id='s', profile='default'), dict(id='b', session_id='s', profile='work')]
    for t, total in zip(tasks, (300, 3000)):  # two calls and the delegated child's
        d, _ = report(capsys, home, '--results', write(tmp_path, t))
        assert (d['total_weighted'], d['total_weighted_bounds'], d['lower_bound'], d['unjoined']) == (total, [total, total], False, 0)
        assert d['partly_recorded_tasks'] == d['start_not_recorded_tasks'] == 0
    d, _ = report(capsys, home, '--results', write(tmp_path, *tasks), '--group-by', 'profile')
    assert (d['total_weighted_bounds'], d['overlapping_tasks'], d['joined']) == ([3300, 3300], 0, 2)
    assert {g['group']: g['total_weighted'] for g in d['group_by']['groups']} == {'default': 300, 'work': 3000}
    assert d['use']['tied']['weighted'] == 3300 and d['use']['tied']['weighted_bounds'] == [3300, 3300]
    assert one(capsys, home, tmp_path, session_id='c', profile='work')['total_weighted_bounds'] == [1000, 1000]


def test_a_child_that_another_profile_logged_belongs_to_the_parent_that_delegated_it(home, tmp_path, capsys):
    call(home, 90, 'home', 'x', 50)
    call(home, 91, 'home', 'y', 60)
    state(home, 'work', ('x', 's', 50))  # listed by the parent's profile, logged by another
    state(home, 'home', ('y', 'own-work', 60))  # names a parent that only 'work' has
    bounds = lambda **t: one(capsys, home, tmp_path, **t)['total_weighted_bounds'][0]
    assert bounds(session_id='s', profile='work') == 3010 and bounds(session_id='s', profile='default') == 300
    assert bounds(session_id='own-work', profile='work') == 1010
    for profile in ('work', 'home'):  # one session: where it is listed, and where its calls are
        assert bounds(session_id='x', profile=profile) == 10


def test_a_parent_that_could_be_of_two_profiles_is_given_no_exact_cost(home, tmp_path, capsys):
    call(home, 90, 'home', 'x', 50)
    state(home, 'home', ('x', 's', 50))  # which s is not known: 'home' has none
    for profile, least in (('default', 300), ('work', 3000)):
        d = one(capsys, home, tmp_path, session_id='s', profile=profile)
        assert d['total_weighted_bounds'] == [least, None] and d['partly_recorded_tasks'] == 1


def test_a_recorded_session_without_calls_leaves_only_its_own_parent_open(home, tmp_path, capsys):
    state(home, 'work', ('lost', 's', 50))
    for profile, bounds in (('default', [300, 300]), ('work', [3000, None])):
        assert one(capsys, home, tmp_path, session_id='s', profile=profile)['total_weighted_bounds'] == bounds


@pytest.mark.parametrize('profile', ['home', 'Work', 7, ''])
def test_a_wrong_profile_is_unjoined_and_never_falls_back(home, tmp_path, capsys, profile):
    d, text = report(capsys, home, '--results', write(tmp_path, dict(id='t', session_id='own-work', profile=profile)))
    (u,) = d['unjoined_tasks']
    assert (u['id'], u['reason'], u['profiles']) == ('t', NO_LEDGER, ['work'])
    assert d['total_weighted_bounds'] == [0, None] and d['use']['tied']['calls'] == 0 and NO_LEDGER in text


def test_an_id_that_only_another_profile_has_is_unjoined(home, tmp_path, capsys):
    d = one(capsys, home, tmp_path, session_id='own-work', profile='default')
    assert [(u['reason'], u['profiles']) for u in d['unjoined_tasks']] == [(NO_SESSION, ['work'])]
    assert one(capsys, home, tmp_path, session_id='nobody', profile='default')['unjoined_tasks'] == [dict(id='t', reason=NO_SESSION)]


def test_an_ambiguous_id_names_the_profiles_and_the_command_that_settles_it(home, capsys):
    assert outcome(capsys, 'record', home, '--id', 't', '--passed', '--session', 's')[0] == 0
    assert outcome(capsys, 'record', home, '--id', 'own', '--passed', '--session', 'own-work')[0] == 0
    store = outcomes.store_path(home)
    before = store.read_text(encoding='utf-8')
    d, text = report(capsys, home)
    settle = '`tokenscope outcome set-profile --id t --profile NAME`'
    assert d['unjoined_tasks'] == [dict(id='t', reason=outcomes.SHARED_ID, profiles=['default', 'work'], settle=settle)]
    assert f'no known cost: t ({outcomes.SHARED_ID}; it is used by default, work: {settle})' in text
    code, said = outcome(capsys, 'set-profile', home, '--id', 't', '--profile', 'work')
    assert (code, said.out) == (0, 't: profile work\n')
    d, _ = report(capsys, home)
    assert d['unjoined'] == 0 and d['total_weighted'] == 4000
    old, new = ([json.loads(x) for x in lines.splitlines()] for lines in (before, store.read_text(encoding='utf-8')))
    assert new == [dict(old[0], profile='work'), old[1]]  # when it was recorded and its place stay
    assert outcome(capsys, 'set-profile', home, '--id', 't', '--profile', 'default')[0] == 0  # a wrong one can be corrected
    assert report(capsys, home)[0]['total_weighted'] == 1300


def test_an_ambiguous_id_of_a_result_file_or_baseline_is_named_too(home, tmp_path, capsys):
    f = write(tmp_path, dict(id='t', session_id='s'), dict(id='u', session_id='own-work'))
    d, text = report(capsys, home, '--results', f, '--baseline', f)
    assert d['unjoined_tasks'][0]['settle'] == outcomes.NAME_IN_FILE
    assert d['baseline']['ambiguous_tasks'] == [dict(id='t', profiles=['default', 'work'])]
    assert f'baseline: t ({outcomes.SHARED_ID}: default, work: {outcomes.NAME_IN_FILE})' in text


def test_set_profile_changes_all_or_nothing(home, tmp_path, capsys):
    store = outcomes.store_path(home)
    lines = ['{"id":"a","passed":true,"session_id":"s","recorded_at":"2026-01-01T00:00:00Z"}', '{"id":"torn', '',
             '{"id":"a","passed":false,"session_id":"s","kind":"test","recorded_at":"2026-01-02T00:00:00Z"}',
             '{"id":"b","passed":true,"started_at":1,"ended_at":2,"recorded_at":"2026-01-02T00:00:00Z"}',
             '{"id":"c","passed":true,"session_id":"s","recorded_at":"2026-01-03T00:00:00Z"}']
    whole = '\n'.join(lines) + '\n'
    store.write_text(whole, encoding='utf-8')
    for ids, profile, why in ((['a', 'nope'], 'work', "no outcome 'nope'"), (['a', 'b'], 'work', 'names no session'), (['a'], 'two words', 'identifier')):
        code, said = outcome(capsys, 'set-profile', home, *(x for i in ids for x in ('--id', i)), '--profile', profile)
        assert code == 3 and why in said.err and store.read_text(encoding='utf-8') == whole
    assert outcome(capsys, 'set-profile', home, '--id', 'a', '--id', 'c', '--profile', 'work')[0] == 0
    now = store.read_text(encoding='utf-8').split('\n')
    assert now[:3] == lines[:3] and now[4] == lines[4]  # the line that counts is the last of an id; a torn one stays
    assert now[3] == '{"id":"a","passed":false,"session_id":"s","profile":"work","kind":"test","recorded_at":"2026-01-02T00:00:00Z"}'
    if os.name != 'nt':
        assert store.stat().st_mode & 0o77 == 0
    assert outcome(capsys, 'set-profile', tmp_path / 'new', '--id', 'a', '--profile', 'work')[0] == 3
    assert not (tmp_path / 'new' / 'tokenscope').exists()


def test_record_run_and_sdk_take_a_profile(home, capsys):
    assert outcome(capsys, 'record', home, '--id', 'a', '--passed', '--session', 's', '--profile', 'work')[0] == 0
    assert outcome(capsys, 'run', home, '--id', 'b', '--session', 's', '--profile', 'default', '--', sys.executable, '-c', '')[0] == 0
    o = sdk.record_outcome('c', False, session='c', profile='work', kind='test', home=home)
    assert (o['session_id'], o['profile'], o['passed']) == ('c', 'work', False)
    d, _ = report(capsys, home)
    assert d['unjoined'] == 0 and d['total_weighted'] == 3300 and d['overlapping_tasks'] == 2  # the child is part of the first task
    sdk.record_outcome('d', True, session='s', home=home)
    assert report(capsys, home)[0]['unjoined'] == 1
    sdk.set_outcome_profile('d', 'default', home=home)
    assert report(capsys, home)[0]['unjoined'] == 0
    with pytest.raises(FileExistsError):
        sdk.record_outcome('d', True, home=home)
    with pytest.raises(ValueError):
        sdk.record_outcome('e', 1, home=home)
    with pytest.raises(ValueError):
        sdk.set_outcome_profile(['d', 'nope'], 'work', home=home)


def test_the_command_line_takes_it_as_a_process(home):
    args = [sys.executable, '-m', 'tokenscope', 'outcome', 'run', '--home', str(home), '--id', 'b', '--session', 's', '--profile', 'work']
    assert subprocess.run([*args, '--', sys.executable, '-c', 'raise SystemExit(4)'], stderr=subprocess.DEVNULL).returncode == 4
    (t,), _ = outcomes.load_store(home)
    assert (t['passed'], t['session_id'], t['profile']) == (False, 's', 'work')


@pytest.mark.parametrize('args, why', [(('--profile', 'work'), 'needs one'), (('--profile', 'work', '--start', '1', '--end', '2'), 'needs one'),
                                       (('--session', 's', '--profile', 'two words'), 'identifier'), (('--session', 's', '--profile', ''), 'identifier')])
def test_a_profile_needs_a_session_and_a_name(home, capsys, tmp_path, args, why):
    code, said = outcome(capsys, 'record', home, '--id', 'x', '--passed', *args)
    assert code == 3 and why in said.err and not outcomes.store_path(home).exists()
    if '--start' not in args:
        ran = tmp_path / 'ran'
        code, said = outcome(capsys, 'run', home, '--id', 'x', *args, '--', sys.executable, '-c', f'open({str(ran)!r}, "w")')
        assert code == 3 and why in said.err and not ran.exists()  # refused before the command runs


def test_junit_and_promptfoo_name_a_profile(home, tmp_path, capsys):
    both, bare = dict(hermes_session_id='s', hermes_profile='work'), dict(hermes_session_id='s')
    cases = ''
    for name, props in (('a', both), ('b', bare), ('c', dict(hermes_profile='work'))):
        cases += f'<testcase name="{name}"><properties>' + ''.join(f'<property name="{k}" value="{v}"/>' for k, v in props.items()) + '</properties></testcase>'
    junit, pf = tmp_path / 'j.xml', tmp_path / 'p.json'
    junit.write_text(f'<testsuite>{cases}</testsuite>', encoding='utf-8')
    pf.write_text(json.dumps(dict(results=dict(results=[
        dict(id='a', success=True, metadata=both), dict(id='b', success=True, metadata=bare, vars=dict(other=1)),
        dict(id='c', success=True, testCase=dict(vars=dict(both, hermes_profile='default')))]))), encoding='utf-8')
    d, _ = report(capsys, home, '--results', junit)
    assert d['total_weighted'] == 3000 and {u['id']: u['reason'] for u in d['unjoined_tasks']} == dict(b=outcomes.SHARED_ID, c='no session id or time window')
    d, _ = report(capsys, home, '--results', pf)
    assert d['total_weighted'] == 3300 and [u['id'] for u in d['unjoined_tasks']] == ['b']


def test_outcomes_without_a_profile_read_as_before(home, tmp_path):
    """A `profile` beside a time window, which an earlier version ignored, is ignored still."""
    store = outcomes.store_path(home)
    store.write_bytes(write(tmp_path, dict(id='a', session_id='s', recorded_at='2026-01-01T00:00:00Z', kind='test', score=0.5, labels={'k': 'v'}),
                            dict(id='b', started_at=1, ended_at=2, recorded_at=5), dict(id='c', recorded_at=5),
                            dict(id='d', started_at=1, ended_at=2, profile='x', recorded_at=5)).read_bytes())
    tasks, stats = outcomes.load_store(home)
    assert [t['profile'] for t in tasks] == [None] * 4 and stats == dict(duplicates_ignored=0, unreadable_lines=0)
    assert [(t['id'], t['session_id'], t['start'], t['score'], t['kind'], t['labels']) for t in tasks] == [
        ('a', 's', None, 0.5, 'test', {'k': 'v'}), ('b', None, 1, None, None, None), ('c', None, None, None, None, None), ('d', None, 1, None, None, None)]
    store.write_text('{"id":"a","passed":true,"session_id":"s","profile":"two words"}\n', encoding='utf-8')
    with pytest.raises(outcomes.InputError, match='line 1: profile must be'):
        outcomes.load_store(home)


def test_a_call_that_one_outcome_surely_and_another_perhaps_owns_is_sure(home):
    """In either order. The hub delegated k; 'work' logged calls under that id too, so for the hub alone they may be somebody else's."""
    state(home, 'home', ('hub', None, 5), ('k', 'hub', 6))
    for n, (profile, sid) in enumerate((('home', 'hub'), ('home', 'k'), ('work', 'k'))):
        call(home, 80 + n, profile, sid, 5 + n)
    rows, meta = sources.load_attempts(home), sources.load_sessions(home)
    hub, sure = outcomes._task('hub', True, 'hub'), outcomes._task('k', True, 'k', profile='home')
    first, second = (outcomes.claim_units(outcomes.join(ts, rows, meta)) for ts in ([hub, sure], [sure, hub]))
    assert first == second and len(first) == 1 and first[0][0] == 20


def test_mcp_and_share_do_not_name_the_profiles(home, capsys):
    for n, p in enumerate(('private-client-a', 'private-client-b')):
        call(home, 70 + n, p, 'z', 60)
    outcomes.record_outcome(home, 'amb', True, session='z')
    outcomes.record_outcome(home, 'wrong', True, session='s', profile='private-client-a')
    assert 'used by private-client-a, private-client-b' in report(capsys, home)[1]  # the user's own terminal
    assert main(['share', '--home', str(home)]) == 0
    assert 'private-client' not in capsys.readouterr().out
    said = [optimise.build(home, days=7), *(mcpserver.call_tool(home, tool['name'], {}) for tool in mcpserver.TOOLS)]
    for text in map(json.dumps, said):
        assert outcomes.SHARED_ID not in text and 'set-profile' not in text and 'used by private-client' not in text
