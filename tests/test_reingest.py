"""What an ingest stores follows from the agent's files and the clock, never from how often it ran (#193)."""
import json
import os
import sqlite3
import time
from contextlib import closing

import pytest

from test_json_schemas import SCHEMAS, check
from tokenscope import claudecode, codex, core, dashboard_data, health, history, hookrun, opencode, sdk
from tokenscope.cli import main
from tokenscope.observer import Observer

DAY = 86400
AGENTS = ('claude-code', 'codex', 'opencode')
FLAG = {'claude-code': '--claude-dir', 'codex': '--codex-dir', 'opencode': '--opencode-dir'}
MODULE = {'claude-code': claudecode, 'codex': codex, 'opencode': opencode}
START = (int(time.time()) // DAY) * DAY + 43200.0  # noon UTC


@pytest.fixture
def clock(monkeypatch):
    now = [START]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    return now


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + f'.{int(t % 1 * 1000):03d}Z'


def files(agent, root, sessions):
    """The agent's own files, one session per name in ``sessions`` {name: start times of its calls}."""
    root.mkdir(parents=True, exist_ok=True)
    for name, times in sessions.items():
        if agent == 'opencode':
            with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS session_message (id TEXT, session_id TEXT, type TEXT, data TEXT)')
                db.executemany("INSERT INTO session_message VALUES (?, ?, 'assistant', ?)", [
                    (f'{name}-{i}', name, json.dumps({
                        'time': {'created': t * 1000, 'completed': t * 1000 + 900}, 'model': {'providerID': 'p', 'id': 'm'}, 'finish': 'stop',
                        'tokens': {'input': 90, 'output': 5, 'reasoning': 0, 'cache': {'read': 10, 'write': 0}}})) for i, t in enumerate(times)])
            continue
        if agent == 'claude-code':
            path = root / 'projects' / 'p' / f'{name}.jsonl'
            lines = [{'type': 'assistant', 'sessionId': name, 'timestamp': iso(t), 'requestId': f'{name}-r{i}', 'message': {
                'id': f'{name}-m{i}', 'model': 'm', 'content': [], 'usage': {
                    'input_tokens': 90, 'cache_read_input_tokens': 10, 'cache_creation_input_tokens': 0, 'output_tokens': 5}}}
                for i, t in enumerate(times)]
        else:
            path = root / 'sessions' / f'rollout-{name}.jsonl'
            lines = [{'timestamp': iso(times[0]), 'type': 'session_meta', 'payload': {'id': name, 'model_provider': 'p'}}] + [
                {'timestamp': iso(t), 'type': 'token_usage_record', 'payload': {
                    'thread_id': name, 'response_id': f'r{i}', 'model': 'm', 'usage': {
                        'input_tokens': 100, 'cached_input_tokens': 10, 'cache_write_input_tokens': 0, 'output_tokens': 5}}}
                for i, t in enumerate(times)]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(map(json.dumps, lines)) + '\n', encoding='utf-8')
        os.utime(path, (times[-1], times[-1]))
    return root


def spread(days_ago, n=30):
    return [START - days_ago * DAY - 7200 + i for i in range(n)]


def ingest(capsys, agent, root, home, *args):
    assert main(['ingest', agent, FLAG[agent], str(root), '--home', str(home), '--json', *args]) == 0
    return json.loads(capsys.readouterr().out)


def report(capsys, home, *args):
    assert main([*args, '--home', str(home), '--json']) == 0
    return json.loads(capsys.readouterr().out)


def calls(capsys, home, days):
    return report(capsys, home, 'models', '--days', str(days))['calls']


def stored(home, agent, columns='event_id, started_at'):
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        return db.execute(f'SELECT {columns} FROM requests ORDER BY started_at, event_id').fetchall()


