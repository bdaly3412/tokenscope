"""Reports, the dashboard and MCP bring the data up to date before they show it (#200, tokenscope/refresh.py)."""
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, nullcontext
from pathlib import Path

import pytest

from test_reingest import AGENTS, MODULE, files, iso, stored
from test_webdash import Live
from tokenscope import capture, claudecode, codex, core, hookrun, mcpserver, opencode, refresh, sdk, webdash
from tokenscope.cli import build_parser, main

VARIABLE = {'claude-code': 'CLAUDE_CONFIG_DIR', 'codex': 'CODEX_HOME', 'opencode': 'OPENCODE_DATA_DIR'}
POSIX_MODES = pytest.mark.skipif(os.name == 'nt' or not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='POSIX modes, not as root')


@pytest.fixture(autouse=True)
def on(monkeypatch):
    """Turned on, against temporary folders only. The limit is generous: a slow machine must not decide a test."""
    monkeypatch.delenv(refresh.SWITCH)
    monkeypatch.setattr(refresh, 'LIMIT', 30)


@pytest.fixture
def no_pause(monkeypatch):
    monkeypatch.setattr(refresh, 'PAUSE', 0)


def ago(seconds, n=3):
    return [time.time() - seconds + i for i in range(n)]


def filled(agent, tmp_path, monkeypatch):
    """(the agent's folder, a home that has ingested it)"""
    root, home = files(agent, tmp_path / agent, {'first': ago(7200)}), tmp_path / 'home'
    monkeypatch.setenv(VARIABLE[agent], str(root))
    MODULE[agent].ingest(MODULE[agent].default_dir(), home)
    return root, home


def snapshot(home):
    return {str(p.relative_to(home)): p.read_bytes() if p.is_file() else None for p in sorted(home.rglob('*'))
            if not p.name.endswith(('-wal', '-shm'))}  # what a reader of a WAL database makes


def idle(home, agent):
    """Wait for the detached ingest to end."""
    lock, until = home / 'tokenscope' / 'hooks' / f'{agent}.lock', time.monotonic() + 30
    while lock.exists() and time.monotonic() < until:
        time.sleep(0.02)
    assert not lock.exists()


def only(entries):
    (e,) = entries
    return e


@pytest.mark.parametrize('agent', AGENTS)
def test_calls_a_report_dropped_while_the_clock_was_ahead_come_back(tmp_path, monkeypatch, no_pause, agent):
    day, real = 86400, time.time
    now, home = real(), tmp_path / 'home'
    root = files(agent, tmp_path / agent, {'old': ago(60 * day), 'new': ago(7200)})
    monkeypatch.setenv(VARIABLE[agent], str(root))
    MODULE[agent].ingest(MODULE[agent].default_dir(), home)
    assert len(stored(home, agent)) == 6
    MODULE[agent].ingest(MODULE[agent].default_dir(), home, now=now + 60 * day, **({} if agent == 'codex' else {'changed': True}))
    assert len(stored(home, agent)) == 3  # to that clock they were past their 90 days
    assert only(refresh.update(home, on=False))['updated_at'] is None  # not "just now", for the next 60 days
    e = only(refresh.update(home))
    assert e['state'] == 'updated' and len(stored(home, agent)) == 6 and abs(e['updated_at'] - real()) < 60
    files(agent, root, {'later': ago(3600)})
    assert only(refresh.update(home))['state'] == 'updated' and len(stored(home, agent)) == 9


@pytest.mark.parametrize('agent', AGENTS)
def test_a_short_read_after_the_clock_was_ahead_does_not_hide_that_calls_are_missing(tmp_path, monkeypatch, agent):
    day, now, home = 86400, time.time(), tmp_path / 'home'
    root = files(agent, tmp_path / agent, {'old': ago(60 * day), 'new': ago(7200)})
    ingest = MODULE[agent].ingest
    ingest(root, home, now=now + 60 * day)
    ingest(root, home, since_days=1)  # it notes a time that is right again, with the old calls still missing
    assert len(stored(home, agent)) == 3 and not sdk.file_state(home, agent)[1]
    ingest(root, home)
    assert len(stored(home, agent)) == 6 and sdk.file_state(home, agent)[1]


# ---- new calls appear, with no ingest ----------------------------------------------------------------------------------

@pytest.mark.parametrize('agent', AGENTS)
def test_a_report_shows_new_calls_and_says_when_it_was_brought_up_to_date(tmp_path, monkeypatch, capsys, no_pause, agent):
    root, home = filled(agent, tmp_path, monkeypatch)
    files(agent, root, {'second': ago(3600)})
    assert main(['models', '--home', str(home), '--json', '--no-ingest']) == 0
    assert json.loads(capsys.readouterr().out)['calls'] == 3
    assert main(['models', '--home', str(home), '--json']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)['calls'] == 6 and out.err == ''  # JSON stays JSON, and nothing is said when nothing went wrong
    files(agent, root, {'third': ago(1800)})
    assert main(['today', '--home', str(home)]) == 0
    text = capsys.readouterr().out
    assert len(stored(home, agent)) == 9
    assert text.splitlines()[-1].startswith(f'Last brought up to date: {refresh.AGENTS[agent][0]} 20') and '(just now)' in text


