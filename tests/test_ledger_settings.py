"""The retention time and the size limit belong to the ledger: a process without the variables, such as a hook, cuts nothing (#232).
So does a study (#245)."""
import json
import sqlite3
import time
from contextlib import closing

import pytest

from test_reingest import AGENTS, DAY, FLAG, START, clock, files, ingest, spread, stored  # noqa: F401 - clock is a fixture
from tokenscope import core, health, hookrun, refresh, sdk
from tokenscope.cli import main
from tokenscope.observer import Observer

YEAR = 365 * DAY
VARIABLES = {'hook': {'claude-code': 'CLAUDE_CONFIG_DIR', 'codex': 'CODEX_HOME', 'opencode': 'OPENCODE_DATA_DIR'}}


def run(way, capsys, monkeypatch, agent, root, home):
    """One write to the ledger by a process without the variables."""
    if way == 'ingest':
        ingest(capsys, agent, root, home)
    elif way == 'short ingest':
        ingest(capsys, agent, root, home, '--since', '2')
    elif way == 'hook':
        monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
        monkeypatch.setenv(VARIABLES[way][agent], str(root))
        hookrun.run_ingest(type('Args', (), dict(agent=agent, since=2)))
    elif way == 'automatic':
        monkeypatch.setattr(core, 'WRITER_TIMEOUT', core.WRITER_TIMEOUT)  # it raises this for its own process
        refresh.child([agent, str(home), str(root)])
    elif way == 'sdk':
        sdk.record(dict(agent=agent, event_id=f'otel-{clock_id()}', outcome='success', started_at=time.time()), home)
    elif way == 'observer':
        observer = Observer(sdk.ledger_path(home, agent))
        observer.callback('post_api_request')(api_request_id=f'live-{clock_id()}')
        assert observer.close(timeout=15)
    capsys.readouterr()


def clock_id():
    return f'{time.time():.0f}'


def own(home, agent):
    return [e for e, _ in stored(home, agent) if e.startswith(sdk.FILE_IDS[agent])]


def forget_settings(home, agent, notes=True):
    """What a version that stored no settings leaves; without ``notes``, nor anything about the files, as 0.10.0."""
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
        db.execute("DELETE FROM ledger_meta WHERE name = 'settings' OR name = 'files' AND ?", (not notes,))


@pytest.mark.parametrize('way', ['ingest', 'short ingest', 'hook', 'automatic', 'sdk', 'observer'])
@pytest.mark.parametrize('agent', AGENTS)
def test_a_run_without_the_retention_variable_keeps_what_is_stored(tmp_path, capsys, clock, monkeypatch, agent, way):  # noqa: F811
    root, home = files(agent, tmp_path / 'files', {'old': spread(300), 'mid': spread(120), 'new': spread(1)}), tmp_path / 'home'
    monkeypatch.setenv(core.RETENTION, str(YEAR))
    ingest(capsys, agent, root, home)
    monkeypatch.delenv(core.RETENTION)
    for passed in (0.1, 0.2, 8, 40):
        clock[0] = START + passed * DAY
        run(way, capsys, monkeypatch, agent, root, home)
        assert len(own(home, agent)) == 90, passed
    assert sdk.file_state(home, agent)[1]  # the same settings as before, so nothing has to be read again
    clock[0] = START + 70 * DAY  # the year ends as it would have
    ingest(capsys, agent, root, home)
    assert len(own(home, agent)) == 60


@pytest.mark.parametrize('agent', AGENTS)
def test_only_a_value_that_is_set_gives_calls_up_and_default_goes_back(tmp_path, capsys, clock, monkeypatch, agent):  # noqa: F811
    root, home = files(agent, tmp_path / 'files', {'old': spread(300), 'mid': spread(60), 'new': spread(1)}), tmp_path / 'home'
    for value, kept in ((YEAR, 90), (None, 90), (30 * DAY, 30), (None, 30), (YEAR, 90), (None, 90), ('default', 60), (None, 60)):
        clock[0] += 60
        if value is None:
            monkeypatch.delenv(core.RETENTION)
        else:
            monkeypatch.setenv(core.RETENTION, str(value))
        ingest(capsys, agent, root, home)
        assert len(stored(home, agent)) == kept, value
    monkeypatch.setenv(core.RETENTION, str(YEAR))  # the SDK stores what it was given, and the next ingest goes by it
    sdk.record(dict(agent=agent, event_id='otel-1', outcome='success', started_at=clock[0]), home)
    monkeypatch.delenv(core.RETENTION)
    ingest(capsys, agent, root, home)
    assert len(own(home, agent)) == 90


