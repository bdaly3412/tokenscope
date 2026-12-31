"""#142: is the configuration more efficient than before? One question for each agent, answered from what its own files or events say.

Every agent gets the same work (large calls, then small ones, outcomes that held) in the shape its own files have, read by its own
ingest. What differs between the two periods is what each test says. T is a fixed noon UTC.
"""
import json
import os
import random
import re
import sqlite3
import time
from contextlib import closing

import pytest
from test_history import SCHEMAS, D, DAY, T, check, gaps, roll, run, sql, store, world

from tokenscope import claudecode, codex, core, history, opencode, outcomes, sdk

N, DAYS = 60, 14  # sessions in each period, days of a period: transcript days have to be read within four weeks
FIRST, MIDDLE = D - 2 * DAYS, D - DAYS
SECRET = 'SECRETMARKER-4711'
AGENTS = ('claude-code', 'codex', 'opencode', 'bot')
OLD, NEW = dict(effort='high', version='1.2.3'), dict(effort='medium', version='1.2.3')


def sessions(agent):
    """(period, session id, start, prompt size). One session before the first period starts the record."""
    rng = random.Random(3)
    yield 0, f'{agent}-warm', (FIRST - 2) * DAY, 20_000
    for side, size in enumerate((40_000, 20_000)):
        for i in range(N):
            yield side, f'{agent}-{"ba"[side]}{i}', (FIRST + side * DAYS) * DAY + (i + 0.3) * DAYS * DAY / N, size + rng.randrange(400)


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def lines(path, objs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(o) + '\n' for o in objs), encoding='utf-8')
    os.utime(path, (10**9, 10**9))  # nothing is still being written


def claude_code(home, setups):
    for side, sid, t, size in sessions('claude-code'):
        s = setups[side]
        base = dict(sessionId=sid, cwd=f'/{SECRET}/alpha', timestamp=iso(t))
        attach = lambda **a: dict(base, type='attachment', attachment=a)  # noqa: E731, B023
        out = [dict(base, type='user', message=dict(content=SECRET), **({'permissionMode': s['mode']} if 'mode' in s else {}))]
        if 'memory' in s:
            out.append(attach(type='instructions', files=[
                dict(path=f'/{SECRET}/CLAUDE.md', type='User', content=SECRET + s['memory']),
                dict(path=f'/{SECRET}/x', type='Project', content=sid), dict(path=f'/{SECRET}/y', type='AutoMem', content=sid)]))
        if 'servers' in s:
            names = [f'mcp__{SECRET}{k}__{tool}' for k in range(s['servers']) for tool in 'ab']
            out += [attach(type='deferred_tools_delta', addedNames=[*names, 'mcp__gone__x', 'WebFetch'], removedNames=[]),
                    attach(type='deferred_tools_delta', addedNames=[], removedNames=['mcp__gone__x'])]
        for k in range(2):
            out.append(dict(base, type='assistant', timestamp=iso(t + 40 * k), requestId=f'{sid}-{k}',
                            **{key: s[key] for key in ('version', 'effort') if key in s},
                            message=dict(id=f'm-{sid}-{k}', model=s.get('model', 'm'), content=[], usage=dict(
                                input_tokens=1000, cache_read_input_tokens=size - 2000, cache_creation_input_tokens=1000, output_tokens=200))))
        lines(home / 'claude' / 'projects' / 'p' / f'{sid}.jsonl', out)
    return claudecode.ingest(home / 'claude' / 'projects', home)


def codex_(home, setups):
    for side, sid, t, size in sessions('codex'):
        s = setups[side]
        event = lambda kind, at, **p: dict(timestamp=iso(at), type=kind, payload=p)  # noqa: E731
        out = [event('session_meta', t, id=sid, cwd=f'/{SECRET}/alpha', source='exec', cli_version=s.get('version'), base_instructions=dict(text=SECRET)),
               event('event_msg', t, type='task_started', model_context_window=s.get('window', 272000)),
               event('turn_context', t, turn_id='t', model=s.get('model', 'm'), effort=s.get('effort'), approval_policy=s.get('mode', 'never'),
                     sandbox_policy=dict(type='read-only', writable_roots=[SECRET]))]
        for k in range(2):
            out.append(event('token_usage_record', t + 40 * k, thread_id=sid, response_id=f'r{k}', usage=dict(
                input_tokens=size, cached_input_tokens=size - 2000, cache_write_input_tokens=1000, output_tokens=200, reasoning_output_tokens=0)))
        lines(home / 'codex' / 'sessions' / f'rollout-{sid}.jsonl', out)
    return codex.ingest(home / 'codex', home)