def test_the_dashboard_shows_new_calls_when_it_starts_and_on_refresh(tmp_path, monkeypatch, capsys):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    with monkeypatch.context() as m:
        m.setattr(refresh, 'PAUSE', 0)
        m.setattr(webdash.Server, 'serve_forever', lambda self: None)
        m.setattr(webdash.Server, 'shutdown', lambda self: None)
        assert main(['dashboard', '--home', str(home), '--no-open']) == 0
    assert 'Last brought up to date: Codex 20' in capsys.readouterr().out and len(stored(home, 'codex')) == 6
    live = Live(home)
    try:
        assert live.api('models')[1]['calls'] == 6
        files('codex', root, {'third': ago(1800)})
        post = dict(method='POST', headers={'Origin': f'http://127.0.0.1:{live.port}'})
        first = live.api('update', **post)[1]['updates'][0]  # as when the page opens: that was looked at a moment ago
        assert first['state'] == 'current' and live.api('models')[1]['calls'] == 6
        done = live.api('update?force=1', **post)  # the Refresh button
        assert done[0] == 200 and done[1]['updates'][0]['state'] == 'updated'
        assert live.api('models')[1]['calls'] == 9  # nothing computed before the update is served after it
        (u,) = live.api('sources')[1]['updates']
        assert (u['agent'], u['label'], u['note']) == ('agent:codex', 'Codex', None) and u['updated_at'].endswith('Z')
    finally:
        live.stop()


def test_an_mcp_tool_shows_new_calls_and_is_not_annotated_as_read_only(tmp_path, monkeypatch, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})

    def usage(**kw):
        return mcpserver.call_tool(home, 'usage_summary', dict(days=1, agent='codex'), **kw)

    def tools(**kw):
        return mcpserver.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, home, **kw)['result']['tools']
    off = usage(ingest=False)
    assert off['structuredContent']['totals']['calls'] == 3 and off['structuredContent']['updates'][0]['state'] == 'off'
    out = usage()
    assert out['structuredContent']['totals']['calls'] == 6 and out['structuredContent']['updates'][0]['state'] == 'updated'
    assert 'Last brought up to date: Codex 20' in out['content'][0]['text']
    assert {t['annotations']['readOnlyHint'] for t in tools()} == {False}
    assert {t['annotations']['readOnlyHint'] for t in tools(ingest=False)} == {True}
    assert all(t['annotations']['title'] and t['annotations']['destructiveHint'] is False for t in tools())


# ---- only what the home records ----------------------------------------------------------------------------------------

def left_alone(home, monkeypatch, capsys):
    """Every way in leaves the home exactly as it is. Returns what the reports said."""
    before, started = snapshot(home), []
    with monkeypatch.context() as m:
        m.setattr(hookrun, '_popen', lambda *a: started.append(a))
        for args in (['today'], ['optimise'], ['profile', '--json'], ['check']):
            main([*args, '--home', str(home)])
        text = capsys.readouterr().out
        service = webdash.Service(home)
        service.start(force=True)
        service.close()
        mcpserver.call_tool(home, 'usage_summary', {})
    assert snapshot(home) == before and not started
    return text


def test_a_demo_home_stays_exactly_as_it_was(tmp_path, monkeypatch, capsys):
    for agent in AGENTS:
        monkeypatch.setenv(VARIABLE[agent], str(files(agent, tmp_path / agent, {'mine': ago(3600)})))
    home = tmp_path / 'demo'
    assert main(['demo', '--out', str(home)]) == 0
    assert 'brought up to date' not in left_alone(home, monkeypatch, capsys)


@pytest.mark.parametrize('prefix', ['', 'otlp-'])
def test_a_ledger_filled_by_the_sdk_or_otlp_is_left_alone(tmp_path, monkeypatch, capsys, prefix):
    monkeypatch.setenv('CODEX_HOME', str(files('codex', tmp_path / 'codex', {'mine': ago(3600)})))
    home = tmp_path / 'home'
    sdk.record({'agent': 'codex', 'event_id': f'{prefix}1', 'outcome': 'success', 'started_at': time.time() - 60}, home)
    assert 'brought up to date' not in left_alone(home, monkeypatch, capsys)