@pytest.mark.parametrize('agent', AGENTS)
def test_a_run_without_the_size_variable_keeps_what_is_stored(tmp_path, capsys, clock, monkeypatch, agent):  # noqa: F811
    monkeypatch.setattr(core, 'DEFAULT_LEDGER_BYTES', 700 * 1024)
    root, home = files(agent, tmp_path / 'files', {f's{d}': spread(d, 40) for d in range(40, 0, -1)}), tmp_path / 'home'
    monkeypatch.setenv(core.MAX_BYTES, str(8 * 1024**2))
    ingest(capsys, agent, root, home)
    monkeypatch.delenv(core.MAX_BYTES)
    for way in ('ingest', 'hook', 'automatic', 'sdk'):
        clock[0] += 60
        files(agent, root, {f'later-{way}'.replace(' ', ''): spread(0, 2)})
        run(way, capsys, monkeypatch, agent, root, home)
    assert len(own(home, agent)) == 1606
    monkeypatch.setenv(core.MAX_BYTES, 'default')  # a smaller limit, and it was asked for
    out = ingest(capsys, agent, files(agent, root, {'last': spread(0, 2)}), home)
    assert out['ledger_full']['max_bytes'] == 700 * 1024 and len(own(home, agent)) < 1600


@pytest.mark.parametrize('notes', [False, True], ids=['0.10.0', 'a version with notes'])
@pytest.mark.parametrize('agent', AGENTS)
def test_receipts_of_an_earlier_version_are_kept_to(tmp_path, capsys, clock, monkeypatch, agent, notes):  # noqa: F811
    """It stored neither the time nor the limit. Its receipts say until when each call was to be kept."""
    root, home = files(agent, tmp_path / 'files', {'old': spread(300), 'mid': spread(120), 'new': spread(1)}), tmp_path / 'home'
    monkeypatch.setenv(core.RETENTION, str(YEAR))
    ingest(capsys, agent, root, home)
    monkeypatch.delenv(core.RETENTION)
    forget_settings(home, agent, notes)
    if not notes:
        with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
            db.execute('UPDATE request_receipts SET retain_until = ?', (START + YEAR,))  # from the receipt, not from the call
    for passed in (0.1, 0.2, 30):
        clock[0] = START + passed * DAY
        ingest(capsys, agent, root, home)
        assert len(stored(home, agent)) == 90, passed
    clock[0] = START + 366 * DAY
    ingest(capsys, agent, root, home)
    assert stored(home, agent) == []


@pytest.mark.parametrize('before', [False, True], ids=['', 'after a run without one'])
@pytest.mark.parametrize('value', ['default', str(90 * DAY)])
def test_receipts_of_an_earlier_version_do_not_stand_against_a_value_that_is_set(tmp_path, capsys, clock, monkeypatch, value, before):  # noqa: F811
    root, home = files('codex', tmp_path / 'files', {'old': spread(300), 'new': spread(1)}), tmp_path / 'home'
    monkeypatch.setenv(core.RETENTION, str(YEAR))
    ingest(capsys, 'codex', root, home)
    forget_settings(home, 'codex', notes=False)
    if before:
        monkeypatch.delenv(core.RETENTION)
        ingest(capsys, 'codex', root, home)
        assert len(stored(home, 'codex')) == 60
    monkeypatch.setenv(core.RETENTION, value)
    ingest(capsys, 'codex', root, home)
    assert len(stored(home, 'codex')) == 30


