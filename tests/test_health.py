"""`tokenscope health` and the data warning reports carry: facts with reasons, unknown stays unknown."""

import json
import os
import sqlite3
import time
from contextlib import closing

import pytest
from test_json_schemas import SCHEMAS, check, write_demo

from tokenscope import core, health, observer, sdk, source_overlap, sources
from tokenscope.cli import main

DAY = 86400
FULL = dict(input_tokens=100, output_tokens=10, cached_input_tokens=50, cache_write_tokens=0)


def ev(event_id, agent='bot', **extra):
    return dict(agent=agent, event_id=event_id, outcome='success', started_at=time.time() - 60, **extra)


def cli(capsys, home, *args):
    assert main([*args, '--home', str(home)]) == 0
    return capsys.readouterr().out


def view(capsys, home):
    data = json.loads(cli(capsys, home, 'health', '--json'))
    assert not check(SCHEMAS / 'health.json', data), check(SCHEMAS / 'health.json', data)
    return data


def test_a_missing_home_is_refused_and_an_empty_one_is_no_data_and_blocked(tmp_path, capsys):
    home = tmp_path / 'absent'
    assert main(['health', '--json', '--home', str(home)]) == 3 and not home.exists()
    assert 'is not there' in capsys.readouterr().err
    home.mkdir()
    data = view(capsys, home)
    assert data['ledgers'] == [] and data['data_trust']['state'] == 'no_data'
    assert data['data_trust']['dropped_events'] is None
    assert data['efficiency_conclusion']['state'] == 'blocked'
    assert not list(home.iterdir())
    assert 'No ledger' in cli(capsys, home, 'health')


@pytest.mark.skipif(os.name == 'nt' or getattr(os, 'geteuid', lambda: 1)() == 0, reason='no folder is closed to this user')
def test_a_home_in_a_folder_that_cannot_be_read_is_said_so(tmp_path, capsys):
    closed = tmp_path / 'closed'
    closed.mkdir(mode=0o000)
    try:
        assert main(['health', '--home', str(closed / 'home')]) == 3
    finally:
        closed.chmod(0o700)
    assert 'is in a folder that cannot be read' in capsys.readouterr().err


def test_empty_ledger_has_no_times_and_no_ingestion(tmp_path, capsys):
    core.connect_writer(tmp_path / 'tokenscope' / 'ledger.sqlite3').close()
    [entry] = view(capsys, tmp_path)['ledgers']
    assert entry['ledger'] == 'readable' and entry['observed_rows'] == 0 and entry['calls_last_24h'] == 0
    assert entry['last_call_at'] is None and entry['last_successful_ingestion_at'] is None


def test_an_accepted_write_is_the_ingestion_time_not_the_call_time(tmp_path, capsys):
    old = time.time() - 30 * 86400
    before = time.time()
    assert sdk.record_many([dict(ev('a', **FULL), started_at=old)], tmp_path)[0] == 1
    [entry] = view(capsys, tmp_path)['ledgers']
    first = entry['last_successful_ingestion_at']
    assert before <= first <= time.time() and entry['last_call_at'] == pytest.approx(old)
    assert entry['calls_last_24h'] == 0
    time.sleep(0.02)
    assert sdk.record_many([dict(ev('a', **FULL), started_at=old)], tmp_path)[0] == 0  # already recorded: still accepted
    assert view(capsys, tmp_path)['ledgers'][0]['last_successful_ingestion_at'] > first
    # a ledger an earlier release wrote has no record: unknown, not the last call's time
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db, db:
        db.execute("DELETE FROM ledger_meta WHERE name = 'last_ingest_at'")
    assert view(capsys, tmp_path)['ledgers'][0]['last_successful_ingestion_at'] is None


def test_the_observer_records_its_writes(tmp_path):
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    obs = observer.Observer(db)
    obs.callback('post_api_request')(api_request_id='r1', started_at=time.time(), usage={})
    assert obs.close()
    assert core.measurement_health(db)['last_successful_ingestion_at'] is not None


