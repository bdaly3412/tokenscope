"""#138: one task across agents, sessions and ledgers. Weighted units: uncached 1, cache read 0.1, cache write 1.25, output 5."""
import json
import random
import sqlite3
import time

import pytest
from test_json_schemas import SCHEMAS, check

from tokenscope import core, outcomes, sdk, tasks
from tokenscope.cli import main

T = float(int(time.time()) - 7200)
SECRET = 'please summarise this secret document'


def hermes(home, n, sid, at, usage=None, profile=None, **kw):
    """One Hermes main call; usage = (uncached, read, write, output), or None when the provider reported nothing."""
    d = home / 'profiles' / profile if profile else home
    payload = dict(api_request_id=f'r{n}', session_id=sid, started_at=at, ended_at=at + 1, provider='p', model='m-1', **kw)
    if usage:
        payload['usage'] = dict(zip(('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens'), usage))
    hook = 'api_request_error' if 'error' in kw else 'post_api_request'
    assert core.record(d / 'tokenscope' / 'ledger.sqlite3', hook, payload)
    return core.project(hook, payload)[0]


def event(home, id_, sid, at, usage=None, agent='bot', outcome='success', **kw):
    e = dict(agent=agent, event_id=id_, session_id=sid, started_at=at, outcome=outcome, model='b-1', **kw)
    if usage:
        uncached, read, write, out = usage
        e.update(input_tokens=uncached + read + write, cached_input_tokens=read, cache_write_tokens=write, output_tokens=out)
    assert sdk.record(e, home)


def state(home, rows, profile=None):
    d = home / 'profiles' / profile if profile else home
    d.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(d / 'state.db')
    db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
    db.executemany('INSERT INTO sessions VALUES (?, NULL, NULL, ?, ?, ?)', rows)
    db.commit()
    db.close()


@pytest.fixture
def home(tmp_path):
    """Hermes session `lead` delegated `kid` to profile coder. Every ledger began long before the task."""
    state(tmp_path, [('old', None, None, T - 9001), ('lead', '/src/Shop', None, T)])
    state(tmp_path, [('old2', None, None, T - 9001), ('kid', '/src/Shop', 'lead', T + 30)], 'coder')
    hermes(tmp_path, 'old', 'old', T - 9000, (9, 0, 0, 9))
    hermes(tmp_path, 'old2', 'old2', T - 9000, (9, 0, 0, 9), 'coder')
    event(tmp_path, 'old3', 'old3', T - 9000, (9, 0, 0, 9))
    hermes(tmp_path, 1, 'lead', T + 10, (1000, 0, 0, 100))  # 1500
    hermes(tmp_path, 3, 'kid', T + 30, (100, 0, 0, 60), 'coder')  # 400
    return tmp_path


def show(home, task):
    r = tasks.report(home, task)
    assert check(SCHEMAS / 'task.json', json.loads(json.dumps(r))) == []
    assert tasks.render(r)
    # whatever the task: its parts add up to its total, every call once
    for group in ([t['own'] for t in r['tasks']] + [r['shared_by_subtasks']], [r['explicit'], r['inferred']], r['attempts'], r['used']):
        assert sum(p['calls'] for p in group) == r['total']['calls']
        assert sum(p['weighted'] or 0 for p in group) == pytest.approx(r['total']['weighted'] or 0)
    return r