def test_a_folder_other_than_the_recorded_one_is_never_read(tmp_path, monkeypatch, capsys):
    root, home = filled('codex', tmp_path, monkeypatch)
    monkeypatch.setenv('CODEX_HOME', str(files('codex', tmp_path / 'other', {'theirs': ago(3600)})))
    said = left_alone(home, monkeypatch, capsys).split('Last brought')[-1]
    assert 'its calls came from another folder' in said and 'Set CODEX_HOME' in said and str(tmp_path) not in said
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db:
        assert str(root) not in json.dumps(sdk.file_meta(db))  # no path is stored


def test_a_copied_home_is_not_filled(tmp_path, monkeypatch, capsys):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    shutil.copytree(home, tmp_path / 'copy')
    assert 'another folder' in left_alone(tmp_path / 'copy', monkeypatch, capsys)


def as_before(home, agent):
    """A ledger of a version that did not note the folder."""
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
        db.execute("DELETE FROM ledger_meta WHERE name = 'files'")


def test_a_ledger_of_an_earlier_version_waits_for_one_ingest(tmp_path, monkeypatch, capsys):
    root, home = filled('claude-code', tmp_path, monkeypatch)
    as_before(home, 'claude-code')  # not the home in use, so it may be a copy
    text = left_alone(home, monkeypatch, capsys)
    assert text.count('run `tokenscope ingest claude-code` once') == 3  # a line for each of the three text reports, none beside --json
    assert main(['ingest', 'claude-code', '--home', str(home)]) == 0
    assert only(refresh.update(home))['state'] == 'current'


@pytest.mark.parametrize('agent', AGENTS)
def test_a_ledger_of_an_earlier_version_goes_on_when_its_sessions_are_in_the_folder(tmp_path, monkeypatch, capsys, no_pause, agent):
    root, home = filled(agent, tmp_path, monkeypatch)
    monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
    as_before(home, agent)
    files(agent, root, {'second': ago(3600)})
    assert only(refresh.update(home, on=False))['state'] == 'unlinked' and len(stored(home, agent)) == 3
    assert only(refresh.update(home))['state'] == 'updated' and len(stored(home, agent)) == 6
    assert only(refresh.update(home))['state'] == 'current'


@pytest.mark.parametrize('agent', AGENTS)
def test_one_session_that_is_not_in_the_folder_leaves_it_to_you(tmp_path, monkeypatch, capsys, agent):
    root, home = filled(agent, tmp_path, monkeypatch)
    monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
    MODULE[agent].ingest(files(agent, tmp_path / 'other', {'elsewhere': ago(3600)}), home)
    as_before(home, agent)
    assert f'run `tokenscope ingest {agent}` once' in left_alone(home, monkeypatch, capsys)


def test_the_folder_is_noted_under_the_key_of_the_home(tmp_path, monkeypatch):
    root, home = filled('codex', tmp_path, monkeypatch)
    names = [os.path.normcase(os.path.realpath(p)) for p in (sdk.ledger_path(home, 'codex'), root)]
    plain = {hashlib.sha256(s.join(n).encode()).hexdigest()[:8] for n in (names, names[1:]) for s in ('\n', '\0')}
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db:
        (noted,) = sdk.file_meta(db)['read']
    assert noted == sdk.folder_id(home, 'codex', root) and not any(h in noted for h in plain)
    key = home / 'tokenscope' / 'project.key'
    key.unlink()
    assert sdk.folder_id(home, 'codex', root) is None and not key.exists()  # looking makes no key
    assert only(refresh.update(home))['state'] == 'unlinked'  # not "another folder": that is not known
    codex.ingest(root, home)
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db:
        assert list(sdk.file_meta(db)['read']) == [sdk.folder_id(home, 'codex', root)] != [noted]