def test_mixed_home_names_every_gap(tmp_path, capsys):
    sdk.record_many([ev('a', **FULL), ev('b', input_tokens=5), ev('c', agent='other', **FULL)], tmp_path)
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db, db:
        db.execute("INSERT INTO observer_health VALUES ('dropped', 2)")
    bad = sdk.ledger_path(tmp_path, 'broken')
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b'not a database')
    newer = sdk.ledger_path(tmp_path, 'newer')
    core.connect_writer(newer).close()
    with closing(sqlite3.connect(newer)) as db, db:
        db.execute(f'PRAGMA user_version = {core.LEDGER_SCHEMA_VERSION + 1}')
    data = view(capsys, tmp_path)
    states = {e['name']: e['ledger'] for e in data['ledgers']}
    assert states == {'agent:bot': 'readable', 'agent:broken': 'unavailable', 'agent:newer': 'unsupported_schema',
                      'agent:other': 'readable'}
    trust = data['data_trust']
    assert trust['state'] == 'unreadable' and trust['unreadable_ledgers'] == ['agent:broken']
    assert trust['unknown_usage_calls'] == 1 and trust['calls'] == 3 and trust['dropped_events'] == 2
    broken = next(e for e in data['ledgers'] if e['name'] == 'agent:broken')
    assert broken['observed_rows'] is None and broken['calls_last_24h'] is None
    assert data['recorded_calls_last_24h'] == ['agent:bot', 'agent:other'] and data['agent_liveness'] == 'unknown'
    end = data['efficiency_conclusion']
    assert end['state'] == 'blocked' and 'agent:broken' in end['blockers'][0]
    text = cli(capsys, tmp_path, 'health')
    assert 'agent:broken: unavailable' in text and 'blocker:' in text and 'healthy' not in text.lower()


def test_no_gaps_is_still_not_a_conclusion(tmp_path, capsys):
    sdk.record_many([ev('a', **FULL)], tmp_path)
    data = view(capsys, tmp_path)
    assert data['data_trust']['state'] == 'no_known_gaps' and data['data_trust']['reasons'] == []
    assert data['efficiency_conclusion']['state'] == 'not_established' and data['outcomes'] == 'none'
    assert [c['token_usage'] for c in data['capabilities'].values()] == ['available']


def test_damaged_outcome_store_blocks_as_outcomes_does(tmp_path, capsys):
    sdk.record_many([ev('a', **FULL)], tmp_path)
    (tmp_path / 'tokenscope' / 'outcomes.jsonl').write_text('{torn\n', encoding='utf-8')
    data = view(capsys, tmp_path)
    assert data['outcomes'] == 'damaged' and data['efficiency_conclusion']['state'] == 'blocked'


def test_demo_home_matches_the_schema(tmp_path, capsys):
    write_demo(tmp_path / 'home')
    data = view(capsys, tmp_path / 'home')
    assert data['capabilities']['hermes']['calls'] > 0
    assert sdk.home_health(tmp_path / 'home')['ledgers'] == data['ledgers']


REPORTS = [['today'], ['week'], ['models'], ['sessions'], ['trend'], ['projects'], ['waste'], ['windows'], ['tools'],
           ['whatif'], ['compress-audit'], ['latency'], ['anomalies'], ['profile'], ['composition'], ['optimise'],
           ['check', '--max-day', '999999999']]


@pytest.mark.parametrize('command', REPORTS, ids=lambda c: c[0])
def test_reports_warn_only_when_data_is_partial(tmp_path, capsys, command):
    good, partial = tmp_path / 'good', tmp_path / 'partial'
    began = dict(ev('first', **FULL), started_at=time.time() - 60 * 86400)  # recorded for longer than any window here
    sdk.record_many([began, ev('a', **FULL)], good)
    sdk.record_many([began, ev('a', **FULL), ev('b', input_tokens=5)], partial)
    assert 'DATA ' not in cli(capsys, good, *command)
    seen = 3 if command[0] in ('projects', 'waste', 'tools', 'compress-audit') else 2  # without --days these read everything
    assert f'DATA PARTIAL: 1 of {seen} calls have missing or contradictory usage' in cli(capsys, partial, *command)
    data = json.loads(cli(capsys, partial, *command, '--json'))
    assert data['data_trust']['state'] == 'partial'
    schema = SCHEMAS / ('recommendations.json' if command[0] == 'optimise' else f'{command[0]}.json')
    if schema.exists():
        assert not check(schema, data), check(schema, data)