def opencode_(home, setups):
    path = home / 'opencode' / 'opencode.db'
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE session_v2 (id, directory, parent_id, version, tokens_output)')
        db.execute('CREATE TABLE session_message (id, session_id, type, seq, time_created, data)')
        for side, sid, t, size in sessions('opencode'):
            s = setups[side]
            db.execute('INSERT INTO session_v2 VALUES (?, ?, NULL, ?, 1)', (sid, f'/{SECRET}/alpha', s.get('version')))
            for k in range(2):
                at = int((t + 40 * k) * 1000)
                data = dict(time=dict(created=at, completed=at + 1000), agent=s.get('mode', 'build'),
                            model=dict(providerID='p', id=s.get('model', 'm'), **({'variant': s['effort']} if 'effort' in s else {})),
                            tokens=dict(input=1000, output=200, reasoning=0, cache=dict(read=size - 2000, write=1000)))
                db.execute("INSERT INTO session_message VALUES (?, ?, 'assistant', ?, ?, ?)", (f'{sid}-{k}', sid, k, at, json.dumps(data)))
    return opencode.ingest(home / 'opencode', home)


def bot(home, setups):
    events = []
    for side, sid, t, size in sessions('bot'):
        s = setups[side]
        said = dict(agent_version=s.get('version'), effort=s.get('effort'), config_version=s.get('config'), project=s.get('project', 'alpha'))
        events += [dict(agent='bot', event_id=f'{sid}-{k}', outcome='success', started_at=t + 40 * k, session_id=sid, model=s.get('model', 'm'),
                        input_tokens=size, cached_input_tokens=size - 2000, cache_write_tokens=1000, output_tokens=200, **said) for k in range(2)]
    written, rejected = sdk.record_many(events, home)
    assert rejected == []
    return dict(written=written)