@pytest.mark.parametrize('agent', AGENTS)
def test_unchanged_files_give_the_same_totals_however_often_they_are_read(tmp_path, capsys, clock, agent):
    times = {'ancient': spread(120, 5), 'old': spread(20), 'new': spread(0)}
    root, home = files(agent, tmp_path / 'files', times), tmp_path / 'home'
    first = ingest(capsys, agent, root, home)
    assert (first['calls'], first['written'], first['duplicates']) == (60, 60, 0)
    assert first['skipped']['older_than_kept'] == 5  # said, and not a duplicate
    # every step: the clock moves on, one kind of ingest runs, and the totals are those of the files and the clock alone
    steps = [(0, ()), (0.05, ()), (3, ('--since', '2')), (8, ()), (8, ()), (8.1, ('--since', '2')), (8.1, ()), (16, ('--since', '30')),
             (16, ()), (40, ('--since', '2')), (40, ()), (69, ()), (69, ()), (75, ('--since', '2')), (75, ()), (75, ()), (89, ())]
    for passed, args in steps:
        clock[0] = START + passed * DAY
        out = ingest(capsys, agent, root, home, *args)
        assert out['written'] == 0, (passed, args)
        everything = [t for ts in times.values() for t in ts]
        for days in (1, 7, 30, 90):
            assert calls(capsys, home, days) == sum(t >= clock[0] - days * DAY for t in everything), (passed, args, days)
    assert len(stored(home, agent)) == 30  # those of 20 days before the start are over 90 days old by now
    clock[0] = START + 120 * DAY  # the same for an agent that is no longer used
    ingest(capsys, agent, root, home)
    assert stored(home, agent) == []
    assert ingest(capsys, agent, root, home)['written'] == 0


@pytest.mark.parametrize('agent', AGENTS)
def test_calls_are_added_and_then_stay_with_only_the_short_ingest(tmp_path, capsys, clock, agent):
    root, home = files(agent, tmp_path / 'files', {'old': spread(20)}), tmp_path / 'home'
    ingest(capsys, agent, root, home)
    files(agent, root, {'new': spread(0)})
    clock[0] += 60
    assert ingest(capsys, agent, root, home, '--since', '2')['written'] == 30
    for passed in (8, 8, 16):
        clock[0] = START + passed * DAY
        ingest(capsys, agent, root, home, '--since', '2')
        assert calls(capsys, home, 90) == 60


@pytest.mark.parametrize('case, last', [('files only', 90), ('a live call beside them', 7), ('a live call long ago', 30),
                                        ('an earlier version', 17), ('an earlier version, with a live call', 10),
                                        ('a shorter time before', 1), ('cut when full', 1)])
def test_calls_the_history_never_saw_are_a_gap_as_far_as_calls_were_deleted(tmp_path, capsys, clock, monkeypatch, case, last):
    """#210: the gap ended 7 days ago, when calls of other sources go, and so took in days whose calls are all there."""
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    root, home = files('codex', tmp_path / 'files', {'old': spread(89, 2), 'new': spread(0, 2)}), tmp_path / 'home'
    path = sdk.ledger_path(home, 'codex')

    def live():
        sdk.record(dict(agent='codex', event_id=f'otel-{clock[0]}', outcome='success', started_at=clock[0]), home)
    ingest(capsys, 'codex', root, home)
    if case == 'a live call long ago':
        live()
    clock[0] = START + 20 * DAY
    if case.startswith('an earlier version'):  # it says nothing about files, and deletes 7 days after the receipt
        if case.endswith('live call'):
            live()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DELETE FROM ledger_meta')
    if case == 'a shorter time before':
        monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(DAY))
    ingest(capsys, 'codex', root, home)
    if case == 'a shorter time before':
        monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', 'default')  # without it the ledger's own setting stays
    clock[0] = START + 30 * DAY
    if case == 'a live call beside them':
        live()
    if case == 'cut when full':
        files('codex', root, {'big': [START + 29 * DAY + i for i in range(2000)]})
        monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(core.MIN_LEDGER_BYTES))
    ingest(capsys, 'codex', root, home)
    monkeypatch.delenv('TOKENSCOPE_HISTORY')
    assert history.update(home) == [('agent:codex', 'updated')]
    with closing(sqlite3.connect(history.path_of(path))) as db:
        (first, end), = db.execute("SELECT first, last FROM gap WHERE why = 'pruned'")
    assert (first, history.day_of(clock[0]) - end) == (0, last)