def test_outcomes_report_carries_the_warning(tmp_path, capsys):
    sdk.record_many([ev('a', session_id='s1', **FULL), ev('b', session_id='s1', input_tokens=5)], tmp_path)
    results = tmp_path / 'results.jsonl'
    results.write_text(json.dumps(dict(id='t1', session_id='s1', passed=True)) + '\n', encoding='utf-8')
    assert 'DATA PARTIAL' in cli(capsys, tmp_path, 'outcomes', '--results', str(results))
    data = json.loads(cli(capsys, tmp_path, 'outcomes', '--results', str(results), '--json'))
    assert data['data_trust']['unknown_usage_calls'] == 1


def test_an_unreadable_ledger_is_named_once_per_report(tmp_path, capsys):
    sdk.record_many([ev('a', **FULL)], tmp_path)
    bad = sdk.ledger_path(tmp_path, 'broken')
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b'not a database')
    out = cli(capsys, tmp_path, 'today')
    assert out.startswith('INCOMPLETE') and 'DATA ' not in out
    data = json.loads(cli(capsys, tmp_path, 'today', '--json'))
    assert data['data_trust']['state'] == 'unreadable'


def test_trust_counts_only_the_window(tmp_path):
    sdk.record_many([dict(ev('old', input_tokens=5), started_at=time.time() - 10 * 86400), ev('new', **FULL)], tmp_path)
    assert health.trust(tmp_path)['unknown_usage_calls'] == 1
    assert health.trust(tmp_path, since=time.time() - 86400) == dict(
        state='no_known_gaps', calls=1, undated_calls=0, unknown_usage_calls=0, dropped_events=None, unreadable_ledgers=[], reasons=[], stored_from={},
        capture={'agent:bot': 'not_checked'})


def test_a_drop_warns_only_windows_it_may_fall_in(tmp_path):
    sdk.record_many([ev('a', **FULL)], tmp_path)
    now = time.time()

    def reasons(since):
        return health.trust(tmp_path, since=since)['reasons']

    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db:
        with db:
            db.execute("INSERT INTO observer_health VALUES ('dropped', 2)")
        assert 'dropped' in reasons(now - 3600)[0]  # an older ledger: when is unknown, so it may be now
        with db:
            core.set_meta(db, {'last_dropped_at': repr(now - 7200)})
    assert reasons(now - 3600) == []
    assert 'dropped' in reasons(now - 86400)[0] and 'dropped' in reasons(None)[0]
    assert health.trust(tmp_path, since=now - 3600)['dropped_events'] == 2  # the count itself stays visible


def test_a_ledger_without_a_drop_or_without_the_time_of_one(tmp_path):
    sdk.record_many([ev('a', **FULL)], tmp_path)
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db:
        with db:
            db.execute("INSERT INTO observer_health VALUES ('dropped', 0)")
        found = health.trust(tmp_path)
        assert (found['dropped_events'], found['reasons'], found['state']) == (0, [], 'no_known_gaps')
        with db:
            db.execute("UPDATE observer_health SET count = 2 WHERE name = 'dropped'")
            db.execute('DROP TABLE ledger_meta')  # an early version: it can be read, and says nothing about when
    found = health.trust(tmp_path, since=time.time() - 3600)
    assert found['unreadable_ledgers'] == [] and found['calls'] == 1 and '2 events were dropped' in found['reasons'][0]


def test_a_window_is_partly_stored_only_when_it_starts_over_a_day_before_the_calls(tmp_path):
    first = time.time() - 5 * DAY
    sdk.record_many([dict(ev('a', **FULL), started_at=first), ev('b', **FULL)], tmp_path)
    for since, short in ((first - DAY, {}), (first - DAY - 1, {'agent:bot': first})):  # the first day of a window may just be quiet
        found = health.trust(tmp_path, since=since)
        assert found['stored_from'] == short and found['state'] == ('partial' if short else 'no_known_gaps')
        assert health.short_only(found) is bool(short) and len(found['reasons']) == len(short)
    found = health.trust(tmp_path, since=first - 1, window=first - 9 * DAY)  # the report reads further back than it counts
    assert found['stored_from'] == {'agent:bot': first} and time.strftime('%Y-%m-%d', time.gmtime(first)) in health.line(found)