def cli(capsys, *args):
    code = main(['task', *map(str, args)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_task_across_two_agents_with_a_child_a_retry_a_failed_attempt_and_an_outcome(home, capsys):
    hermes(home, 2, 'lead', T + 20, error={'type': 'overloaded'}, retry_count=0)  # failed, reported no usage
    hermes(home, 2, 'lead', T + 20, (200, 1000, 400, 20), retry_count=1)  # its retry: 200 + 100 + 500 + 100 = 900
    event(home, 'b1', 's-bot', T + 100, (300, 0, 0, 0), outcome='failure', error_type='Timeout')  # 300
    event(home, 'b2', 's-bot', T + 150)  # answered, usage unknown
    event(home, 'b3', 's-bot', T + 200, (500, 0, 0, 50))  # 750
    event(home, 'b4', 's-bot', T + 300, (0, 0, 0, 200))  # 1000, for another task in the same session
    part = ['--profile', 'agent:bot', '--session', 's-bot']
    for args in (['define', 'ship', '--project', 'shop'], ['define', 'ship.tests', '--parent', 'ship'],
                 ['bind', 'ship', '--profile', 'default', '--session', 'lead', '--agent-version', '1.2', '--config-version', 'sha-a1'],
                 ['bind', 'ship.tests', *part, '--start', T + 100, '--end', T + 200, '--attempt', 1],
                 ['bind', 'ship.tests', *part, '--start', T + 200, '--end', T + 300, '--attempt', 2],
                 ['bind', 'chores', *part, '--start', T + 300]):
        assert cli(capsys, *args, '--home', home)[0] == 0
    outcomes.record_outcome(home, 'try-1', False, labels={'task_id': 'ship.tests', 'attempt': '1'})
    outcomes.record_outcome(home, 'ship.tests', True, kind='test')

    r = show(home, 'ship')
    total = r['total']
    assert (total['calls'], total['failed_calls'], total['retried_calls'], total['unknown_usage_calls']) == (7, 2, 1, 2)
    assert total['weighted'] == 1500 + 900 + 400 + 300 + 750 == 3850
    assert total['weighted_bounds'] == [3850, None] and total['lower_bound']  # two calls of unknown usage: never 0
    assert r['inferred']['calls'] == r['conflicting']['calls'] == 0 and r['incomplete'] == [] and r['conflicts'] == []
    own = {t['task']: t for t in r['tasks']}
    assert own['ship']['own']['weighted'] == 2800 and own['ship.tests']['own']['weighted'] == 1050
    attempts = {(a['task'], a['attempt']): (a['calls'], a['failed_calls'], a['unknown_usage_calls'], a['weighted']) for a in r['attempts']}
    assert attempts == {('ship', None): (4, 1, 1, 2800), ('ship.tests', 1): (2, 1, 1, 300), ('ship.tests', 2): (1, 0, 0, 750)}
    # the outcome of a subtask, or of one attempt, is not the outcome of the task
    assert r['outcome'] == 'not_recorded' and own['ship.tests']['outcome'] == 'passed'
    assert [(o['id'], o['passed'], o['attempt']) for o in r['outcomes']] == [('try-1', False, '1'), ('ship.tests', True, None)]
    used = {(u['profile'], u['model'], u['agent_version'], u['config_version']): u['calls'] for u in r['used']}
    # the versions were given for `lead`; what it delegated to another profile has none
    assert used == {('default', 'm-1', '1.2', 'sha-a1'): 3, ('coder', 'm-1', None, None): 1, ('agent:bot', 'b-1', None, None): 3}
    assert r['project'] == {'name': 'shop', 'id': None, 'source': 'explicit', 'seen': ['Shop'], 'sessions_without_project': 1}
    assert r['unavailable'] == {'failed_calls': [], 'delegation': ['agent:bot']}
    assert show(home, 'ship.tests')['total']['weighted'] == 1050 and show(home, 'chores')['total']['weighted_bounds'] == [1000, 1000]

    code, text, _ = cli(capsys, 'show', 'ship', '--home', home)
    assert code == 0 and 'total with subtasks: at least 3,850 (7 calls, 2 failed, 2 of unknown usage)' in text and 'no outcome recorded' in text
    code, out, _ = cli(capsys, 'show', 'ship', '--home', home, '--json')
    shown = json.loads(out)
    assert shown.pop('data_trust')['state'] == 'partial'  # the command adds the data check to the report
    assert code == 0 and shown == json.loads(json.dumps(r))
    assert 's-bot' not in out + text and '"lead"' not in out  # session ids leave only as hashes


def test_a_task_whose_calls_are_all_recorded_has_an_exact_cost(home):
    tasks.bind('t', 'default', 'lead', home=home)
    r = show(home, 't')
    assert r['total']['weighted_bounds'] == [1900, 1900] and not r['total']['lower_bound'] and r['incomplete'] == []
    assert r['project']['name'] == 'Shop' and r['project']['source'] == 'inferred' and not r['defined']
    assert [(b['calls'], b['delegated_calls']) for b in r['bindings']] == [(1, 1)]


def test_a_child_of_a_partly_bound_session_is_inferred_and_raises_no_at_least(home):
    tasks.bind('a', 'default', 'lead', end=T + 40, home=home)
    tasks.bind('b', 'default', 'lead', start=T + 40, home=home)
    a = show(home, 'a')
    assert (a['explicit']['weighted'], a['inferred']['weighted']) == (1500, 400)
    assert a['total']['weighted_bounds'] == [1500, None] and a['total']['lower_bound'] is False
    b = show(home, 'b')  # no call of its own, and the child began before it
    assert b['total']['calls'] == 0 and b['total']['weighted'] is None and 'no recorded call matches' in b['incomplete'][0]


def test_a_period_is_inferred_and_never_takes_a_call_that_is_bound_explicitly(home):
    event(home, 'x', 's1', T + 5, (100, 0, 0, 0))
    event(home, 'y', 's2', T + 6, (30, 0, 0, 0))
    tasks.bind('named', 'agent:bot', 's1', home=home)
    tasks.bind('timed', 'agent:bot', start=T, end=T + 60, home=home)
    r = show(home, 'timed')
    assert r['inferred']['weighted'] == 30 and r['explicit']['calls'] == 0 and r['total']['weighted_bounds'] == [0, None]
    assert show(home, 'named')['total']['weighted_bounds'] == [100, 100]


def test_unrelated_tasks_that_claim_a_call_both_leave_it_out_and_a_common_parent_counts_it_once(home):
    tasks.define('p', home=home)
    for t in ('a', 'b'):
        tasks.define(t, parent='p', home=home)
        tasks.bind(t, 'default', 'lead', home=home)
    a = show(home, 'a')
    assert a['total']['calls'] == 0 and a['total']['weighted'] is None and a['total']['weighted_bounds'] == [0, 1900]
    assert a['conflicting']['weighted'] == 1900 and a['conflicts'][0]['tasks'] == ['a', 'b'] and not a['conflicts'][0]['in_total']
    p = show(home, 'p')
    assert p['total']['weighted_bounds'] == [1900, 1900] and p['shared_by_subtasks']['calls'] == 2
    assert p['conflicts'][0]['in_total'] and all(t['own']['calls'] == 0 for t in p['tasks'])


def test_a_call_bound_to_a_task_and_its_subtask_belongs_to_the_subtask_and_counts_once(home):
    tasks.define('sub', parent='top', home=home)
    tasks.bind('top', 'default', 'lead', attempt=1, home=home)
    tasks.bind('sub', 'default', 'lead', end=T + 100, attempt=2, home=home)
    tasks.bind('sub', 'default', 'lead', start=T, attempt=3, home=home)  # overlaps the one before
    r = show(home, 'top')
    assert r['total']['weighted'] == 1900 and r['conflicts'] == []
    assert {t['task']: t['own']['weighted'] for t in r['tasks']} == {'top': 400, 'sub': 1500}  # the child stays with the whole binding
    assert r['attempt_conflicts'] == 1 and ('sub', None) in {(a['task'], a['attempt']) for a in r['attempts']}


def test_a_childs_own_binding_beats_the_one_of_the_session_that_delegated_it(home):
    tasks.bind('a', 'default', 'lead', home=home)
    tasks.bind('b', 'coder', 'kid', home=home)
    assert show(home, 'a')['total']['weighted'] == 1500 and show(home, 'b')['total']['weighted'] == 400


def test_named_calls_and_calls_that_are_gone(home):
    id_ = hermes(home, 9, 'lead', T + 50, (7, 0, 0, 0))
    tasks.bind('t', 'default', events=[id_], home=home)
    assert show(home, 't')['total']['weighted_bounds'] == [7, 7]
    tasks.bind('t', 'default', events=['gone'], home=home)
    r = show(home, 't')
    assert r['total']['weighted_bounds'] == [7, None] and '1 of 1 named calls are not in the ledger' in r['incomplete'][0]


def test_an_event_names_its_own_task_and_ledger_bindings_count(home):
    event(home, 'e1', None, T + 5, (10, 0, 0, 0), task_id='job')
    event(home, 'e2', None, T + 6, (5, 0, 0, 0), task_id='job', outcome='failure')
    hermes(home, 7, 'solo', T + 60, (100, 0, 0, 0), task_id='h-1')
    core.bind_task(home / 'tokenscope' / 'ledger.sqlite3', 'h-1', 'job')
    r = show(home, 'job')
    assert r['explicit']['calls'] == 3 and r['total']['weighted'] == 115 and r['total']['failed_calls'] == 1
    ledger = sdk.ledger_path(home, 'bot')
    assert {(x['task_id'], x['attribution']) for x in core.inspect_task(ledger, 'job')} == {('job', 'explicit')}
    with core.reader(ledger) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == core.LEDGER_SCHEMA_VERSION  # an event with a task needs no schema of its own
    for bad in ('hermes:x', SECRET, 5):
        with pytest.raises(ValueError) as e:
            sdk.validate(dict(agent='bot', event_id='z', outcome='success', started_at=T, task_id=bad))
        assert str(bad) not in str(e.value)
    with sdk.track('bot', home=home, task_id='job') as call:
        call['input_tokens'] = 1
    assert show(home, 'job')['total']['calls'] == 4


def test_the_sdk_defines_and_binds(home):
    assert sdk.define_task('t', parent='p', project='shop', home=home) and not sdk.define_task('t', home=home)
    ids = {sdk.bind_task('t', 'default', session='lead', attempt=1, agent_version='2', config_version='c', home=home) for _ in range(2)}
    assert len(ids) == 1 and len(tasks.store_path(home).read_text(encoding='utf-8').splitlines()) == 2
    r = show(home, 'p')
    assert r['total']['weighted'] == 1900 and not r['defined'] and r['tasks'][1]['project'] == 'shop'


def test_a_definition_is_not_changed_silently_and_parents_cannot_form_a_loop(home, capsys):
    def run(*args):
        return cli(capsys, *args, '--home', home)
    assert run('define', 'a', '--parent', 'b')[1] == 'defined a\n' and run('define', 'a')[1] == 'already defined a\n'
    assert run('define', 'b', '--parent', 'c')[0] == 0
    before = tasks.store_path(home).read_bytes()
    assert run('define', 'a', '--parent', 'x')[0] == 2
    for task, parent in (('c', 'a'), ('d', 'd')):
        code, _, err = run('define', task, '--parent', parent)
        assert code == 3 and 'its own parent' in err
    assert tasks.store_path(home).read_bytes() == before
    assert run('define', 'a', '--parent', 'x', '--replace')[0] == 0 and tasks.load(home).tasks['a']['parent'] == 'x'


def test_a_loop_written_by_hand_is_dropped_and_named(home):
    for t, parent in (('a', 'b'), ('b', 'c')):
        tasks.define(t, parent=parent, home=home)
    with tasks.store_path(home).open('a', encoding='utf-8') as f:
        f.write('{"op":"define","task":"c","parent":"a"}\n')
    tasks.bind('a', 'default', 'lead', home=home)
    r = show(home, 'a')
    assert r['parent_loop'] == ['a', 'b', 'c'] and r['parent'] is None and r['total']['weighted'] == 1900


def test_unbind_and_unknown_ids(home, capsys):
    id_ = tasks.bind('t', 'default', 'lead', home=home)
    assert cli(capsys, 'unbind', id_, '--home', home)[0] == 0 and not tasks.load(home).bindings
    assert cli(capsys, 'unbind', id_, '--home', home)[0] == 3
    code, _, err = cli(capsys, 'show', 't', '--home', home)
    assert code == 3 and 'no task t is recorded' in err
    assert tasks.bind('t', 'default', 'lead', home=home) == id_ and show(home, 't')['total']['calls'] == 2
    assert main(['--db', str(home / 'tokenscope' / 'ledger.sqlite3'), 'task', 'show', 't']) == 2


@pytest.mark.parametrize('kw', [
    {}, dict(session=SECRET), dict(session='s', events=['e']), dict(start=1), dict(start=5, end=5), dict(start=9, end=5),
    dict(session='s', start='soon'), dict(session='s', attempt=0), dict(session='s', attempt=True), dict(events=[]), dict(events=[SECRET]),
    dict(session='s', config_version=SECRET), dict(session='s', agent_version='{"model": 1}'), dict(events='e1')])
def test_invalid_bindings_store_nothing(tmp_path, kw):
    with pytest.raises(ValueError) as e:
        tasks.bind('t', 'default', home=tmp_path, **kw)
    assert SECRET not in str(e.value)
    for bad in (SECRET, 'session:x'):
        with pytest.raises(ValueError):
            tasks.define(bad, home=tmp_path)
    assert not tasks.store_path(tmp_path).exists()


def test_a_torn_line_opens_the_total_and_an_unknown_record_is_refused(home, capsys):
    tasks.bind('t', 'default', 'lead', home=home)
    path = tasks.store_path(home)
    with path.open('a', encoding='utf-8') as f:
        f.write('{"op":"bind","task"')
    r = show(home, 't')
    assert r['total']['weighted_bounds'] == [1900, None] and 'unreadable lines' in r['incomplete'][0]
    tasks.define('u', home=home)  # goes on its own line, not glued to the torn one
    assert 'u' in tasks.load(home).tasks
    good = path.read_text(encoding='utf-8')
    for line in ('{"op":"merge","task":"t"}', '{"op":"bind","task":"t","profile":"p","session":"s","note":"x"}', '[]', '{"task":"t"}'):
        path.write_text(good + line + '\n', encoding='utf-8')
        assert cli(capsys, 'show', 't', '--home', home)[0] == 3


def test_what_may_be_missing_takes_away_the_upper_end(home):
    tasks.bind('t', 'default', 'lead', home=home)
    tasks.bind('early', 'default', 'old', home=home)
    assert 'before the record' in show(home, 'early')['incomplete'][0]
    event(home, 'loose', None, T + 500, (1, 0, 0, 0))
    r = show(home, 't')
    assert r['total']['weighted_bounds'] == [1900, None] and 'without a session id' in r['incomplete'][0]
    tasks.bind('other', 'agent:bot', events=['loose'], home=home)  # now it is known whose call it is
    assert show(home, 't')['total']['weighted_bounds'] == [1900, 1900]
    (home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3').write_bytes(b'not a database at all')
    r = show(home, 't')
    assert r['total']['weighted_bounds'] == [1500, None] and any('coder could not be read' in w for w in r['incomplete'])


def test_a_session_id_that_two_profiles_use_is_taken_from_the_named_one_only(home):
    event(home, 'x', 'lead', T + 5, (100, 0, 0, 0))
    tasks.bind('t', 'default', 'lead', home=home)
    r = show(home, 't')
    assert r['total']['calls'] == 1 and r['total']['weighted_bounds'] == [1500, None] and 'several profiles use' in r['incomplete'][0]


def test_transcripts_say_that_failed_calls_are_not_visible(home):
    event(home, 'cc-0', 'other', T - 9000, (1, 0, 0, 0), agent='claude-code')
    event(home, 'cc-1', 'c', T + 5, (100, 0, 0, 0), agent='claude-code')
    tasks.bind('t', 'agent:claude-code', 'c', home=home)
    r = show(home, 't')
    assert r['unavailable'] == {'failed_calls': ['agent:claude-code'], 'delegation': ['agent:claude-code']}
    assert 'not available: failed calls of agent:claude-code' in tasks.render(r)


def test_outcomes_that_disagree_or_cannot_be_read_are_not_a_pass(home):
    tasks.bind('t', 'default', 'lead', home=home)
    assert show(home, 't')['outcome'] == 'not_recorded'
    outcomes.record_outcome(home, 'try', True, labels={'task_id': 't', 'attempt': '2'})
    assert show(home, 't')['outcome'] == 'not_recorded'
    outcomes.record_outcome(home, 't', True)
    assert show(home, 't')['outcome'] == 'passed'
    outcomes.record_outcome(home, 'review', False, kind='review', labels={'task_id': 't'})
    assert show(home, 't')['outcome'] == 'mixed'
    outcomes.store_path(home).write_text('{"id": 1}\n', encoding='utf-8')
    r = show(home, 't')
    assert r['outcome'] == 'unavailable' and r['total']['weighted'] == 1900


@pytest.mark.parametrize('seed', range(12))
def test_random_tasks_count_each_call_once_and_hiding_usage_never_narrows_a_total(tmp_path, seed):
    rng = random.Random(seed)
    names, parent, calls = ['a', 'b', 'c', 'd', 'e'], {}, {}
    for i, t in enumerate(names):
        parent[t] = rng.choice([None, *names[:i]])
        tasks.define(t, parent=parent[t], home=tmp_path)
    for n in range(24):
        agent, sid, units = rng.choice(['x', 'y']), f's{rng.randrange(3)}', rng.randrange(1, 99)
        calls[f'agent:{agent}', f'e{n}'] = sid, T + n, units
        event(tmp_path, f'e{n}', sid, T + n, (units, 0, 0, 0), agent=agent)
    claim = {k: set() for k in calls}
    for _ in range(8):  # explicit bindings of a part of a session
        t, profile, session = rng.choice(names), rng.choice(['agent:x', 'agent:y']), f's{rng.randrange(3)}'
        lo, hi = sorted(rng.sample(range(25), 2))
        tasks.bind(t, profile, session, T + lo, T + hi, home=tmp_path)
        for k, (sid, at, _) in calls.items():
            if k[0] == profile and sid == session and T + lo <= at < T + hi:
                claim[k].add(t)

    def above(t):
        return set() if t is None else {t} | above(parent[t])
    totals = {}
    for t in names:
        under = {x for x in names if t in above(x)}
        mine = [k for k, c in claim.items() if c & under and c <= under | above(t)]
        lost = [k for k, c in claim.items() if c & under and k not in mine]
        r = show(tmp_path, t) if any(claim.values()) else tasks.report(tmp_path, t)
        assert (r['total']['calls'], r['conflicting']['calls']) == (len(mine), len(lost))
        assert (r['total']['weighted'] or 0) == sum(calls[k][2] for k in mine)
        totals[t] = r['total']['weighted_bounds']
    for agent in {k[0].removeprefix('agent:') for k in calls}:
        db = sqlite3.connect(sdk.ledger_path(tmp_path, agent))
        ids = [x[0] for x in db.execute('SELECT event_id FROM requests ORDER BY event_id')]
        for id_ in rng.sample(ids, len(ids) // 3):
            db.execute(f'UPDATE requests SET {rng.choice(core.TOKEN_FIELDS[:4])} = NULL WHERE event_id = ?', (id_,))
        db.commit()
        db.close()
    for t in names:
        (lo, hi), (now_lo, now_hi) = totals[t], tasks.report(tmp_path, t)['total']['weighted_bounds']
        assert now_lo <= lo and (now_hi is None or hi is not None and hi <= now_hi)