@pytest.mark.parametrize('agent', AGENTS)
def test_the_first_read_still_gives_old_calls_to_the_daily_history(tmp_path, capsys, clock, agent):
    root, home = files(agent, tmp_path / 'files', {'ancient': spread(500, 3), 'old': spread(200, 7), 'new': spread(2, 4)}), tmp_path / 'home'
    ingest(capsys, agent, root, home)
    assert len(stored(home, agent)) == 4
    store = history.path_of(sdk.ledger_path(home, agent))

    def days():
        with closing(sqlite3.connect(store)) as db:
            return dict(db.execute('SELECT day, calls FROM day')), {why for why, in db.execute('SELECT why FROM gap')}

    old, new = history.day_of(START - 200 * DAY), history.day_of(START - 2 * DAY)
    assert days()[0] == {old: 7, new: 4}
    for passed in (0.1, 1, 9, 95):  # nothing is counted twice, and no deleted row is one the history never saw
        clock[0] = START + passed * DAY
        ingest(capsys, agent, root, home)
        assert history.update(home, max_age=0) == [(f'agent:{agent}', 'updated')]
        assert days()[0] == {old: 7, new: 4}
        assert not days()[1] & {'pruned', 'replaced', 'late'}
    assert stored(home, agent) == []


def test_without_a_history_old_calls_never_reach_the_ledger(tmp_path, capsys, clock, monkeypatch):
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    root, home = files('codex', tmp_path / 'files', {'old': spread(200, 7), 'new': spread(2, 4)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    assert len(stored(home, 'codex')) == 4
    assert not history.path_of(sdk.ledger_path(home, 'codex')).exists()
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db:
        assert db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchall() == []


@pytest.mark.parametrize('agent', AGENTS)
def test_a_ledger_of_0_10_0_gets_its_calls_back_once(tmp_path, capsys, clock, agent, monkeypatch):
    """0.10.0 kept rows for 7 days from their receipt. Its Codex checkpoint names every file as read."""
    root, home = files(agent, tmp_path / 'files', {'old': spread(20), 'new': spread(0)}), tmp_path / 'home'
    ingest(capsys, agent, root, home)
    path = sdk.ledger_path(home, agent)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM ledger_meta WHERE name = 'files'")
        db.execute('UPDATE request_receipts SET retain_until = ?', (START + 7 * DAY,))
        gone = db.execute('SELECT event_id FROM requests WHERE started_at < ?', (START - DAY,)).fetchall()
        core.prune(db, gone[:20])
    clock[0] = START + 9 * DAY
    seen = []
    real = main
    monkeypatch.setattr('tokenscope.cli.main', lambda argv, **kw: seen.append(argv) or real([*argv, FLAG.get(agent), str(root)], **kw))
    if agent in hookrun.AGENTS:  # a plugin that asks for recent days gets one full read
        monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
        for _ in range(2):
            hookrun.run_ingest(type('Args', (), dict(agent=agent, since=2)))
        assert seen == [['ingest', agent], ['ingest', agent, '--since', '2']]
    else:
        ingest(capsys, agent, root, home)
    capsys.readouterr()
    for _ in range(3):
        assert calls(capsys, home, 30) == 60
        assert ingest(capsys, agent, root, home)['written'] == 0
    clock[0] = START + 60 * DAY
    assert ingest(capsys, agent, root, home)['written'] == 0 and calls(capsys, home, 90) == 60


def test_a_row_without_a_start_time_does_not_stop_the_first_ingest_after_the_upgrade(tmp_path, capsys, clock):
    root, home = files('claude-code', tmp_path / 'files', {'s': spread(3)}), tmp_path / 'home'
    ingest(capsys, 'claude-code', root, home)
    with closing(sqlite3.connect(sdk.ledger_path(home, 'claude-code'))) as db, db:
        db.execute("DELETE FROM ledger_meta WHERE name = 'files'")
        db.execute('UPDATE requests SET started_at = NULL WHERE rowid = 1')
    assert ingest(capsys, 'claude-code', root, home)['duplicates'] == 30


def back_to_schema_4(home, agent):
    """The ledger as a version before schema 5 leaves it: that schema, and notes that do not name one."""
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
        notes = json.loads(db.execute("SELECT value FROM ledger_meta WHERE name = 'files'").fetchone()[0])
        notes.pop('schema', None)
        db.execute("UPDATE ledger_meta SET value = ? WHERE name = 'files'", (json.dumps(notes),))
        db.execute('PRAGMA user_version = 4')


@pytest.mark.parametrize('live', [False, True], ids=['', 'a live call first'])
@pytest.mark.parametrize('pruned', [False, True], ids=['kept', 'pruned'])
@pytest.mark.parametrize('agent', AGENTS)
def test_calls_that_0_10_0_added_after_a_newer_version_get_their_90_days(tmp_path, capsys, clock, agent, pruned, live):
    """#229: only the first ingest over a ledger of 0.10.0 corrected its 7 days. A checkpoint names the files as read."""
    root, home = files(agent, tmp_path / 'files', {'old': spread(20)}), tmp_path / 'home'
    ingest(capsys, agent, root, home)
    before = {e for e, _ in stored(home, agent)}
    files(agent, root, {'between': spread(0)})
    ingest(capsys, agent, root, home)
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
        between = [(e,) for e, _ in stored(home, agent) if e not in before]
        db.executemany('UPDATE request_receipts SET retain_until = ? WHERE event_id = ?', [(START + 7 * DAY, e) for e, in between])
        if pruned:
            core.prune(db, between)
    back_to_schema_4(home, agent)
    if live:  # it brings the ledger to the schema of now, and knows nothing of the files
        sdk.record(dict(agent=agent, event_id='otel-1', outcome='success', started_at=clock[0]), home)
    assert not sdk.file_state(home, agent)[1]  # so a plugin that asks for recent days gets a full read
    clock[0] = START + DAY
    assert ingest(capsys, agent, root, home)['written'] == 30 * pruned
    assert sdk.file_state(home, agent)[1]
    for passed in (2, 9, 60):
        clock[0] = START + passed * DAY
        assert ingest(capsys, agent, root, home)['written'] == 0
        assert len([e for e, _ in stored(home, agent) if e != 'otel-1']) == 60
    assert core.LEDGER_SCHEMA_VERSION >= sdk.FILE_SCHEMA > 4  # 0.10.0 refuses the ledger from here on: test_upgrade.py


@pytest.mark.parametrize('ingested', [False, True])
def test_what_an_earlier_version_deleted_since_is_a_gap_in_the_history(tmp_path, capsys, clock, monkeypatch, ingested):
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    root, home = files('codex', tmp_path / 'files', {'old': spread(20)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    path = sdk.ledger_path(home, 'codex')
    with closing(sqlite3.connect(path)) as db, db:
        core.prune(db, db.execute('SELECT event_id FROM requests LIMIT 9').fetchall())
    back_to_schema_4(home, 'codex')
    if ingested:
        (root / 'sessions' / 'rollout-old.jsonl').unlink()
        ingest(capsys, 'codex', root, home)
    monkeypatch.delenv('TOKENSCOPE_HISTORY')
    assert history.update(home) == [('agent:codex', 'updated')]
    with closing(sqlite3.connect(history.path_of(path))) as db:
        assert db.execute("SELECT last FROM gap WHERE why = 'pruned'").fetchall() == [(history.day_of(START - 7 * DAY),)]


@pytest.mark.parametrize('agent', AGENTS)
def test_a_deleted_ledger_is_filled_again(tmp_path, capsys, clock, agent):
    root, home = files(agent, tmp_path / 'files', {'old': spread(20)}), tmp_path / 'home'
    ingest(capsys, agent, root, home)
    sdk.ledger_path(home, agent).unlink()
    assert ingest(capsys, agent, root, home)['written'] == 30


@pytest.mark.parametrize('agent', AGENTS)
def test_an_explicit_retention_wins_and_a_longer_one_brings_calls_back(tmp_path, capsys, clock, agent, monkeypatch):
    root, home = files(agent, tmp_path / 'files', {'old': spread(20), 'mid': spread(5), 'new': spread(0)}), tmp_path / 'home'
    for days, kept in ((7, 60), (7, 60), (2, 30), (2, 30), (30, 90), (7, 60)):
        monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(days * DAY))
        clock[0] += 60
        ingest(capsys, agent, root, home)
        assert len(stored(home, agent)) == kept, days
    monkeypatch.setenv('TOKENSCOPE_STUDY', '1')  # a study keeps everything
    clock[0] = START + 200 * DAY
    for _ in range(2):
        ingest(capsys, agent, root, home)
        assert len(stored(home, agent)) == 90


@pytest.mark.parametrize('agent', AGENTS)
def test_a_full_ledger_keeps_the_newest_calls_and_says_so(tmp_path, capsys, clock, agent, monkeypatch):
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(700 * 1024))
    monkeypatch.setattr(sdk, 'FILE_BATCH', 100)
    sessions = {f's{d}': spread(d, 40) for d in range(60, -1, -1)}
    root, home = files(agent, tmp_path / 'files', sessions), tmp_path / 'home'
    out = ingest(capsys, agent, root, home)
    kept = stored(home, agent)
    newest = sorted(t for ts in sessions.values() for t in ts)
    assert 100 < len(kept) < 2440 and [t for _, t in kept] == pytest.approx(newest[-len(kept):], abs=0.002)
    assert (out['calls'], out['written'], out['duplicates']) == (len(kept), len(kept), 0)
    assert out['skipped']['ledger_full'] == 2440 - len(kept) and out['ledger_full']['max_bytes'] == 700 * 1024
    assert core.ledger_bytes(sdk.ledger_path(home, agent)) <= 700 * 1024
    for passed, args in ((0.1, ()), (0.2, ('--since', '2')), (1, ()), (9, ())):
        clock[0] = START + passed * DAY
        assert ingest(capsys, agent, root, home, *args)['written'] == 0
        assert stored(home, agent) == kept
    assert main(['ingest', agent, FLAG[agent], str(root), '--home', str(home)]) == 0
    assert 'ledger full: calls from before ' in capsys.readouterr().out
    assert main(['models', '--days', '90', '--home', str(home)]) == 0
    assert f'(agent:{agent}, whose ledger is full)' in capsys.readouterr().out.splitlines()[0]
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(64 * 1024 ** 2))  # a higher limit brings them back
    assert ingest(capsys, agent, root, home)['written'] == 2440 - len(kept)
    assert len(stored(home, agent)) == 2440


def test_new_calls_still_arrive_at_the_limit(tmp_path, capsys, clock, monkeypatch):
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(700 * 1024))
    monkeypatch.setattr(sdk, 'FILE_BATCH', 100)
    root, home = files('codex', tmp_path / 'files', {f's{d}': spread(d, 40) for d in range(30, -1, -1)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    for day in range(1, 25):
        clock[0] = START + day * DAY
        files('codex', root, {f'later{day}': spread(-day, 40)})
        assert ingest(capsys, 'codex', root, home, '--since', '2')['written'] == 40
        times = [t for _, t in stored(home, 'codex')]
        assert times[-40:] == pytest.approx(spread(-day, 40), abs=0.002) and len(times) > 200
    assert ingest(capsys, 'codex', root, home)['written'] == 0
    assert history.update(home, max_age=0) == [('agent:codex', 'updated')]
    with closing(sqlite3.connect(history.path_of(sdk.ledger_path(home, 'codex')))) as db:
        assert db.execute('SELECT sum(calls) FROM day').fetchone() == (55 * 40,)  # what the ledger gave up is in the history


def test_a_lower_limit_shrinks_the_ledger_to_its_newest_calls(tmp_path, capsys, clock, monkeypatch):
    """Deleting rows does not shrink the file by itself."""
    root, home = files('codex', tmp_path / 'files', {'old': spread(20, 2000)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    files('codex', root, {'new': spread(0)})
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(core.MIN_LEDGER_BYTES))
    assert ingest(capsys, 'codex', root, home)['written'] == 30
    kept = [t for _, t in stored(home, 'codex')]
    assert 50 < len(kept) < 2000 and kept == pytest.approx((spread(20, 2000) + spread(0))[-len(kept):], abs=0.002)
    assert core.ledger_bytes(sdk.ledger_path(home, 'codex')) <= core.MIN_LEDGER_BYTES


def test_a_full_ledger_loses_nothing_when_that_would_not_be_right(tmp_path, capsys, clock, monkeypatch):
    """A study keeps its rows, and while a reader pins the log it is not the rows that fill the disk."""
    root, home = files('codex', tmp_path / 'files', {'old': spread(20, 1000)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    files('codex', root, {'new': spread(0, 500)})
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(700 * 1024))
    args = ['ingest', 'codex', '--codex-dir', str(root), '--home', str(home)]
    monkeypatch.setenv('TOKENSCOPE_STUDY', '1')
    assert main(args) == 2 and 'LedgerFull' in capsys.readouterr().err
    monkeypatch.setenv('TOKENSCOPE_STUDY', '0')
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as pin:
        pin.execute('BEGIN')
        pin.execute('SELECT count(*) FROM requests').fetchone()
        monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(2 * 1024 ** 2))  # room for every row, not for a log that cannot be emptied
        monkeypatch.setattr(sdk, 'FILE_BATCH', 50)
        assert main(args, ingest_timeout=0.05) == 2 and 'LedgerFull' in capsys.readouterr().err
        pin.rollback()
    assert len([t for _, t in stored(home, 'codex') if t < START - DAY]) == 1000
    out = ingest(capsys, 'codex', root, home)
    assert 'ledger_full' not in out and len(stored(home, 'codex')) == 1500


def test_live_events_keep_their_seven_days_and_a_twin_stays_with_its_call(tmp_path, capsys, clock):
    """The OTLP receiver and the SDK write to the same ledger and have no file to be read again."""
    root, home = files('claude-code', tmp_path / 'files', {'s': spread(0, 3)}), tmp_path / 'home'
    live = dict(agent='claude-code', outcome='success', provider='anthropic', model='m', input_tokens=100, output_tokens=5)
    sdk.record_many([dict(live, event_id='otlp-twin', request_id='s-r0', started_at=START - 7200),
                     dict(live, event_id='otlp-alone', request_id='req_other', started_at=START - 7200)], home)
    assert ingest(capsys, 'claude-code', root, home)['written'] == 2  # one call is there already
    for passed, count in ((0.1, 4), (8, 3), (8, 3), (9, 3), (40, 3), (91, 0)):
        clock[0] = START + passed * DAY
        ingest(capsys, 'claude-code', root, home)
        ingest(capsys, 'claude-code', root, home)
        assert len(stored(home, 'claude-code')) == count, passed


@pytest.mark.parametrize('way', ['hook', 'observer', 'sdk', *AGENTS])
def test_the_smallest_ledger_limit_has_room_for_the_first_calls(tmp_path, capsys, monkeypatch, way):
    """256 KiB was accepted, and a new ledger refused its first call below 400."""
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(core.MIN_LEDGER_BYTES))
    home, path = tmp_path / 'home', tmp_path / 'home' / 'tokenscope' / 'ledger.sqlite3'
    if way == 'hook':
        assert all(core.record(path, 'post_api_request', {'api_request_id': f'r{i}'}) for i in range(100))
    elif way == 'observer':
        observer = Observer(path)
        for i in range(3):  # at once: it empties the write-ahead log, which counts too, about once a second
            observer.callback('post_api_request')(api_request_id=f'r{i}')
        assert observer.close(timeout=15)
    elif way == 'sdk':
        assert all(sdk.record(dict(agent='bot', event_id=f'e{i}', outcome='success', started_at=START), home) for i in range(100))
    else:
        assert ingest(capsys, way, files(way, tmp_path / 'files', {'s': spread(1, 100)}), home)['written'] == 100
    if way == 'observer':
        assert core.summary(path)['requests'] == 3


def test_a_limit_too_small_for_a_ledger_is_named_and_nothing_is_lost_quietly(tmp_path, capsys, monkeypatch, caplog):
    root, home, value = files('codex', tmp_path / 'files', {'s': spread(0, 3)}), tmp_path / 'home', str(core.MIN_LEDGER_BYTES - 1)
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', value)
    text = f'TOKENSCOPE_MAX_BYTES must be an integer between {core.MIN_LEDGER_BYTES} and '
    event = tmp_path / 'event.json'
    event.write_text(json.dumps(dict(agent='bot', event_id='e', outcome='success', started_at=START)), encoding='utf-8')
    nowhere = [x for a in ('claude-code', 'opencode') for x in (FLAG[a], str(tmp_path / 'none'))]
    for code, args in ((3, ['ingest', 'codex', '--codex-dir', str(root)]), (3, ['record', str(event)]),
                       (0, ['init', '--codex-dir', str(root), *nowhere])):
        assert main([*args, '--home', str(home)]) == code
        err = capsys.readouterr().err
        assert text in err and value not in err
    observer = Observer(tmp_path / 'ledger.sqlite3')
    assert observer.close() and text in caplog.text
    main(['--db', str(tmp_path / 'ledger.sqlite3'), 'doctor'])
    assert text in json.loads(capsys.readouterr().out)['warnings'][0]


WINDOWED = [('models',), ('sessions',), ('trend',), ('projects',), ('waste',), ('tools',), ('whatif',), ('compress-audit',), ('latency',),
            ('anomalies',), ('profile',), ('composition',), ('optimise',)]


@pytest.mark.parametrize('command', WINDOWED, ids=lambda c: c[0])
def test_a_window_longer_than_the_record_is_said_first(tmp_path, capsys, clock, command):
    root, home = files('codex', tmp_path / 'files', {'s': spread(20)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    first = time.strftime('%Y-%m-%d', time.gmtime(START - 20 * DAY))
    assert main([*command, '--days', '40', '--home', str(home)]) == 0
    head = capsys.readouterr().out.splitlines()[0]
    assert head.startswith('DATA PARTIAL: ') and f'but calls are stored only from {first} (agent:codex)' in head
    data = report(capsys, home, *command, '--days', '40')
    assert data['data_trust']['stored_from'] == {'agent:codex': pytest.approx(spread(20)[0], abs=1)}
    assert data['data_trust']['state'] == 'partial'
    if (SCHEMAS / f'{command[0]}.json').exists():
        assert not check(SCHEMAS / f'{command[0]}.json', data)
    if command[0] == 'optimise':
        assert not check(SCHEMAS / 'recommendations.json', data)
    assert report(capsys, home, *command, '--days', '15')['data_trust']['stored_from'] == {}


def test_an_experiment_whose_earlier_period_is_not_all_stored_says_so(tmp_path, capsys, clock):
    root, home, store = files('codex', tmp_path / 'files', {'s': spread(20)}), tmp_path / 'home', ['--store', str(tmp_path / 'e.json')]
    ingest(capsys, 'codex', root, home)
    for name, days in (('long', 15), ('short', 9)):  # its two periods reach back 30 and 18 days
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(START - days * DAY))
        assert main(['experiment', *store, '--home', str(home), 'start', name, '--lever', 'x', '--profile', 'agent:codex', '--from', at]) == 0
        capsys.readouterr()
        assert main(['experiment', *store, '--home', str(home), 'report', name, '--json']) == 0
        found = json.loads(capsys.readouterr().out)['data_trust']
        assert (list(found['stored_from']), found['state']) == ((['agent:codex'], 'partial') if name == 'long' else ([], 'no_known_gaps'))


def test_the_dashboard_is_told_too(tmp_path, capsys, clock):
    root, home = files('codex', tmp_path / 'files', {'s': spread(20)}), tmp_path / 'home'
    ingest(capsys, 'codex', root, home)
    first = time.strftime('%Y-%m-%d', time.gmtime(START - 20 * DAY))
    assert dashboard_data.overview(home, days=90)['stored_from'] == {'agent:codex': first}
    assert dashboard_data.overview(home, days=7)['stored_from'] == {}


def test_a_quiet_week_is_not_a_missing_one(tmp_path, clock):
    """A ledger that deletes by age is complete since then, so silence at the start of a window is no gap."""
    home = tmp_path / 'home'
    event = dict(agent='bot', outcome='success', input_tokens=1, output_tokens=1, cached_input_tokens=0, cache_write_tokens=0)
    sdk.record_many([dict(event, event_id='a', started_at=START)], home)
    clock[0] = START + 12 * DAY
    sdk.record_many([dict(event, event_id='b', started_at=clock[0])], home)  # deletes the first, 12 days old
    assert len(stored(home, 'bot')) == 1
    assert health.trust(home, since=clock[0] - 7 * DAY)['stored_from'] == {}
    assert health.trust(home, since=clock[0] - 30 * DAY)['stored_from'] == {'agent:bot': clock[0] - 7 * DAY}
    assert health.trust(home)['stored_from'] == {}