def test_a_line_leaves_out_only_the_unreadable_ledger_that_the_report_names_itself():
    found = dict(state='partial', unreadable_ledgers=[], reasons=['x'])
    assert health.line(found, told=True) == health.line(found) == 'DATA PARTIAL: x. See `tokenscope health`.'
    found = dict(state='unreadable', unreadable_ledgers=['a'], reasons=['a could not be read', 'x'])
    assert health.line(found, told=True) == 'DATA PARTIAL: x. See `tokenscope health`.'
    assert health.line(found) == 'DATA UNREADABLE: a could not be read; x. See `tokenscope health`.'
    assert health.line(dict(found, reasons=found['reasons'][:1]), told=True) is None


LEDGER = dict(name='default', ledger='readable', first_call_at=1.0, capture=dict(state='reconciled'))
CLAUDE = dict(LEDGER, name='agent:claude-code')
SOUND = dict(ledgers=[LEDGER], found=dict(calls=5, undated_calls=0, unknown_usage_calls=0, dropped_events=None), store='recorded', overlap=dict(state='none_detected'))


@pytest.mark.parametrize('change, blocks, says', [
    ({}, False, None),
    (dict(ledgers=[LEDGER, dict(name='x', ledger='unavailable', first_call_at=None, capture=None)]), True, 'the ledger of x could not be read'),
    (dict(found=dict(calls=0)), True, 'no call is recorded'), (dict(store='2 torn lines'), True, '2 torn lines'),
    (dict(found=dict(unknown_usage_calls=3)), False, 'contradictory usage: 3'), (dict(found=dict(undated_calls=2)), False, 'no report total: 2'),
    (dict(found=dict(dropped_events=4)), False, 'dropped events, in no report: 4'), (dict(overlap=dict(state='possible_overlap')), False, 'recorded twice'),
    (dict(ledgers=[dict(LEDGER, capture=dict(state='known_gap'))]), False, 'calls that default counted and did not store'),
    (dict(ledgers=[dict(LEDGER, capture=dict(state='not_checked'))]), False, 'not checked for default'),
    (dict(ledgers=[dict(LEDGER, first_call_at=None, capture=dict(state='not_checked'))]), False, None),  # it recorded nothing
    (dict(ledgers=[LEDGER, CLAUDE]), False, 'agent:claude-code never shows failed calls'), (dict(ledgers=[CLAUDE]), False, None),
    (dict(ledgers=[dict(LEDGER, first_call_at=None), CLAUDE]), False, None),
    (dict(store='none'), False, 'no task outcomes are recorded'), (dict(store=None), False, 'were not read here')])
def test_each_thing_that_weakens_a_conclusion_is_named_and_nothing_else(change, blocks, says):
    end = health._conclusion(*{**SOUND, **change, 'found': {**SOUND['found'], **change.get('found', {})}}.values())
    assert end['state'] == ('blocked' if blocks else 'not_established')
    named, others = (end['blockers'], end['limits'])[::1 if blocks else -1]
    assert others == [] and len(named) == bool(says) and (not says or says in named[0])


def test_the_observer_dates_its_drops(tmp_path):
    path = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    obs = observer.Observer(path)
    obs._counts['dropped'] += 1
    before = time.time()
    obs.callback('post_api_request')(api_request_id='r1', started_at=before, usage={})
    assert obs.close()
    with closing(sqlite3.connect(path)) as db:
        assert float(dict(db.execute('SELECT * FROM ledger_meta'))['last_dropped_at']) >= before


@pytest.mark.parametrize('bad', [None, 'yesterday', float('inf'), float('-inf'), -1.0, 1e20, 9e9, time.time() + 86400],
                         ids=['missing', 'text', 'inf', '-inf', 'negative', 'absurd', 'in a later century', 'tomorrow'])