def test_health_says_the_same_time_and_reads_nothing_new(tmp_path, monkeypatch, capsys, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    said = only(refresh.update(home))['updated_at']
    files('codex', root, {'second': ago(3600)})
    before = snapshot(home)
    entry = next(e for e in sdk.home_health(home)['ledgers'] if e['name'] == 'agent:codex')
    assert entry['brought_up_to_date_at'] == said >= entry['last_successful_ingestion_at']
    assert main(['health', '--home', str(home)]) == 0 and 'last brought up to date: 20' in capsys.readouterr().out
    assert snapshot(home) == before


def test_a_profile_or_exclude_marker_narrows_it(tmp_path, monkeypatch):
    _, home = filled('codex', tmp_path, monkeypatch)
    assert refresh.update(home, ['default']) == [] and refresh.update(home, ['agent:codex'])
    (home / 'tokenscope' / 'agents' / 'codex' / 'tokenscope' / 'exclude').touch()
    assert refresh.update(home) == []


# ---- it never fails or holds a report, and never counts twice ----------------------------------------------------------

def long_ago(home, agent, seconds=600):
    """As if the last read had been that long ago, so the pause is over in every process."""
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db, db:
        meta = sdk.file_meta(db)
        meta['read'] = {k: v - seconds for k, v in meta['read'].items()}
        core.set_meta(db, {sdk.FILE_META: json.dumps(meta)})


def test_two_reports_and_a_plugin_ingest_at_once_count_once(tmp_path, monkeypatch):
    both = ('claude-code', 'codex')
    for agent in both:
        root, home = filled(agent, tmp_path, monkeypatch)
        files(agent, root, {f's{i}': ago(3600 + i * 60, 30) for i in range(20)})
        long_ago(home, agent)
    env = {**os.environ, 'TOKENSCOPE_HOME': str(home)}
    runs = [subprocess.Popen([sys.executable, '-m', 'tokenscope', *args], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=Path(refresh.__file__).parents[1])
            for args in (['hook', 'codex'], ['today', '--json'], ['week', '--json'], ['hook', 'claude-code'], ['models', '--json'])]
    for run in runs:
        out, err = run.communicate(timeout=60)
        assert run.returncode == 0, err
        assert json.loads(out or b'{}').get('data_trust', {}).get('unreadable_ledgers', []) == []
    for agent in both:
        idle(home, agent)
    refresh.update(home, force=True)
    for agent in both:
        assert len(stored(home, agent)) == 603 == len({r[0] for r in stored(home, agent)})


def test_a_busy_lock_and_a_slow_ingest_are_waited_for_no_longer_than_the_limit(tmp_path, monkeypatch, capsys, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    lock = hookrun._state_dir(home) / 'codex.lock'
    lock.write_text(str(os.getpid()))
    began = time.monotonic()
    e = only(refresh.update(home, limit=0.2))
    assert e['state'] == 'busy' and time.monotonic() - began < 5 and e['updated_at']
    lock.unlink()
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'), isolation_level=None)) as db:
        db.execute('BEGIN IMMEDIATE')  # somebody else writes the ledger
        monkeypatch.setattr(refresh, 'LIMIT', 0.2)
        assert main(['models', '--home', str(home), '--json']) == 0
        out = capsys.readouterr()
        assert json.loads(out.out)['calls'] == 3 and 'still being brought up to date' in out.err
        idle(home, 'codex')
    monkeypatch.setattr(refresh, 'PAUSE', 60)
    long_ago(home, 'codex')
    assert only(refresh.update(home))['state'] == 'failed'  # how it went is known to the next report
    assert only(refresh.update(home, force=True, limit=30))['state'] == 'updated' and len(stored(home, 'codex')) == 6


def test_an_ingest_killed_after_the_wait_does_not_block_the_next_one(tmp_path, monkeypatch, no_pause):
    """The dashboard and the MCP server do not end, so nothing else would collect their child: its lock would look alive for hours."""
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    started, real = [], hookrun._popen
    monkeypatch.setattr(hookrun, '_popen', lambda *a: started.append(real(*a)) or started[-1])
    lock = home / 'tokenscope' / 'hooks' / 'codex.lock'
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'), isolation_level=None)) as db:
        db.execute('BEGIN IMMEDIATE')  # the child waits for the ledger
        assert only(refresh.update(home, limit=0.2))['state'] == 'running'
        os.kill(started[0].pid, signal.SIGTERM)
        until = time.monotonic() + 10
        while hookrun._alive(started[0].pid) and time.monotonic() < until:
            time.sleep(0.02)
    assert lock.exists()  # it had no chance to release it
    os.utime(lock, (time.time() - 60,) * 2)
    assert only(refresh.update(home))['state'] == 'updated' and len(stored(home, 'codex')) == 6


def unreadable(monkeypatch, fails, error):
    """The ledger cannot be read at the looks whose number `fails` holds for; the list returned has one item for each look."""
    looks, real = [], refresh._Agent.look

    def look(self):
        looks.append(1)
        if fails(len(looks)):
            raise error
        return real(self)
    monkeypatch.setattr(refresh._Agent, 'look', look)
    return looks


@pytest.mark.parametrize('error', [sqlite3.OperationalError('disk I/O error'), PermissionError(13, 'in use')])
@pytest.mark.parametrize('nth', [1, 2])  # before the ingest, and after it has ended
def test_a_ledger_that_cannot_be_read_for_a_moment_is_read_again(tmp_path, monkeypatch, no_pause, nth, error):
    """On Windows a process that has just ended or was killed can still have it open (#261)."""
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    looks = unreadable(monkeypatch, lambda n: n == nth, error)
    assert only(refresh.update(home))['state'] == 'updated' and len(looks) == 3 and len(stored(home, 'codex')) == 6


def test_a_ledger_that_cannot_be_read_after_another_ingest_is_read_again(tmp_path, monkeypatch, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    real, turns = hookrun._acquire, []
    monkeypatch.setattr(hookrun, '_acquire', lambda *a: turns.append(1) or len(turns) > 1 and real(*a))  # taken the first time
    looks = unreadable(monkeypatch, lambda n: n == 2, sqlite3.OperationalError('disk I/O error'))
    assert only(refresh.update(home))['state'] == 'updated' and len(turns) == 3 and len(looks) == 4
    assert not (home / 'tokenscope' / 'hooks' / 'codex.lock').exists()


def test_a_ledger_that_is_away_for_a_moment_takes_no_other_agent_with_it(tmp_path, monkeypatch, no_pause):
    for agent in ('claude-code', 'codex'):
        _, home = filled(agent, tmp_path, monkeypatch)
    real, asked = core.reader, []

    def reader(path):
        asked.append(1)
        return nullcontext(None) if len(asked) == 1 else real(path)  # as for a file that is not there
    monkeypatch.setattr(core, 'reader', reader)
    assert [e['state'] for e in refresh.update(home)] == ['current', 'current']


@pytest.mark.parametrize('first', [0, 1])  # from the start, or from the end of the ingest on
def test_a_ledger_that_stays_unreadable_is_named_and_no_strict_check_passes(tmp_path, monkeypatch, no_pause, capsys, first):
    root, home = files('codex', tmp_path / 'codex', {'old': ago(30 * 3600), 'first': ago(7200)}), tmp_path / 'home'
    monkeypatch.setenv(VARIABLE['codex'], str(root))
    codex.ingest(codex.default_dir(), home)
    gate = ['check', '--home', str(home), '--max-day', '100000', '--strict']
    assert main(gate) == 0
    files('codex', root, {'second': ago(3600)})
    looks, clock = unreadable(monkeypatch, lambda n: n > first, sqlite3.OperationalError('disk I/O error')), time.monotonic
    monkeypatch.setattr(time, 'monotonic', lambda: clock() + 1000 * (len(looks) > first))  # the limit is over at the first failure
    capsys.readouterr()
    assert main([*gate, '--wait', '0']) == 4
    assert 'the newest usage of Codex is missing' in (out := capsys.readouterr().out) and refresh.WHY['ledger_unreadable'] in out
    idle(home, 'codex')


def test_a_damaged_ledger_is_named_at_once(tmp_path, monkeypatch):
    _, home = filled('codex', tmp_path, monkeypatch)
    ledger = Path(sdk.ledger_path(home, 'codex'))
    for name in ('-wal', '-shm'):
        ledger.with_name(ledger.name + name).unlink(missing_ok=True)
    ledger.write_bytes(b'not a database' * 100)
    looks = unreadable(monkeypatch, lambda n: False, None)
    assert only(refresh.update(home))['state'] == 'ledger_unreadable' and len(looks) == 1


def test_the_lock_is_released_when_the_hand_over_never_came(tmp_path, monkeypatch, no_pause):
    """A venv's python.exe on Windows is a launcher, so the ingest is not the child of who holds the lock. If that one lives on, as the
    dashboard does, a lock left behind would look alive for hours (#261)."""
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    launcher, real = [sys.executable, '-c', 'import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))'], hookrun._popen
    monkeypatch.setattr(hookrun, '_popen', lambda cmd, cwd: real([*launcher, *cmd], cwd))
    monkeypatch.setattr(hookrun, '_hand_over', lambda *a: None)  # the guard was busy for too long
    assert only(refresh.update(home))['state'] == 'updated'
    assert not (home / 'tokenscope' / 'hooks' / 'codex.lock').exists()


def test_a_folder_that_takes_too_long_to_list_is_left_to_the_ingest(tmp_path, monkeypatch, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    release = threading.Event()
    monkeypatch.setattr(refresh, '_changed', lambda *a: release.wait(20))
    try:
        assert only(refresh.update(home, limit=1))['state'] in ('updated', 'running')
        idle(home, 'codex')
        assert len(stored(home, 'codex')) == 6
    finally:
        release.set()


def test_what_goes_wrong_is_a_state_and_not_an_error(tmp_path, monkeypatch, capsys, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})

    def broken(*a):
        raise RuntimeError('secret')
    with monkeypatch.context() as m:
        m.setattr(hookrun, '_popen', broken)
        assert main(['today', '--home', str(home)]) == 0
        out = capsys.readouterr().out
        assert '`tokenscope ingest codex` says why' in out and 'secret' not in out
        assert not (home / 'tokenscope' / 'hooks' / 'codex.lock').exists()
    with monkeypatch.context() as m:
        m.setattr(refresh, '_agents', broken)
        assert main(['today', '--home', str(home)]) == 0
    shutil.move(root, tmp_path / 'gone')
    assert only(refresh.update(home))['state'] == 'missing'


@POSIX_MODES
def test_a_home_that_cannot_be_written_still_gives_a_report(tmp_path, monkeypatch, capsys, no_pause):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    (home / 'tokenscope').chmod(0o500)
    try:
        assert main(['models', '--home', str(home), '--json']) == 0
        out = capsys.readouterr()
        assert json.loads(out.out)['calls'] == 3 and 'cannot be written' in out.err
    finally:
        (home / 'tokenscope').chmod(0o700)


@POSIX_MODES
@pytest.mark.parametrize('agent', ['claude-code', 'codex'])
def test_a_file_that_cannot_be_read_does_not_count_as_up_to_date(tmp_path, monkeypatch, no_pause, agent):
    root, home = filled(agent, tmp_path, monkeypatch)
    before = only(refresh.update(home, on=False))['updated_at']
    files(agent, root, {'second': ago(3600)})
    (path,) = root.rglob('*second.jsonl')
    path.chmod(0)
    try:
        e = only(refresh.update(home))
        assert (e['state'], e['updated_at']) == ('unreadable', before)
    finally:
        path.chmod(0o600)
    assert only(refresh.update(home))['state'] == 'updated' and len(stored(home, agent)) == 6


def test_a_minute_between_two_looks_and_the_switch(tmp_path, monkeypatch, capsys):
    root, home = filled('codex', tmp_path, monkeypatch)
    files('codex', root, {'second': ago(3600)})
    before = snapshot(home)
    monkeypatch.setattr(refresh, '_changed', lambda *a: pytest.fail('looked again'))
    assert only(refresh.update(home))['state'] == 'current'
    monkeypatch.setattr(refresh, 'PAUSE', 0)
    for args in (['--no-ingest'], []):
        assert main(['today', '--home', str(home), *args]) == 0
        assert 'automatic update is off' in capsys.readouterr().out
        monkeypatch.setenv(refresh.SWITCH, '0')
    assert snapshot(home) == before


# ---- only the files that changed ---------------------------------------------------------------------------------------

def test_unchanged_transcripts_are_not_opened_and_growing_ones_are_completed(tmp_path, monkeypatch):
    now, home, root = time.time(), tmp_path / 'home', tmp_path / 'projects'
    chat, sub = root / 'p' / 's.jsonl', root / 'p' / 's' / 'subagents' / 'agent-1.jsonl'
    sub.parent.mkdir(parents=True)

    def say(path, rid, out, t):
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps({'type': 'assistant', 'sessionId': 's', 'timestamp': iso(t), 'requestId': rid, 'message': {
                'id': rid, 'model': 'm', 'content': [], 'usage': {'input_tokens': 9, 'cache_read_input_tokens': 0,
                                                                  'cache_creation_input_tokens': 0, 'output_tokens': out}}}) + '\n')
        os.utime(path, (t, t))
    opened, real = [], claudecode._file_events
    monkeypatch.setattr(claudecode, '_file_events', lambda path, *a: opened.append(path.name) or real(path, *a))

    def run(at):
        opened.clear()
        out = claudecode.ingest(root, home, changed=True, now=at)
        return sorted(opened), out['written'], out['upgraded']
    say(chat, 'r1', 5, now - 1000)
    say(sub, 'k1', 5, now - 1000)
    assert run(now - 800) == (['agent-1.jsonl', 's.jsonl'], 2, 0)
    assert run(now - 800) == ([], 0, 0)
    say(sub, 'k2', 5, now - 700)  # a subagent's transcript grows on its own
    assert run(now - 690) == (['agent-1.jsonl'], 0, 0)  # its newest response may still be streaming
    assert run(now - 500) == (['agent-1.jsonl'], 1, 0)  # the file has not changed since, and is read all the same
    assert run(now - 500) == ([], 0, 0)
    say(sub, 'k2', 70, now - 300)  # stored mid-stream, completed later
    assert run(now - 100) == (['agent-1.jsonl'], 0, 1)
    assert sorted(r[0] for r in stored(home, 'claude-code', 'output_tokens')) == [5, 5, 70]
    sdk.ledger_path(home, 'claude-code').unlink()  # the checkpoint stands for this ledger only
    assert run(now - 100)[:2] == (['agent-1.jsonl', 's.jsonl'], 3)


def test_only_recent_and_updated_opencode_messages_are_read(tmp_path, monkeypatch):
    now, home, root, day = time.time(), tmp_path / 'home', tmp_path / 'opencode', 86400
    root.mkdir()

    def message(mid, created, done, updated, session='s'):
        data = {'time': {'created': created * 1000, **({'completed': done * 1000} if done else {})}, 'model': {'id': 'm'},
                'tokens': {'input': 1, 'output': 5, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}
        with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS session_message (id text PRIMARY KEY, session_id text, type text, seq integer, '
                       'time_created integer, time_updated integer, data text)')
            db.execute("INSERT OR REPLACE INTO session_message VALUES (?, ?, 'assistant', 1, ?, ?, ?)",
                       (mid, session, int(created * 1000), int(updated * 1000), json.dumps(data)))
    seen, real = [], opencode._event
    monkeypatch.setattr(opencode, '_event', lambda row, *rest: seen.append(row[1]) or real(row, *rest))

    def run(**kw):
        seen.clear()
        return opencode.ingest(root, home, now=now, **kw)['written'], sorted(seen)
    message('other', now - 9 * day, now - 9 * day + 5, now - 9 * day, 'done')
    message('old', now - 9 * day, now - 9 * day + 5, now - 9 * day)
    message('open', now - 5 * day, None, now - 5 * day)
    assert run(changed=True) == (2, ['old', 'open', 'other'])  # the first read takes everything
    message('new', now - 60, now - 50, now - 50, 'fresh')
    message('open', now - 5 * day, now - 40, now - 40)  # finished days later
    assert run(changed=True) == (2, ['new', 'old', 'open'])  # sessions that changed, whole: their totals are compared
    assert run() == (0, ['new', 'old', 'open', 'other'])  # `tokenscope ingest opencode` reads all of it


def test_a_second_opencode_database_is_read_whole(tmp_path, monkeypatch, no_pause):
    root, home = tmp_path / 'opencode', tmp_path / 'home'
    root.mkdir()
    monkeypatch.setenv(VARIABLE['opencode'], str(root))

    def database(name, session, at):
        data = {'time': {'created': at * 1000, 'completed': at * 1000 + 9}, 'model': {'id': 'm'},
                'tokens': {'input': 10, 'output': 5, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}
        with closing(sqlite3.connect(root / name)) as db, db:
            db.execute('CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, '
                       'time_created INTEGER, time_updated INTEGER, data TEXT)')
            db.execute("INSERT INTO session_message VALUES (?, ?, 'assistant', 1, ?, ?, ?)", (f'{session}-1', session, int(at * 1000), int(at * 1000), json.dumps(data)))
    database('opencode.db', 'new', time.time() - 7200)
    opencode.ingest(root, home)
    database('opencode-beta.db', 'old', time.time() - 20 * 86400)
    assert only(refresh.update(home))['state'] == 'updated' and len(stored(home, 'opencode')) == 2


def gaps(home, agent):
    with core.reader(sdk.ledger_path(home, agent)) as db:
        return capture.check(db, f'agent:{agent}')


def test_an_update_compares_opencode_sessions_with_all_of_their_calls(tmp_path, monkeypatch, no_pause):
    now, home, root, day = time.time(), tmp_path / 'home', tmp_path / 'opencode', 86400
    root.mkdir()
    monkeypatch.setenv(VARIABLE['opencode'], str(root))

    def turn(n, at, total):
        data = {'time': {'created': at * 1000, 'completed': at * 1000 + 9}, 'model': {'id': 'm'},
                'tokens': {'input': 10, 'output': 5, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}
        with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, '
                       'time_created INTEGER, time_updated INTEGER, data TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, time_created INTEGER, time_updated INTEGER, tokens_input '
                       'INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER, tokens_cache_read INTEGER, tokens_cache_write INTEGER)')
            if n:
                db.execute("INSERT INTO session_message VALUES (?, 's', 'assistant', 1, ?, ?, ?)", (n, int(at * 1000), int(at * 1000), json.dumps(data)))
            db.execute("INSERT OR REPLACE INTO session_v2 VALUES ('s', 1, ?, ?, ?, 0, 0, 0)", (int(at * 1000), *total))
    turn('a', now - 9 * day, (10, 5))
    opencode.ingest(root, home)
    turn('b', now - 60, (20, 10))
    assert only(refresh.update(home))['state'] == 'updated'
    assert len(stored(home, 'opencode')) == 2 and gaps(home, 'opencode')['state'] == 'reconciled'  # the old call was counted too
    turn(None, now - 30, (120, 15))  # only the total grew: a request that OpenCode stores no message for
    assert only(refresh.update(home))['state'] == 'updated'
    assert gaps(home, 'opencode')['missing_tokens']['input_tokens'] == 100


def test_an_update_compares_codex_sessions_and_an_old_checkpoint_is_read_once(tmp_path, monkeypatch, no_pause):
    root, home = tmp_path / 'codex', tmp_path / 'home'
    folder = root / 'sessions' / '2026'
    folder.mkdir(parents=True)
    monkeypatch.setenv(VARIABLE['codex'], str(root))

    def rollout(name, total, calls):
        usage = lambda n: {'input_tokens': n, 'cached_input_tokens': 0, 'output_tokens': n}  # noqa: E731
        lines = [('session_meta', {'id': 's1'})]
        lines += [('token_usage_record', {'thread_id': 's1', 'response_id': f'r{i}', 'model': 'm', 'usage': usage(10)}) for i in range(calls)]
        lines.append(('event_msg', {'type': 'token_count', 'info': {'total_token_usage': {**usage(total), 'total_tokens': 2 * total},
                                                                    'last_token_usage': usage(10)}}))
        (folder / name).write_text(''.join(json.dumps({'timestamp': iso(time.time() - 300 + i), 'type': k, 'payload': p}) + '\n'
                                           for i, (k, p) in enumerate(lines)), encoding='utf-8')
    rollout('rollout-s1.jsonl', 30, 2)
    codex.ingest(root, home)
    assert gaps(home, 'codex')['missing_tokens']['input_tokens'] == 10
    rollout('rollout-s1.jsonl', 30, 3)  # what was being written then is there now
    assert only(refresh.update(home))['state'] == 'updated'
    assert gaps(home, 'codex')['state'] == 'reconciled'
    rollout('rollout-copy-s1.jsonl', 30, 2)
    refresh.update(home)
    assert gaps(home, 'codex')['state'] == 'known_gap'
    rollout('rollout-copy-s1.jsonl', 30, 3)
    refresh.update(home)
    assert gaps(home, 'codex')['state'] == 'known_gap'  # the session's other file was not read this time, so the amount stays
    old = {k: {n: v[n] for n in ('size', 'mtime_ns')} for k, v in sdk.load_checkpoint(home, 'codex').items()}
    sdk.save_checkpoint(home, 'codex', old)
    assert only(refresh.update(home))['state'] == 'updated'  # files read before totals were compared
    assert gaps(home, 'codex')['state'] == 'reconciled'


def test_a_short_ingest_with_a_gap_before_it_does_not_count_as_up_to_date(tmp_path):
    root, home, now, day = files('codex', tmp_path / 'codex', {'a': ago(7200)}), tmp_path / 'home', time.time(), 86400
    for args, passed, want in ((dict(since_days=2), 9, None),  # unknown, not the time of this read
                               ({}, 8, 8), (dict(since_days=2), 7, 7), (dict(since_days=2), 0, 7)):
        codex.ingest(root, home, now=now - passed * day, **args)
        with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db:
            assert list(sdk.file_meta(db)['read'].values()) == [want and now - want * day]


# ---- which commands, and who may ask the dashboard ---------------------------------------------------------------------

@pytest.mark.parametrize(('argv', 'does'), [
    *((c, True) for c in ('today', 'week', 'models', 'sessions', 'trend', 'tools', 'projects', 'waste', 'windows', 'whatif', 'latency',
                          'compress-audit', 'anomalies', 'context', 'profile', 'optimise', 'optimize', 'composition', 'history', 'session x',
                          'check', 'report --stdout', 'outcomes', 'counterfactual', 'budgets suggest', 'experiment report x',
                          'experiment stop x', 'route simulate p.json', 'route recommend --quality-target 0.9', 'task show x')),
    *((c, False) for c in ('history update', 'statusline', 'hook codex', 'export --format csv', 'share', 'status', 'doctor', 'health',
                           'stats', 'diagnose', 'init', 'ingest codex', 'demo --out x', 'experiment list', 'budgets show',
                           'task inspect x', 'eval list', 'context inspect'))])
def test_which_commands_bring_the_data_up_to_date(argv, does):
    args = build_parser().parse_args(argv.split())
    assert refresh.applies(args) is does
    if does:
        assert build_parser().parse_args([*argv.split(), '--no-ingest']).no_ingest is True


def test_another_site_cannot_trigger_a_write(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(refresh, 'update', lambda home, **kw: asked.append(kw) or [])
    live = Live(tmp_path)
    own = {'Origin': f'http://127.0.0.1:{live.port}'}

    def post(path='/api/update', **kw):
        return live.req(path, method='POST', **kw)[0].status
    try:
        assert post(headers=own, token=False) == 403
        assert post(headers={**own, webdash.TOKEN_HEADER: 'x'}) == 403
        assert post(f'/api/update?token={live.token}', headers=own, token=False) == 403  # only the header counts
        assert post() == 403  # a browser always sends an Origin with a POST
        assert post(headers={'Origin': 'https://example.com'}) == 403 and post(headers={'Origin': 'null'}) == 403
        assert post(headers=own, host='evil.example') == 403
        assert post(headers={**own, 'Sec-Fetch-Site': 'cross-site'}) == 403
        assert post(headers={**own, 'Content-Length': '1'}) == 400
        r, _ = live.req('/api/update', method='OPTIONS', headers={**own, 'Access-Control-Request-Method': 'POST'})
        assert r.status == 405 and not [h for h in r.headers if h.lower().startswith('access-control')]  # so a preflight fails
        assert live.req('/api/update')[0].status == 404 and post('/api/sources', headers=own) == 405
        assert asked == []
        assert post(headers={**own, 'Sec-Fetch-Site': 'same-origin'}) == 200 and len(asked) == 1
    finally:
        live.stop()
