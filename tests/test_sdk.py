import io
import json
import sqlite3
import threading
import time

import pytest

from tokenscope import core, sdk, sources
from tokenscope.cli import main

NOW = time.time()
PROMPT = 'please summarise the following secret document'


def ev(**kw):
    return {'agent': 'bot', 'event_id': 'e1', 'outcome': 'success', 'started_at': NOW - 5, 'ended_at': NOW - 4, **kw}


def rows(home, agent='bot'):
    with sqlite3.connect(sdk.ledger_path(home, agent)) as db:
        return db.execute('SELECT * FROM requests ORDER BY event_id').fetchall()


def run(args, capsys, stdin=None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr('sys.stdin', io.StringIO(stdin))
    code = main(args)
    return code, capsys.readouterr()


# --- validation -----------------------------------------------------------------------------------------------

def test_validate_normalises_and_defaults():
    out = sdk.validate(ev())
    assert out['kind'] == 'main' and out['request_id'] == 'e1' and out['schema'] == sdk.SCHEMA
    assert out['input_tokens'] is None and out['model'] is None
    assert sdk.validate(out) == out  # normalised form is itself valid


@pytest.mark.parametrize('bad', [
    {'agent': 'Bad Name'}, {'agent': '../x'}, {'agent': None}, {'outcome': 'failed'}, {'kind': 'other'},
    {'schema': 'tokenscope.usage.v2'}, {'started_at': '1'}, {'started_at': True}, {'started_at': float('nan')},
    {'input_tokens': -1}, {'input_tokens': 1.5}, {'input_tokens': True}, {'model': PROMPT}, {'session_id': 'http://x'},
    {'input_tokens': 10, 'cached_input_tokens': 11}, {'input_tokens': 10, 'cached_input_tokens': 6, 'cache_write_tokens': 5},
    {'output_tokens': 3, 'reasoning_tokens': 4}, {'ended_at': NOW - 6}, {'first_chunk_at': NOW - 6},
    {'kind': 'auxiliary', 'finish_reason': 'stop'}, {'error_type': 'Boom'}, {'status_code': 429},
    {'outcome': 'failure', 'status_code': 99}, {'prompt': PROMPT}, {PROMPT: 1},
    {'outcome': []}, {'outcome': {}}, {'kind': []}, {'kind': {}}, {'agent': 'con'}, {'agent': 'com1'}, {'agent': ['x']},
])
def test_validate_rejects(bad):
    with pytest.raises(ValueError) as exc:
        sdk.validate({**ev(), **bad})
    assert PROMPT not in str(exc.value)  # a reason never echoes event content


def test_kind_null_means_main_and_unhashable_values_do_not_abort_a_batch(tmp_path):
    assert sdk.validate(ev(kind=None))['kind'] == 'main'
    written, rejected = sdk.record_many([ev(event_id='a', outcome=[]), ev(event_id='b')], tmp_path)
    assert written == 1 and [i for i, _ in rejected] == [0]


def test_missing_required():
    for name in sdk.REQUIRED:
        event = ev()
        del event[name]
        with pytest.raises(ValueError, match=name):
            sdk.validate(event)
    with pytest.raises(ValueError):
        sdk.validate([ev()])


# --- storage ---------------------------------------------------------------------------------------------------

def test_missing_tokens_are_null_not_zero(tmp_path):
    sdk.record(ev(input_tokens=0), tmp_path)
    (row,) = rows(tmp_path)
    assert row[16] == 0 and row[17:] == (None,) * 7  # four token fields, the two split columns and the setup


def test_layout_idempotent_and_timing(tmp_path):
    event = ev(input_tokens=100, cached_input_tokens=60, first_chunk_at=NOW - 4.5, finish_reason='stop')
    assert sdk.record(event, tmp_path) is True
    assert sdk.record(event, tmp_path) is False
    assert len(rows(tmp_path)) == 1
    path = tmp_path / 'tokenscope' / 'agents' / 'bot' / 'tokenscope' / 'ledger.sqlite3'
    assert path.is_file()
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT * FROM request_timing').fetchall() == [('e1', NOW - 4.5, 'stop')]


def test_record_many_counts_and_indexes(tmp_path):
    written, rejected = sdk.record_many([ev(), ev(agent='other', event_id='e2'), {'agent': 'bot'}, ev()], tmp_path)
    assert written == 2 and [i for i, _ in rejected] == [2]
    assert len(rows(tmp_path, 'other')) == 1


def test_rejected_prompt_text_is_never_written(tmp_path):
    for bad in ({'note': PROMPT}, {'model': PROMPT}, {'event_id': PROMPT}):
        written, rejected = sdk.record_many([{**ev(), **bad}], tmp_path)
        assert written == 0 and len(rejected) == 1
    assert not (tmp_path / 'tokenscope' / 'agents').exists()


def test_track_records_success_and_failure(tmp_path):
    with sdk.track('bot', home=tmp_path, model='m1') as call:
        call['input_tokens'] = 7
    with pytest.raises(KeyError), sdk.track('bot', home=tmp_path, model='m1'):
        raise KeyError('x')
    ok, failed = sorted(rows(tmp_path), key=lambda r: r[3], reverse=True)
    assert (ok[3], ok[16]) == ('success', 7) and (failed[3], failed[14]) == ('failed', 'KeyError')


def test_track_never_raises_or_masks_the_callers_exception(tmp_path, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError('ledger trouble')
    monkeypatch.setattr(sdk, 'record', broken)
    with sdk.track('bot', home=tmp_path):
        pass  # recording failure is logged, not raised
    with pytest.raises(KeyError), sdk.track('bot', home=tmp_path):
        raise KeyError('x')  # the caller's error survives


@pytest.mark.parametrize('spoil', [lambda call: call.pop('started_at'), lambda call: call.clear()])
def test_track_survives_an_event_the_caller_spoiled(tmp_path, spoil):
    with sdk.track('bot', home=tmp_path) as call:
        spoil(call)
    with pytest.raises(ZeroDivisionError), sdk.track('bot', home=tmp_path) as call:
        spoil(call)
        raise ZeroDivisionError


def test_track_reraises_and_records_exceptions_of_any_class(tmp_path):
    class Odd(Exception):
        @property
        def status_code(self):
            raise RuntimeError('no response yet')
    for kind in (Odd, type('Zeit\u00fcberschreitung', (Exception,), {})):  # an identifier is ASCII: the name is unknown, the call is not
        with pytest.raises(kind), sdk.track('bot', home=tmp_path):
            raise kind('x')
    assert sorted((r[3], r[14]) for r in rows(tmp_path) if r[14]) == [('failed', 'Odd')]
    assert [r[3] for r in rows(tmp_path)] == ['failed', 'failed']


def test_track_interval_cannot_invert_on_a_clock_step(tmp_path, monkeypatch):
    real = time.time
    with sdk.track('bot', home=tmp_path):
        monkeypatch.setattr(time, 'time', lambda: real() - 3600)  # wall clock steps back an hour
    monkeypatch.setattr(time, 'time', real)
    (row,) = rows(tmp_path)
    assert row[12] >= row[11]  # ended_at >= started_at: recorded, not rejected
    with sdk.track('bot', home=tmp_path, started_at=NOW - 60) as call:  # caller's own start: wall clock end
        call['event_id'] = 'own'
    (own,) = [r for r in rows(tmp_path) if r[0] == 'own']
    assert own[11] == NOW - 60 and own[12] >= NOW


def test_agent_ledgers_are_pruned_on_write(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', '60')
    sdk.record(ev(event_id='old'), tmp_path)
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: real() + 3600)
    sdk.record(ev(event_id='new'), tmp_path)
    monkeypatch.setattr(time, 'time', real)
    assert [r[0] for r in rows(tmp_path)] == ['new']


# --- contract with the Hermes projection -------------------------------------------------------------------------

USAGE = {'input_tokens': 40, 'cache_read_tokens': 50, 'cache_write_tokens': 10, 'output_tokens': 9, 'reasoning_tokens': 4,
         'prompt_tokens': 100}
BASE = {'api_request_id': 'req1', 'session_id': 's1', 'turn_id': 't1', 'provider': 'p', 'model': 'm', 'api_mode': 'chat',
        'started_at': NOW - 5, 'ended_at': NOW - 4, 'retry_count': 1}


@pytest.mark.parametrize('hook, payload, event', [
    ('post_api_request', {**BASE, 'usage': USAGE, 'first_chunk_at': NOW - 4.5, 'finish_reason': 'stop'},
     dict(input_tokens=100, cached_input_tokens=50, cache_write_tokens=10, output_tokens=9, reasoning_tokens=4,
          first_chunk_at=NOW - 4.5, finish_reason='stop')),
    ('post_api_request', BASE, {}),
    ('api_request_error', {**BASE, 'error_type': 'RateLimitError', 'status_code': 429},
     dict(outcome='failure', error_type='RateLimitError', status_code=429)),
    ('post_auxiliary_call', {**BASE, 'usage': USAGE}, dict(kind='auxiliary', input_tokens=100, cached_input_tokens=50,
                                                          cache_write_tokens=10, output_tokens=9, reasoning_tokens=4)),
])
def test_sdk_row_equals_hermes_projection(hook, payload, event):
    projected = core.project(hook, payload)
    event = {'agent': 'bot', 'event_id': projected[0], 'outcome': 'success', 'started_at': BASE['started_at'],
             'ended_at': BASE['ended_at'], 'request_id': 'req1', 'session_id': 's1', 'turn_id': 't1', 'provider': 'p',
             'model': 'm', 'api_mode': 'chat', 'retry_count': 1, **event}
    row = sdk._row(sdk.validate(event))
    assert tuple(row) == tuple(projected) and row.timing == projected.timing


# --- reports see agents, Hermes-specific commands do not -------------------------------------------------------------

def make_home(tmp_path):
    core.record(tmp_path / 'tokenscope' / 'ledger.sqlite3', 'post_api_request',
                {**BASE, 'api_request_id': 'h1', 'usage': USAGE})
    sdk.record(ev(input_tokens=10, output_tokens=2), tmp_path)
    return tmp_path


def test_profile_dirs_agents_flag_and_exclude(tmp_path):
    make_home(tmp_path)
    assert [n for n, _ in sources.profile_dirs(tmp_path)] == ['default', 'agent:bot']
    assert [n for n, _ in sources.profile_dirs(tmp_path, agents=False)] == ['default']
    assert [n for n, _ in sources.profile_dirs(tmp_path, ['agent:bot'])] == ['agent:bot']
    for odd in ('Bad Name', 'con', '.hidden'):
        (tmp_path / 'tokenscope' / 'agents' / odd).mkdir()
    assert [n for n, _ in sources.profile_dirs(tmp_path)] == ['default', 'agent:bot']  # invalid names never listed
    (tmp_path / 'tokenscope' / 'agents' / 'bot' / 'tokenscope' / sources.EXCLUDE_MARKER).touch()
    assert [n for n, _ in sources.profile_dirs(tmp_path)] == ['default']


def test_agent_in_export_and_summary_not_in_hermes_views(tmp_path, capsys):
    home = make_home(tmp_path)
    code, out = run(['export', '--format', 'jsonl', '--home', str(home)], capsys)
    assert code == 0 and {json.loads(line)['profile'] for line in out.out.splitlines()} == {'default', 'agent:bot'}
    code, out = run(['week', '--json', '--home', str(home)], capsys)
    assert code == 0 and 'agent:bot' in out.out
    assert [r['profile'] for r in sources.latest_main_by_profile(home)] == ['default']
    assert sources.load_sessions(home) == {}
    code, out = run(['context', '--json', '--home', str(home)], capsys)
    said = json.loads(out.out)  # an SDK agent is named as unread: its events do not say which context a call is in
    assert [c['profile'] for c in said['chats']] == ['default']
    assert [(u['profile'], u['reason']) for u in said['unread']] == [('agent:bot', sources.SDK_CONTEXT)]


def test_an_event_waits_for_another_writer_and_is_not_lost(tmp_path, monkeypatch):
    sdk.record(ev(), tmp_path)
    other = sqlite3.connect(sdk.ledger_path(tmp_path, 'bot'), isolation_level=None, check_same_thread=False)
    other.execute('BEGIN IMMEDIATE')  # another process in the middle of a write, for longer than core.WRITER_TIMEOUT
    monkeypatch.setattr(sdk, 'BUSY_WAIT', 30.0)
    release = threading.Timer(core.WRITER_TIMEOUT * 6, other.execute, ['ROLLBACK'])
    release.start()
    with sdk.track('bot', home=tmp_path, event_id='e2'):
        pass
    release.join()
    assert [r[0] for r in rows(tmp_path)] == ['e1', 'e2']
    other.execute('BEGIN IMMEDIATE')
    monkeypatch.setattr(sdk, 'BUSY_WAIT', 0.1)
    with pytest.raises(sqlite3.OperationalError, match='locked'):  # said, not waited for without end
        sdk.record(ev(event_id='e3'), tmp_path)
    other.close()


# --- CLI ---------------------------------------------------------------------------------------------------------------

def test_cli_exit_codes_and_dry_run(tmp_path, capsys, monkeypatch):
    good, bad = json.dumps(ev(event_id='a')), json.dumps({**ev(event_id='b'), 'note': PROMPT})
    home = str(tmp_path)
    code, out = run(['record', '-', '--dry-run', '--home', home], capsys, f'{good}\n{bad}\n', monkeypatch)
    assert code == 1 and 'line 2' in out.out and PROMPT not in out.out and not (tmp_path / 'tokenscope').exists()
    code, out = run(['record', '--home', home], capsys, f'{good}\n\nnot json\n', monkeypatch)
    assert code == 1 and 'written 1' in out.out and 'line 3: invalid JSON' in out.out
    code, out = run(['record', '--home', home], capsys, json.dumps(ev(event_id='a'), indent=2), monkeypatch)
    assert code == 0 and 'duplicates 1' in out.out
    code, _ = run(['record', str(tmp_path / 'missing.ndjson'), '--home', home], capsys)
    assert code == 3
    assert len(rows(tmp_path)) == 1
    bom = tmp_path / 'bom.ndjson'
    bom.write_bytes(b'\xef\xbb\xbf' + json.dumps(ev(event_id='c')).encode() + b'\n')
    code, out = run(['record', str(bom), '--home', home], capsys)
    assert code == 0 and 'written 1' in out.out
    class Tty(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr('sys.stdin', Tty(''))
    assert main(['record', '--home', home]) == 3
    monkeypatch.setattr('sys.stdin', None)
    assert main(['record', '--home', home]) == 3
    src = tmp_path / 'one.ndjson'
    src.write_text(json.dumps(ev(event_id='d')) + '\n', encoding='utf-8')
    def full(*_a, **_k):
        raise core.LedgerFull('TokenScope ledger disk budget exhausted')
    with monkeypatch.context() as m:
        m.setattr(sdk, 'admit', full)
        assert main(['record', str(src), '--home', home]) == 2
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', 'lots')
    assert main(['record', str(src), '--home', home]) == 3

def test_record_reads_stdin_as_utf8_and_splits_lines_at_newlines_only(tmp_path, capsys, monkeypatch):
    data = '\ufeff' + json.dumps(ev(event_id='a')) + '\r\n' + json.dumps(ev(event_id='b', model='x\u2028y'), ensure_ascii=False) + '\n{}\n'
    monkeypatch.setattr('sys.stdin', io.TextIOWrapper(io.BytesIO(data.encode()), encoding='cp1252'))  # a Windows console
    assert main(['record', '--home', str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert 'written 1, duplicates 0, rejected 2' in out and 'line 2: model' in out and 'line 3: missing' in out
    monkeypatch.setattr('sys.stdin', io.TextIOWrapper(io.BytesIO(b'\xff\xfe{'), encoding='utf-8'))
    assert main(['record', '--home', str(tmp_path)]) == 3


def test_measurement_health_observed_evidence(tmp_path, capsys, monkeypatch):
    """Coverage is per observed row, not lifetime/agent liveness or an efficiency verdict."""
    home = tmp_path / 'home'
    sdk.record_many([ev(event_id='e1', input_tokens=0, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0),
                     ev(event_id='e2', input_tokens=10, output_tokens=5, cached_input_tokens=2),
                     ev(event_id='e3', outcome='failure')], home=home)
    path = sdk.ledger_path(home, 'bot')
    # A legacy or damaged-but-readable row may contain contradictory counters;
    # the present SDK correctly rejects such new events.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE requests SET cached_input_tokens=11 WHERE event_id LIKE '%e2' OR request_id='e2'")
        db.execute("INSERT OR REPLACE INTO observer_health VALUES ('dropped', 2)")
    original = path.read_bytes()
    evidence = sdk.measurement_health(path)
    assert evidence['ledger'] == 'readable'
    assert evidence['observed_rows'] == 3
    assert evidence['counter_coverage']['input_tokens'] == {'reported': 2, 'missing': 1}
    assert evidence['counter_coverage']['cache_write_tokens'] == {'reported': 1, 'missing': 2}
    assert evidence['contradictory_cache_rows'] == 1
    assert evidence['observer_counters'] == {'dropped': 2, 'duplicates': None}
    assert evidence['active_agents'] is None
    # the accepted write above, not a call time (these calls carry their own started_at): #143
    assert abs(evidence['last_successful_ingestion_at'] - time.time()) < 60
    assert evidence['efficiency_conclusion'] == 'not_established'
    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    assert main(['--db', str(path), 'doctor']) == 0
    assert json.loads(capsys.readouterr().out)['measurement_health'] == evidence
    assert path.read_bytes() == original
    assert 'e1' not in json.dumps(evidence) and 'e2' not in json.dumps(evidence)


def test_measurement_health_missing_corrupt_and_empty(tmp_path, capsys, monkeypatch):
    missing = tmp_path / 'missing.sqlite3'
    unavailable = tmp_path / 'corrupt.sqlite3'
    unavailable.write_bytes(b'not a database')
    assert sdk.measurement_health(missing)['ledger'] == 'not_initialized'
    assert sdk.measurement_health(unavailable)['ledger'] == 'unavailable'
    assert sdk.measurement_health(missing)['observed_rows'] is None
    assert sdk.measurement_health(unavailable)['observed_rows'] is None
    empty = tmp_path / 'empty.sqlite3'
    db = core.connect_writer(empty)
    db.close()
    evidence = sdk.measurement_health(empty)
    assert evidence['ledger'] == 'readable' and evidence['observed_rows'] == 0
    assert evidence['counter_coverage']['output_tokens'] == {'reported': 0, 'missing': 0}
    assert evidence['observer_counters']['dropped'] is None


    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    assert main(['--db', str(unavailable), 'doctor']) == 1
    assert json.loads(capsys.readouterr().out)['measurement_health']['ledger'] == 'unavailable'
    with sqlite3.connect(empty) as db:
        db.execute(f'PRAGMA user_version = {core.LEDGER_SCHEMA_VERSION + 1}')
    assert sdk.measurement_health(empty)['ledger'] == 'unsupported_schema'
    assert main(['--db', str(empty), 'doctor']) == 1
    assert json.loads(capsys.readouterr().out)['measurement_health']['ledger'] == 'unsupported_schema'