def test_a_ledger_over_the_default_limit_was_filled_under_a_higher_one(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    root, home = files('codex', tmp_path / 'files', {'old': spread(20, 5000), 'new': spread(1)}), tmp_path / 'home'
    monkeypatch.setenv(core.MAX_BYTES, str(32 * 1024**2))
    ingest(capsys, 'codex', root, home)
    monkeypatch.delenv(core.MAX_BYTES)
    forget_settings(home, 'codex')
    monkeypatch.setattr(core, 'DEFAULT_LEDGER_BYTES', 1024**2)
    path = sdk.ledger_path(home, 'codex')
    for i in range(3):
        files('codex', root, {f'later{i}': spread(0, 2)})
        ingest(capsys, 'codex', root, home)
        with core.reader(path) as db:
            found = health.limits(db)
        assert found['max_bytes_from'] == 'ledger_size' and 1.25 * core.ledger_bytes(path) < found['max_bytes'] <= 32 * 1024**2
    assert len(stored(home, 'codex')) == 5036
    assert 'from the size of the ledger' in health.render(health.view(home))


def test_the_observer_and_the_sdk_go_by_what_the_ledger_stores(tmp_path, monkeypatch):
    path = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    monkeypatch.setenv(core.RETENTION, str(30 * DAY))
    monkeypatch.setenv(core.MAX_BYTES, str(2 * 1024**2))
    assert core.record(path, 'post_api_request', {'api_request_id': 'a'})
    monkeypatch.delenv(core.RETENTION)
    monkeypatch.delenv(core.MAX_BYTES)
    observer = Observer(path)
    observer.callback('post_api_request')(api_request_id='b')
    assert observer.close(timeout=15) and (observer._retention, observer._max_bytes) == (30 * DAY, 2 * 1024**2)
    assert core.record(path, 'post_api_request', {'api_request_id': 'c'})
    with closing(sqlite3.connect(path)) as db:
        left = [r - time.time() for r, in db.execute('SELECT retain_until FROM request_receipts')]
    assert len(left) == 3 and all(29 * DAY < t <= 30 * DAY for t in left)


@pytest.mark.parametrize('file', [False, True], ids=['live', 'files'])
def test_doctor_and_health_say_which_limits_apply_and_where_they_come_from(tmp_path, capsys, monkeypatch, file):
    agent = 'codex' if file else 'bot'
    home, path, root = tmp_path / 'home', sdk.ledger_path(tmp_path / 'home', agent), files('codex', tmp_path / 'files', {'s': spread(2, 3)})

    def write():
        if file:
            return ingest(capsys, 'codex', root, home)
        return sdk.record(dict(agent='bot', event_id=str(time.time()), outcome='success', started_at=time.time()), home)

    def said():
        assert main(['--db', str(path), 'doctor']) == 0
        limits = json.loads(capsys.readouterr().out)['limits']
        assert main(['health', '--home', str(home), '--json']) == 0
        entry, = (e for e in json.loads(capsys.readouterr().out)['ledgers'] if e['name'] == f'agent:{agent}')
        assert entry['limits'] == limits
        assert main(['health', '--home', str(home)]) == 0
        line, = (x for x in capsys.readouterr().out.splitlines() if 'size limit:' in x)
        return tuple(limits.values()), line.strip()

    write()
    days = 90 if file else 7
    assert said() == ((days * DAY, 'default', 64 * 1024**2, 'default', False, 'default'),
                      f'calls kept for: {days} days (default); size limit: 67,108,864 bytes (default)')
    monkeypatch.setenv(core.RETENTION, str(YEAR))
    monkeypatch.setenv(core.MAX_BYTES, str(1024**2))
    write()
    assert said()[0][:4] == (YEAR, 'environment', 1024**2, 'environment')
    monkeypatch.delenv(core.RETENTION)
    monkeypatch.delenv(core.MAX_BYTES)
    limits, line = said()
    assert limits == (YEAR, 'ledger', 1024**2, 'ledger', False, 'default')
    assert line == ('calls kept for: 365 days (TOKENSCOPE_RETENTION_SECONDS of an earlier run, stored in the ledger); '
                    'size limit: 1,048,576 bytes (TOKENSCOPE_MAX_BYTES of an earlier run, stored in the ledger)')
    monkeypatch.setenv(core.STUDY, '1')
    write()
    assert said()[0][4:] == (True, 'environment')
    monkeypatch.setenv(core.STUDY, '0')  # not a write, so the study goes on
    limits, line = said()
    assert limits[4:] == (True, 'ledger')
    assert line.startswith('calls kept for: all, for a study (TOKENSCOPE_STUDY=1 of an earlier run, stored in the ledger); without it 365 days (')
    monkeypatch.setenv(core.RETENTION, 'PRIVATE')
    limits, line = said()
    assert limits[:2] == (None, 'invalid') and 'PRIVATE' not in line


def test_a_damaged_setting_in_the_ledger_is_the_default(tmp_path, monkeypatch):
    path = tmp_path / 'ledger.sqlite3'
    assert core.record(path, 'post_api_request', {'api_request_id': 'a'})
    for value in ('no json', '[]', '{"TOKENSCOPE_RETENTION_SECONDS": 5}', '{"TOKENSCOPE_RETENTION_SECONDS": [0, "environment"]}',
                  '{"TOKENSCOPE_RETENTION_SECONDS": ["9", "environment"]}', '{"TOKENSCOPE_RETENTION_SECONDS": [true, "environment"]}',
                  '{"TOKENSCOPE_MAX_BYTES": ["9"], "TOKENSCOPE_RETENTION_SECONDS": null}'):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT OR REPLACE INTO ledger_meta VALUES ('settings', ?)", (value,))
        with core.reader(path) as db:
            assert core.ledger_setting(core.RETENTION, db) == (None, 'default')
        assert core.record(path, 'post_api_request', {'api_request_id': f'r{hash(value)}'})
    monkeypatch.setenv(core.RETENTION, '0')
    with pytest.raises(ValueError, match='or `default`'):
        core.connect_writer(tmp_path / 'other.sqlite3')
    assert not (tmp_path / 'other.sqlite3').exists()


# --- a study -----------------------------------------------------------------------------------------------------------

BACKGROUND = ['hook', 'automatic', 'sdk', 'observer']


def study(capsys, monkeypatch, agent, root, home):
    """An ingest with TOKENSCOPE_STUDY=1; the processes after it do not have the variable."""
    monkeypatch.setenv(core.STUDY, '1')
    ingest(capsys, agent, root, home)
    monkeypatch.delenv(core.STUDY)


@pytest.mark.parametrize('variable', [None, '0', 'no'])
@pytest.mark.parametrize('way', BACKGROUND)
@pytest.mark.parametrize('agent', AGENTS)
def test_no_background_process_deletes_from_a_study(tmp_path, capsys, clock, monkeypatch, agent, way, variable):  # noqa: F811
    root, home = files(agent, tmp_path / 'files', {'old': spread(300), 'new': spread(1)}), tmp_path / 'home'
    study(capsys, monkeypatch, agent, root, home)
    if variable is not None:
        monkeypatch.setenv(core.STUDY, variable)
    monkeypatch.setenv(core.RETENTION, str(DAY))  # a shorter time does not end it either
    for passed in (0.1, 8, 200):
        clock[0] = START + passed * DAY
        run(way, capsys, monkeypatch, agent, root, home)
        assert len(own(home, agent)) == 60, passed
    with core.reader(sdk.ledger_path(home, agent)) as db:
        assert core.study_mode(db)


@pytest.mark.parametrize('agent', AGENTS)
def test_only_a_persons_zero_ends_a_study_and_says_what_it_costs(tmp_path, capsys, clock, monkeypatch, agent):  # noqa: F811
    root, home = files(agent, tmp_path / 'files', {'old': spread(300), 'mid': spread(60), 'new': spread(1)}), tmp_path / 'home'
    study(capsys, monkeypatch, agent, root, home)
    sdk.record(dict(agent=agent, event_id='otel-1', outcome='success', started_at=clock[0]), home)
    clock[0] += 10 * DAY  # the SDK's call is past its seven days, too
    args = ['ingest', agent, FLAG[agent], str(root), '--home', str(home)]

    def said(*more):
        assert main([*args, *more]) == 0
        return [x for x in capsys.readouterr().err.splitlines() if 'study' in x]

    assert '31 calls past the retention time will then be deleted' in said()[0] and f'set {core.STUDY}=0' in said('--dry-run')[0]
    monkeypatch.setenv(core.STUDY, '0')
    assert 'To end that' in said('--dry-run')[0] and len(stored(home, agent)) == 91
    line, = said()
    assert 'has ended' in line and '31 calls past the retention time are deleted' in line and f'leave {core.STUDY} unset' in line
    assert len(stored(home, agent)) == 60
    assert said() == []  # said once
    monkeypatch.delenv(core.STUDY)
    assert said() == [] and len(stored(home, agent)) == 60


@pytest.mark.parametrize('days, kept', [(400, 60), (30, 30)])
def test_a_study_can_end_with_another_retention_time(tmp_path, capsys, clock, monkeypatch, days, kept):  # noqa: F811
    root, home = files('codex', tmp_path / 'files', {'old': spread(300), 'new': spread(1)}), tmp_path / 'home'
    study(capsys, monkeypatch, 'codex', root, home)
    monkeypatch.setenv(core.STUDY, '0')
    monkeypatch.setenv(core.RETENTION, str(days * DAY))
    assert main(['ingest', 'codex', '--codex-dir', str(root), '--home', str(home)]) == 0
    assert f'{60 - kept} calls past' in capsys.readouterr().err and len(stored(home, 'codex')) == kept


def test_init_ends_the_study_of_every_ledger_of_the_home(tmp_path, capsys, monkeypatch):
    """No ingest exists for the ledgers of Hermes."""
    home, none = tmp_path / 'home', tmp_path / 'none'
    paths = [home / 'tokenscope' / 'ledger.sqlite3', home / 'profiles' / 'work' / 'tokenscope' / 'ledger.sqlite3']
    monkeypatch.setenv(core.STUDY, '1')
    monkeypatch.setenv(core.RETENTION, '1')
    for path in paths:
        assert core.record(path, 'post_api_request', {'api_request_id': 'a'})
    sdk.record(dict(agent='bot', event_id='b', outcome='success', started_at=time.time()), home)
    paths.append(sdk.ledger_path(home, 'bot'))
    later = time.time() + 100
    monkeypatch.setattr(time, 'time', lambda: later)

    def init(*more):
        assert main(['init', '--home', str(home), '--claude-dir', str(none), '--codex-dir', str(none), '--opencode-dir', str(none), '--json', *more]) == 0
        out, err = capsys.readouterr()
        json.loads(out)
        notes = []
        for path in paths:
            with core.reader(path) as db:
                notes.append(core.study_mode(db))
        return [x for x in err.splitlines() if 'study' in x], notes

    assert init() == ([], [True] * 3)
    for value, more in ((None, ()), ('no', ()), ('0', ('--dry-run',))):
        monkeypatch.delenv(core.STUDY) if value is None else monkeypatch.setenv(core.STUDY, value)
        lines, notes = init(*more)
        assert len(lines) == 3 and all('1 call past' in x and 'To end that' in x for x in lines) and notes == [True] * 3
    monkeypatch.setenv(core.STUDY, '0')
    lines, notes = init()
    assert notes == [False] * 3 and [x.split(' has ended')[0].split(' in ')[1] for x in lines] == ['default', 'work', 'agent:bot']
    assert all('1 call past the retention time is deleted' in x and 'export them first' in x for x in lines)
    for path in paths:
        with closing(core.connect_writer(path)) as db:
            core.maintain(db, path.resolve(), core.max_ledger_bytes(db))
            assert db.execute('SELECT count(*) FROM requests').fetchone()[0] == 0


def test_an_ingest_that_cannot_end_the_study_stops(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    root, home = files('codex', tmp_path / 'files', {'old': spread(300)}), tmp_path / 'home'
    study(capsys, monkeypatch, 'codex', root, home)
    monkeypatch.setenv(core.STUDY, '0')
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as other:
        other.execute('BEGIN IMMEDIATE')
        assert main(['ingest', 'codex', '--codex-dir', str(root), '--home', str(home)], ingest_timeout=0.05) == 2
        other.rollback()
    assert 'could not end the study' in capsys.readouterr().err and len(stored(home, 'codex')) == 30


def test_a_full_ledger_of_a_study_refuses_new_calls_and_says_why(tmp_path, capsys, clock, monkeypatch, caplog):  # noqa: F811
    root, home = files('codex', tmp_path / 'files', {'old': spread(300, 1000)}), tmp_path / 'home'
    study(capsys, monkeypatch, 'codex', root, home)
    path = sdk.ledger_path(home, 'codex')
    files('codex', root, {'new': spread(1, 500)})
    monkeypatch.setenv(core.MAX_BYTES, str(max(core.MIN_LEDGER_BYTES, core.ledger_bytes(path) + 32 * 1024)))
    for way in BACKGROUND[:2]:
        run(way, capsys, monkeypatch, 'codex', root, home)
    assert main(['ingest', 'codex', '--codex-dir', str(root), '--home', str(home)]) == 2
    err = capsys.readouterr().err
    assert 'LedgerFull: ' in err and f'nothing new is recorded until {core.MAX_BYTES} is higher or the study ends' in err
    observer = Observer(path)
    for i in range(3):
        observer.callback('post_api_request')(api_request_id=f'live-{i}')
    assert observer.close(timeout=15)
    assert [r.message for r in caplog.records if 'study' in r.message] == [
        f'TokenScope ledger disk budget exhausted{core.STUDY_FULL}; metadata may be lost']
    assert len([t for _, t in stored(home, 'codex') if t < START - 200 * DAY]) == 1000


def test_doctor_names_the_ledger_that_notes_a_study(tmp_path, capsys, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    for agent, value in (('big', '0'), ('kept', '1')):
        monkeypatch.setenv(core.STUDY, value)
        for i in range(20 if value == '0' else 1):
            sdk.record(dict(agent=agent, event_id=f'e{i}', outcome='success', started_at=time.time()), home)
    monkeypatch.delenv(core.STUDY)
    assert main(['doctor', '--home', str(home)]) == 0
    out = json.loads(capsys.readouterr().out)
    warning, = (x for x in out['warnings'] if 'study' in x)
    assert out['study_mode'] is True and 'agent:kept' in warning and 'agent:big' not in warning and f'{core.STUDY}=0' in warning