WORK = dict(zip(AGENTS, (claude_code, codex_, opencode_, bot)))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose agents keep their files inside it, and nowhere else. It is T: an ingest stores no call older than 90 days."""
    monkeypatch.setattr(time, 'time', lambda: float(T))
    for name, where in (('CLAUDE_CONFIG_DIR', 'claude'), ('CODEX_HOME', 'codex'), ('OPENCODE_DATA_DIR', 'opencode')):
        monkeypatch.setenv(name, str(tmp_path / where))
    return tmp_path


def work(home, agent, old=OLD, new=NEW):
    assert WORK[agent](home, (old, new))['written'] == 4 * N + 2
    with open(outcomes.store_path(home), 'a', encoding='utf-8') as f:
        f.writelines(json.dumps(dict(id=sid, passed=True, session_id=sid, recorded_at=t + 100, kind='test')) + '\n'
                     for _, sid, t, _ in sessions(agent) if not sid.endswith('warm'))
    return sdk.ledger_path(home, agent)


def ask(home, now=T, days=DAYS, **kw):
    d = json.loads(json.dumps(history.build(home, now=now, days=days, store=home / 'none.json', **kw)))
    problems = check(SCHEMAS / 'history.json', d)
    assert not problems, problems
    return d


def only(d):
    c, = d['configuration']
    return c


def switches(d):
    return [(c['what'], c['name'], c['before'], c['after'], c['period']) for c in d['changes']]


def prune(ledger, where='1'):
    with closing(sqlite3.connect(ledger)) as db, db:
        core.add_health(db, {'pruned': db.execute(f'DELETE FROM requests WHERE {where}').rowcount})


# ---- the question, for each agent --------------------------------------------------------------------------------------

@pytest.mark.parametrize('agent', AGENTS)
def test_yes_names_the_setting_that_changed_and_holds_after_the_rows_are_gone(home, agent):
    ledger = work(home, agent)
    for gone in (False, True):
        d = ask(home)
        c = only(d)
        assert (d['answer'], c['answer'], c['reasons'], c['changed'], c['not_known']) == ('yes', 'yes', [], ['effort'], []), (d['reasons'], c)
        assert c['settings']['effort'] == dict(changed=True, before=dict(percent={'high': 100.0}, not_recorded=0.0),
                                               after=dict(percent={'medium': 100.0}, not_recorded=0.0))
        assert c['settings']['agent_version']['changed'] is False
        assert switches(d) == [('setting', 'effort', 'high', 'medium', 'between')]
        text = history.render(d)
        assert f'agent:{agent}: YES' in text and 'effort high -> medium' in text and 'effort: high 100% -> medium 100%' in text
        if not gone:
            history.roll(ledger, now=T)
            prune(ledger)
            history.roll(ledger, now=T)


@pytest.mark.parametrize('agent', AGENTS)
@pytest.mark.parametrize('what, change, reason', [
    ('version', dict(version='1.3.0'), 'the version of the agent changed too'), ('model', dict(model='n'), 'the model mix shifted')])
def test_a_change_of_version_or_model_is_never_put_down_to_the_configuration(home, agent, what, change, reason):
    work(home, agent, new={**NEW, **change})
    d = ask(home)
    c = only(d)
    assert c['answer'] == 'cannot_tell' and c['changed'] == ['effort'] and any(reason in r for r in c['reasons']), c
    assert d['answer'] == ('yes' if what == 'version' else 'cannot_tell')  # the newer agent as a whole did use less
    assert what in {x['what'] for x in d['changes']} and all(x['period'] == 'between' for x in d['changes'])


@pytest.mark.parametrize('agent', AGENTS)
@pytest.mark.parametrize('missing, key, reason', [
    ('version', 'agent_version', 'the version of the agent is not recorded for many calls'),
    ('effort', 'effort', 'not recorded for many calls: effort')])
def test_what_the_agent_did_not_say_stays_unknown(home, agent, missing, key, reason):
    work(home, agent, old={k: v for k, v in OLD.items() if k != missing})
    c = only(ask(home))
    assert c['answer'] == 'cannot_tell' and any(reason in r for r in c['reasons']), c
    assert c['settings'][key]['changed'] is None and c['settings'][key]['before'] == dict(percent={}, not_recorded=100.0)


@pytest.mark.parametrize('agent', AGENTS)
def test_the_same_settings_all_along_explain_nothing(home, agent):
    work(home, agent, new=OLD)
    d = ask(home)
    assert d['answer'] == 'yes' and only(d)['answer'] == 'cannot_tell' and d['changes'] == []
    assert only(d)['reasons'] == ['no recorded setting changed enough to tell the periods apart']


def look(home, days, config, version='1.0.4'):
    """The plugin updates the history once on each of these days, and finds these settings."""
    (home / 'config.yaml').write_bytes(config)
    stamp = home / 'hermes-agent' / 'install-stamp.json'
    stamp.parent.mkdir(exist_ok=True)
    stamp.write_text(json.dumps(dict(baseVersion=version)), encoding='utf-8')
    core.connect_writer(home / 'tokenscope' / 'ledger.sqlite3').close()
    for day in days:
        roll(home, day * DAY + 60)


LOW, HIGH = b'compression:\n  threshold: 0.5\n', b'compression:\n  threshold: 0.8\n'


def test_hermes_yes_names_the_setting_and_a_new_version_takes_the_answer_back(tmp_path):
    for name, version in (('a', '1.0.4'), ('b', '1.1.0'), ('c', None)):
        home = tmp_path / name
        home.mkdir()
        look(home, range(FIRST - 3, MIDDLE), LOW, version and '1.0.4')
        look(home, range(MIDDLE, D), HIGH, version)
        world(home, passed=(1, 1), days=DAYS)
    d = ask(tmp_path / 'a')
    assert (d['answer'], only(d)['answer'], only(d)['changed']) == ('yes', 'yes', ['compression.threshold']), (d['reasons'], only(d))
    assert switches(d) == [('setting', 'compression.threshold', '0.5', '0.8', 'between')]
    d = ask(tmp_path / 'b')
    assert d['answer'] == 'yes' and only(d)['reasons'] == ['the version of the agent changed too']
    assert ('version', 'agent_version', '1.0.4', '1.1.0', 'between') in switches(d)
    assert only(ask(tmp_path / 'c'))['reasons'] == ['the version of the agent is not recorded for many calls']


def test_a_hermes_setting_that_could_not_be_read_is_unknown_from_then_on(tmp_path):
    look(tmp_path, range(FIRST - 3, MIDDLE), LOW)
    look(tmp_path, range(MIDDLE, D - 7), HIGH)
    look(tmp_path, range(D - 7, D), b'\xff\xfe\x00bad')
    world(tmp_path, passed=(1, 1), days=DAYS)
    d = ask(tmp_path)
    s = only(d)['settings']['compression.threshold']
    assert 40 < s['after']['not_recorded'] < 60 and s['changed'] is True
    assert [c['name'] for c in d['changes']] == ['compression.threshold']  # not readable is not a change


def test_a_hermes_setting_nobody_looked_at_for_days_may_have_changed_on_any_of_them(tmp_path):
    look(tmp_path, [FIRST - 3], LOW)
    look(tmp_path, [D - 2], HIGH)
    world(tmp_path, passed=(1, 1), days=DAYS)
    c = only(ask(tmp_path))
    assert c['settings']['compression.threshold']['before']['not_recorded'] == 100.0 and 'compression.threshold' in c['not_known']


def test_several_agents_are_each_judged_by_themselves_as_with_profile(home):
    work(home, 'bot')
    work(home, 'codex', new={**NEW, 'version': '1.3.0'})
    d = ask(home)
    assert {c['profile']: c['answer'] for c in d['configuration']} == {'agent:bot': 'yes', 'agent:codex': 'cannot_tell'}
    for c in d['configuration']:
        assert only(ask(home, only=[c['profile']])) == c


# ---- what is read, and what is not -------------------------------------------------------------------------------------

def setups(home, agent):
    return [json.loads(x) for x, in sql(sdk.ledger_path(home, agent), 'SELECT setup FROM setups JOIN requests ON setup_id = id')]


def test_claude_code_servers_instructions_and_mode_are_kept_as_a_count_a_keyed_hash_and_a_word(home):
    ledger = work(home, 'claude-code', dict(OLD, mode='auto', servers=2, memory=' one'), dict(OLD, mode='acceptEdits', servers=3, memory=' two'))
    c = only(ask(home))
    assert c['answer'] == 'yes' and c['changed'] == ['instructions', 'mcp_servers', 'permission_mode'], c
    values = {name: [*s['before']['percent'], *s['after']['percent']] for name, s in c['settings'].items()}
    assert values['mcp_servers'] == ['2', '3'] and values['permission_mode'] == ['auto', 'acceptEdits']
    one, two = values['instructions']
    assert one != two and all(v.startswith('other-') and len(v) == 14 for v in (one, two))
    history.roll(ledger, now=T)
    for path in ledger.parent.iterdir():
        assert SECRET.encode() not in path.read_bytes(), path.name
    key = ledger.with_name(sdk.SETUP_KEY)
    assert len(key.read_bytes()) == 32 and (os.name != 'posix' or key.stat().st_mode & 0o077 == 0)


@pytest.mark.parametrize('agent, field, name', [
    ('opencode', 'mode', 'mode'), ('opencode', 'effort', 'effort'), ('codex', 'mode', 'permission_mode')])
def test_a_word_a_person_may_have_chosen_is_hashed_and_free_text_never_loses_a_call(home, agent, field, name):
    work(home, agent, dict(OLD, **{field: f'{SECRET} my own words'}), dict(OLD, **{field: 'x' * 5000}))
    values = {s[name] for s in setups(home, agent)}
    assert len(values) == 2 and all(v.startswith('other-') and len(v) == 14 for v in values)
    assert only(ask(home))['changed'] == [name]


def test_values_in_another_shape_are_left_out(home):
    work(home, 'codex', dict(effort=['high'], version=f'1.0 {SECRET}', window='big'), dict(effort=3, version={'a': 1}, window=2**40))
    assert {tuple(s) for s in setups(home, 'codex')} == {('permission_mode', 'sandbox')}


def test_a_dry_run_makes_no_key(home):
    work(home, 'claude-code', dict(OLD, memory=' one'), OLD)
    out = claudecode.ingest(home / 'claude' / 'projects', home / 'elsewhere', dry_run=True)
    assert out['calls'] == 4 * N + 2 and not (home / 'elsewhere').exists()


def test_reading_the_files_again_fills_in_the_setup_of_calls_an_earlier_version_recorded(home):
    ledger = work(home, 'claude-code')
    sql(ledger, 'UPDATE requests SET setup_id = NULL')
    history.roll(ledger, now=T)
    assert only(ask(home))['settings']['agent_version']['before']['not_recorded'] == 100.0
    assert claudecode.ingest(home / 'claude' / 'projects', home)['written'] == 0
    history.roll(ledger, now=T)
    assert only(ask(home))['answer'] == 'yes'


def test_calls_too_old_for_the_ledger_leave_their_setup_in_the_history_only(home, monkeypatch):
    later = T + 77 * DAY  # 90 days are kept: the first period is over, most of the second is not
    monkeypatch.setattr(time, 'time', lambda: float(later))
    WORK['claude-code'](home, (OLD, NEW))
    ledger = sdk.ledger_path(home, 'claude-code')
    assert {s['effort'] for s in setups(home, 'claude-code')} == {'medium'}
    assert sql(ledger, 'SELECT sum(calls) FROM setups') == sql(ledger, 'SELECT count(*) FROM requests')
    effort = only(ask(home, now=T))['settings']['effort']
    assert (effort['before']['percent'], effort['after']['percent']) == ({'high': 100.0}, {'medium': 100.0})


# ---- an SDK agent ------------------------------------------------------------------------------------------------------

def test_an_sdk_agent_states_its_configuration_version_and_the_sdk_reports_as_the_command_does(home, capsys):
    ledger = work(home, 'bot', dict(version='1.2.3', config='sha-a1'), dict(version='1.2.3', config='sha-b2'))
    d = sdk.history(home, profile='agent:bot', days=DAYS, store=home / 'none.json')
    assert only(d)['answer'] == 'yes' and switches(d) == [('setting', 'config_version', 'sha-a1', 'sha-b2', 'between')]
    shown = json.loads(run(capsys, 'history', '--json', '--home', home, '--profile', 'agent:bot', '--days', DAYS, '--store', home / 'none.json'))
    assert shown == json.loads(json.dumps(d))
    assert not history.path_of(ledger).exists()  # reading writes nothing
    assert sdk.update_history(home) == {'agent:bot': 'updated'} and history.path_of(ledger).exists()
    for bad in (6, 181, 7.0, True, None):
        with pytest.raises(ValueError):
            sdk.history(home, days=bad)


def test_an_sdk_ledger_is_aggregated_like_the_others(home):
    """The same calls through the SDK and through an ingest give the same sums and the same answer."""
    work(home, 'bot')
    work(home, 'codex')
    a, b = (ask(home, only=[f'agent:{x}']) for x in ('bot', 'codex'))
    keys = ('calls', 'weighted', 'weighted_bounds', 'cache_read_share')
    for side in ('before', 'after'):
        assert [a['periods'][side][k] for k in keys] == [b['periods'][side][k] for k in keys]
    assert a['cost']['rel'] == b['cost']['rel'] and a['verdict'] == b['verdict'] and a['daily'] == b['daily']


def test_an_sdk_agent_that_names_another_project_or_none_gets_no_answer(home):
    work(home, 'bot', new=dict(NEW, project='beta'))
    assert any('project mix shifted' in r for r in only(ask(home))['reasons'])
    other = home / 'other'
    work(other, 'bot', dict(OLD, project=None), dict(NEW, project=None))
    c = only(ask(other))
    assert c['answer'] == 'cannot_tell' and any('project of these calls is not recorded' in r for r in c['reasons'])


def test_setup_fields_are_short_identifiers_and_a_rejection_never_repeats_one():
    event = dict(agent='bot', event_id='e', outcome='success', started_at=1)
    assert sdk.validate(dict(event, config_version='sha-a1', mcp_servers=3))['config_version'] == 'sha-a1'
    for bad in (dict(config_version=f'{SECRET} two words'), dict(agent_version='v' * 65), dict(effort=3), dict(mcp_servers='3'), dict(project='a b')):
        with pytest.raises(ValueError) as error:
            sdk.validate({**event, **bad})
        assert SECRET not in str(error.value)


# ---- where a change falls ----------------------------------------------------------------------------------------------

def test_a_change_is_placed_in_its_period_and_a_value_among_others_is_first_and_last_seen():
    by_day = {1: dict(a=5), 2: dict(a=5), 3: dict(b=5), 4: dict(b=4, c=1), 5: dict(b=5)}
    assert history._switches(by_day, {'a', 'b', 'c'}) == [(2, 3, 'a', 'b'), (3, 4, None, 'c'), (4, 5, 'c', None)]
    assert history._switches(by_day, {'a', 'b'}) == [(2, 3, 'a', 'b')]
    assert [history._when(2, 3, middle) for middle in (2, 3, 4)] == ['later', 'between', 'earlier']
    assert history._when(2, None, 3) == history._when(None, 3, 3) == 'between'


@pytest.mark.parametrize('before, after, says', [
    (({'a': 100}, 0), ({'a': 100}, 0), False), (({'a': 100}, 0), ({'a': 84, 'b': 16}, 0), True), (({'a': 90}, 10), ({'a': 95}, 5), False),
    (({'a': 80}, 20), ({'a': 100}, 0), None), (({'a': 80}, 20), ({'b': 100}, 0), True), (({}, 100), ({'a': 100}, 0), None),
    (({}, 100), ({}, 100), None)])
def test_calls_of_unknown_value_can_leave_a_change_open_but_not_hide_or_make_one(before, after, says):
    assert history._moved(before, after) is says


# ---- the store ---------------------------------------------------------------------------------------------------------

# format 1, frozen: do not edit
V1 = '''CREATE TABLE meta (name TEXT PRIMARY KEY, value) WITHOUT ROWID;
CREATE TABLE day (day INTEGER PRIMARY KEY, calls INTEGER NOT NULL, live INTEGER NOT NULL, sig TEXT, seen BLOB, gone BLOB,
    compressions INTEGER NOT NULL, rebuilt INTEGER NOT NULL, kept INTEGER NOT NULL, silent INTEGER NOT NULL);
CREATE TABLE usage (day INTEGER NOT NULL, session TEXT, model TEXT, kind TEXT NOT NULL, outcome TEXT NOT NULL,
    transcript INTEGER NOT NULL, known INTEGER NOT NULL, calls INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
    cached_input_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER);
CREATE INDEX usage_day ON usage(day);
CREATE TABLE session (id TEXT PRIMARY KEY, seen REAL NOT NULL, project TEXT, parent TEXT, started REAL, last REAL,
    calls INTEGER, messages INTEGER) WITHOUT ROWID;
CREATE TABLE gap (first INTEGER, last INTEGER, why TEXT, calls INTEGER, PRIMARY KEY (first, last, why)) WITHOUT ROWID;
CREATE TABLE config (day INTEGER, key TEXT, value TEXT, PRIMARY KEY (day, key)) WITHOUT ROWID;'''


def as_v1(path):
    """The store at `path` as format 1 wrote it: its tables from the frozen text, its rows as they are."""
    with closing(sqlite3.connect(path)) as db:
        kept = {t: db.execute(f'SELECT * FROM {t}').fetchall() for t in ('meta', 'day', 'usage', 'session', 'gap', 'config')}
    path.unlink()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(V1)
        for t, rows in kept.items():
            if rows:
                db.executemany(f"INSERT INTO {t} VALUES ({','.join('?' * len(rows[0]))})", rows)
        db.execute(f'PRAGMA application_id = {0x54534831}')
        db.execute('PRAGMA user_version = 1')


def test_a_store_of_format_1_is_read_as_it_is_and_upgraded_by_the_next_update(tmp_path):
    world(tmp_path, passed=(1, 1), days=DAYS)
    roll(tmp_path)
    prune(tmp_path / 'tokenscope' / 'ledger.sqlite3')
    roll(tmp_path)
    expected = ask(tmp_path)
    as_v1(store(tmp_path))
    before = store(tmp_path).read_bytes()
    shown = ask(tmp_path)
    assert store(tmp_path).read_bytes() == before and dict(shown, store=0) == dict(expected, store=0) and shown['answer'] == 'yes'
    roll(tmp_path)
    assert sql(store(tmp_path), 'PRAGMA user_version') == [(history.VERSION,)] and gaps(tmp_path) == {}
    assert dict(ask(tmp_path), store=0) == dict(expected, store=0)


def test_setups_stay_when_a_day_loses_rows_and_are_never_counted_twice(home):
    def record(ids, version):
        sdk.record_many([dict(agent='bot', event_id=f'e{i}', outcome='success', started_at=T - DAY + i, session_id='s', config_version=version)
                         for i in ids], home)
    ledger = sdk.ledger_path(home, 'bot')
    record(range(4), 'one')
    for now in (T, T + 60):
        history.roll(ledger, now=now)
    prune(ledger, 'rowid < 3')
    record(range(4, 6), 'two')
    for now in (T + 120, T + 180):
        history.roll(ledger, now=now)
        assert sql(history.path_of(ledger), 'SELECT value, calls FROM setup ORDER BY value') == [('one', 4), ('two', 2)]


def test_a_version_for_every_call_stays_within_the_limits_and_reads_as_unknown(home, monkeypatch):
    ledger = sdk.ledger_path(home, 'bot')
    sdk.record_many([dict(agent='bot', event_id=f'{d}-{i}', outcome='success', started_at=T - d * DAY + i, session_id='s',
                          config_version='main' if i < 50 else f'{i:064}') for d in range(1, 25) for i in range(200)], home)
    history.roll(ledger, now=T)
    path = history.path_of(ledger)
    assert sql(path, 'SELECT max(n) FROM (SELECT count(*) AS n FROM setup GROUP BY day, key)') == [(history.MAX_VALUES,)]
    assert sql(path, "SELECT min(calls) FROM setup WHERE value = 'main'") == [(50,)]
    assert only(ask(home, days=7))['settings']['config_version']['after']['not_recorded'] > 50
    full = path.stat().st_size
    monkeypatch.setattr(history, 'MAX_BYTES', full // 2)
    history.roll(ledger, now=T)
    assert path.stat().st_size <= full // 2
    assert sql(path, 'SELECT min(day) FROM setup') == sql(path, 'SELECT min(day) FROM day') != [(D - 24,)]


def test_the_ledger_drops_a_setup_with_its_call(home):
    now, ledger = time.time(), sdk.ledger_path(home, 'bot')
    sdk.record(dict(agent='bot', event_id='a', outcome='success', started_at=now, config_version='one'), home)
    sql(ledger, 'UPDATE request_receipts SET retain_until = 1')
    sdk.record(dict(agent='bot', event_id='b', outcome='success', started_at=now, config_version='two'), home)
    assert sql(ledger, 'SELECT setup, calls FROM setups') == [('{"config_version":"two"}', 1)]


def test_a_project_an_sdk_event_names_is_stored_as_a_keyed_hash(home):
    ledger = work(home, 'bot')
    history.roll(ledger, now=T)
    stored = {p for p, in sql(history.path_of(ledger), 'SELECT project FROM session')}
    assert len(stored) == 1 and all(re.fullmatch('[0-9a-f]{8}:[0-9a-f]{12}', p) for p in stored)