def test_calls_without_a_usable_start_time_are_counted_apart(tmp_path, capsys, bad):
    sdk.record_many([ev('a', **FULL), ev('b')], tmp_path)
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db, db:
        db.execute("UPDATE requests SET started_at = ? WHERE event_id = 'b'", (bad,))
    reason = '1 call has no usable start time, so it is in no period'
    for since in (None, time.time() - 3600, time.time() + 3600):  # the last window holds no dated call
        found = health.trust(tmp_path, since=since)
        dated = 0 if since and since > time.time() else 1
        assert (found['state'], found['calls'], found['undated_calls'], found['unknown_usage_calls']) == ('partial', dated, 1, 1)
        assert found['reasons'] == [reason, f'1 of {dated + 1} calls have missing or contradictory usage']
    data = view(capsys, tmp_path)
    [entry] = data['ledgers']
    assert (entry['observed_rows'], entry['undated_calls'], entry['unknown_usage_calls']) == (2, 1, 1)
    assert entry['calls_last_24h'] == 1 and entry['first_call_at'] == entry['last_call_at']
    text = cli(capsys, tmp_path, 'health')
    assert '1 without a usable start time' in text and reason in text
    for command in (['today'], ['sessions'], ['trend'], ['tools'], ['profile'], ['optimise'], ['latency']):
        assert f'DATA PARTIAL: {reason}' in cli(capsys, tmp_path, *command), command
    assert json.loads(cli(capsys, tmp_path, 'models', '--json'))['data_trust']['undated_calls'] == 1
    assert len(sources.load_attempts(tmp_path)) == len(sources.load_attempts(tmp_path, since=0)) == 1
    assert len(sources.load_latency_rows(tmp_path)) == 1
    assert sources.profile_starts(tmp_path)['agent:bot'] == entry['first_call_at']


def test_a_ledger_of_only_undated_calls_is_partial_not_empty(tmp_path, capsys):
    sdk.record_many([ev('a', **FULL), ev('b', **FULL)], tmp_path)
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'))) as db, db:
        db.execute('UPDATE requests SET started_at = NULL')
    data = view(capsys, tmp_path)
    assert data['data_trust']['state'] == 'partial' and data['data_trust']['calls'] == 0
    assert data['data_trust']['reasons'] == ['2 calls have no usable start time, so they are in no period']
    assert data['ledgers'][0]['first_call_at'] is None and data['ledgers'][0]['undated_calls'] == 2
    assert data['efficiency_conclusion']['blockers'] == ['no call has a usable start time, so there is nothing to compare']
    assert sources.profile_starts(tmp_path) == {}


@pytest.mark.parametrize('within, across, want', [
    (dict(state='none_detected'), dict(state='none_detected'), ('none_detected', 0)), (dict(state='none_detected', truncated=True), dict(state='none_detected'), ('incomplete', 0)),
    (dict(state='none_detected'), dict(state='none_detected', unreadable_ledgers=['p']), ('incomplete', 0)), (OSError(), dict(state='none_detected'), ('incomplete', 0)),
    (dict(state='possible_overlap', truncated=True, ids='ab'), dict(state='possible_overlap', others='c'), ('possible_overlap', 2))])  # c: of a ledger not asked for
def test_a_check_for_duplicates_that_was_cut_short_found_none_only_so_far(tmp_path, monkeypatch, within, across, want):
    core.connect_writer(tmp_path / 'tokenscope' / 'ledger.sqlite3').close()

    def one(db, ids):
        if isinstance(within, OSError):
            raise within
        ids.update(within.get('ids', ()))
        return within

    def all_of_them(path, matched):
        matched.update((str(tmp_path / 'elsewhere'), i) for i in across.get('others', ()))
        return across
    monkeypatch.setattr(source_overlap, 'possible_overlap', one)
    monkeypatch.setattr(source_overlap, 'cross_ledger_overlap', all_of_them)
    readable, broken = dict(name='default', ledger='readable'), dict(name='default', ledger='unavailable')
    got = health._overlap(tmp_path, [readable])
    assert (got['state'], got['rows']) == want
    assert health._overlap(tmp_path, [broken]) == health._overlap(tmp_path, []) == dict(state='not_checked', rows=None)


@pytest.mark.parametrize('capture, text', [
    (None, 'unknown'), (dict(sessions=None), 'not checked, it has no total of tokens to compare with'),
    (dict(state='reconciled'), 'yes, by its own totals (3 sessions)'), (dict(state='not_checked', sessions_not_checked=2), 'not checked; 2 sessions not compared'),
    (dict(state='known_gap', sessions_with_gap=1), 'no, 1 of 3 sessions used more by its own totals: how much is not known'),
    (dict(state='known_gap', sessions_with_gap=1, missing_tokens=dict(input_tokens=1200, output_tokens=0)),
     'no, 1 of 3 sessions used more by its own totals: 1,200 input and 0 output tokens')])
def test_whether_all_calls_were_recorded_is_said_in_words(capture, text):
    whole = dict(state='reconciled', sessions=3, sessions_with_gap=0, sessions_not_checked=0, sessions_partly_stored=0, missing_tokens=None)
    assert health._captured(capture and {**whole, **capture}) == text
