import io
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from tokenscope import export, otel, sdk
from tokenscope.cli import main

NOW = time.time()
SENTINEL = 'SENTINEL-7f3a9c-do-not-store'
WHEN = round(NOW - 30, 3)


def val(v):
    """An OTLP/JSON AnyValue; ints are strings, as protobuf-JSON encodes int64."""
    if isinstance(v, bool):
        return {'boolValue': v}
    if isinstance(v, int):
        return {'intValue': str(v)}
    if isinstance(v, float):
        return {'doubleValue': v}
    return {'stringValue': v}


def kv(**attrs):
    return [{'key': k.replace('__', '.'), 'value': val(v)} for k, v in attrs.items()]


def log_doc(*records, service='claude-code'):
    return {'resourceLogs': [{'resource': {'attributes': kv(service__name=service)},
                              'scopeLogs': [{'scope': {'name': 'com.anthropic.claude_code.events'},
                                             'logRecords': list(records)}]}]}


def request_event(**over):
    """A claude_code.api_request log record built from the attribute list in Claude Code's monitoring docs."""
    attrs = {'event__name': 'api_request', 'event__timestamp': '2026-12-13T10:00:00.000Z', 'event__sequence': 7,
             'session__id': 'sess-1', 'prompt__id': '5b0b2f1e-aaaa-4bbb-8ccc-0123456789ab', 'model': 'claude-sonnet-5',
             'cost_usd': 0.0123, 'cost_usd_micros': 12300, 'duration_ms': 2000, 'ttft_ms': 500, 'input_tokens': 100,
             'output_tokens': 50, 'cache_read_tokens': 800, 'cache_creation_tokens': 100, 'request_id': 'req_011abc',
             'user__email': SENTINEL + '@example.com', 'user__account_uuid': SENTINEL, 'organization__id': SENTINEL,
             **over}
    attrs = {k: v for k, v in attrs.items() if v is not None}
    return {'timeUnixNano': str(round(WHEN * 1e9)), 'body': {'stringValue': 'claude_code.api_request'},
            'attributes': kv(**attrs)}


def span_doc(*spans, service='hermes-agent'):
    return {'resourceSpans': [{'resource': {'attributes': kv(service__name=service)},
                               'scopeSpans': [{'scope': {'name': 't'}, 'spans': list(spans)}]}]}


def ledger(home, agent):
    path = sdk.ledger_path(home, agent)
    if not path.exists():
        return []
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute('SELECT * FROM requests ORDER BY started_at, event_id')]
    finally:
        db.close()


def timing(home, agent, event_id):
    db = sqlite3.connect(sdk.ledger_path(home, agent))
    try:
        return db.execute('SELECT first_chunk_at, finish_reason FROM request_timing WHERE event_id = ?',
                          (event_id,)).fetchone()
    finally:
        db.close()


def write(tmp_path, *docs, name='in.json'):
    path = tmp_path / name
    path.write_text('\n'.join(json.dumps(d) for d in docs) + '\n', encoding='utf-8')
    return str(path)


def cli(args, capsys):
    code = main(args)
    out = capsys.readouterr()
    return code, out.out, out.err


# --- Claude Code mapping ----------------------------------------------------------------------------------------

def test_api_request_maps_to_canonical_total(tmp_path):
    home = tmp_path / 'home'
    r = otel.ingest([log_doc(request_event())], home=home)
    assert (r['records'], r['mapped'], r['written'], r['rejected']) == (1, 1, 1, 0)
    (row,) = ledger(home, 'claude-code')
    assert row['input_tokens'] == 100 + 800 + 100  # uncached + cache read + cache write = TokenScope's total prompt
    assert (row['cached_input_tokens'], row['cache_write_tokens'], row['output_tokens']) == (800, 100, 50)
    assert (row['provider'], row['model'], row['api_mode'], row['kind']) == ('anthropic', 'claude-sonnet-5', None, 'main')
    assert (row['session_id'], row['turn_id'], row['request_id']) == ('sess-1', '5b0b2f1e-aaaa-4bbb-8ccc-0123456789ab',
                                                                       'req_011abc')
    assert row['outcome'] == 'success' and row['error_type'] is None and row['status_code'] is None
    assert row['ended_at'] == pytest.approx(WHEN) and row['started_at'] == pytest.approx(WHEN - 2)
    assert timing(home, 'claude-code', row['event_id'])[0] == pytest.approx(WHEN - 2 + 0.5)  # ttft_ms from the start


def test_unknown_stays_null(tmp_path):
    home = tmp_path / 'home'
    bare = request_event(duration_ms=None, ttft_ms=None, input_tokens=None, cache_read_tokens=None,
                         cache_creation_tokens=None, output_tokens=None, model=None, request_id=None,
                         session__id=None, prompt__id=None)
    assert otel.ingest([log_doc(bare)], home=home)['written'] == 1
    (row,) = ledger(home, 'claude-code')
    assert row['started_at'] == pytest.approx(WHEN) and row['ended_at'] is None  # no duration: end unknown
    for field in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'model', 'session_id',
                  'turn_id', 'retry_count', 'reasoning_tokens'):
        assert row[field] is None, field
    # one missing part makes the TOTAL unknown (a missing cache count is not 0); the known parts are still kept
    partial = request_event(cache_creation_tokens=None, request_id='req_2')
    otel.ingest([log_doc(partial)], home=home)
    row = [r for r in ledger(home, 'claude-code') if r['request_id'] == 'req_2'][0]
    assert row['input_tokens'] is None and row['cached_input_tokens'] == 800 and row['cache_write_tokens'] is None
    assert timing(home, 'claude-code', row['event_id']) is not None  # ttft known, so first_chunk_at stored


def test_ttft_beyond_duration_is_unknown(tmp_path):
    home = tmp_path / 'home'
    otel.ingest([log_doc(request_event(ttft_ms=5000))], home=home)
    (row,) = ledger(home, 'claude-code')
    assert timing(home, 'claude-code', row['event_id']) is None


def test_api_error_is_failure_without_message(tmp_path):
    home = tmp_path / 'home'
    err = request_event(event__name='api_error', error=f'overloaded {SENTINEL}', status_code=529, request_id='req_err',
                        ttft_ms=None, attempt=3)
    assert otel.ingest([log_doc(err)], home=home)['written'] == 1
    (row,) = ledger(home, 'claude-code')
    assert (row['outcome'], row['status_code'], row['error_type']) == ('failed', 529, None)
    assert row['input_tokens'] is None and row['output_tokens'] is None  # an error carries no usage: unknown, not 0


def test_other_events_are_skipped_not_errors(tmp_path):
    home = tmp_path / 'home'
    other = request_event(event__name='tool_result')
    r = otel.ingest([log_doc(other, request_event())], home=home)
    assert r['skipped'] == {'unsupported event name': 1} and r['written'] == 1 and r['rejected'] == 0


def test_agent_override_and_service_name(tmp_path):
    home = tmp_path / 'home'
    otel.ingest([log_doc(request_event())], agent='my-bot', home=home)
    assert len(ledger(home, 'my-bot')) == 1 and ledger(home, 'claude-code') == []
    span = {'traceId': 'a' * 32, 'spanId': 'b' * 16, 'startTimeUnixNano': str(round(WHEN * 1e9)),
            'attributes': kv(gen_ai__operation__name='chat'), 'status': {'code': 1}}
    r = otel.ingest([span_doc(span, service='Not A Name')], home=home)  # no valid agent anywhere: not guessed
    assert r['written'] == 0 and r['rejected'] == 1
    assert otel.ingest([span_doc(span, service='Not A Name')], agent='x1', home=home)['written'] == 1


# --- privacy ----------------------------------------------------------------------------------------------------

def test_sentinels_never_reach_disk_or_output(tmp_path, capsys):
    home = tmp_path / 'home'
    leaky = {'user__email': SENTINEL, 'prompt': SENTINEL, 'body': SENTINEL, 'error': SENTINEL, 'tool_input': SENTINEL,
             'message': SENTINEL, 'event__timestamp': '2026-12-13T10:00:00Z'}
    ok = request_event(**leaky)
    bad_model = request_event(model=f'has spaces {SENTINEL}', request_id='req_bad', **leaky)  # rejected by validate
    err = request_event(event__name='api_error', request_id='req_e', **leaky)
    ok['body'] = {'stringValue': SENTINEL}
    ok['attributes'] += [{'key': 'nested', 'value': {'kvlistValue': {'values': kv(secret=SENTINEL)}}}]
    path = write(tmp_path, log_doc(ok, bad_model, err))
    code, out, err_out = cli(['ingest', 'otlp', path, '--home', str(home)], capsys)
    assert code == 1 and 'rejected 1' in out  # the bad model is rejected, and the message does not repeat it
    code2, out2, err2 = cli(['ingest', 'otlp', path, '--home', str(home), '--json', '--dry-run'], capsys)
    blob = b''.join(p.read_bytes() for p in home.rglob('*') if p.is_file())
    assert blob and SENTINEL.encode() not in blob
    assert SENTINEL not in out + err_out + out2 + err2
    assert 'user.email' not in out and 'cost' not in out


# --- documents and CLI ------------------------------------------------------------------------------------------

def test_ndjson_multiple_documents_and_idempotent_reingest(tmp_path, capsys):
    home = tmp_path / 'home'
    docs = [log_doc(request_event(request_id=f'req_{i}', event__sequence=i)) for i in range(3)]
    path = write(tmp_path, *docs)
    code, out, _ = cli(['ingest', 'otlp', path, '--home', str(home), '--json'], capsys)
    first = json.loads(out)
    assert code == 0 and (first['documents'], first['records'], first['written'], first['duplicates']) == (3, 3, 3, 0)
    code, out, _ = cli(['ingest', 'otlp', path, '--home', str(home), '--json'], capsys)
    again = json.loads(out)
    assert code == 0 and (again['written'], again['duplicates']) == (0, 3)
    assert len(ledger(home, 'claude-code')) == 3


def test_event_id_without_request_id_is_stable(tmp_path):
    home = tmp_path / 'home'
    doc = log_doc(request_event(request_id=None))
    assert otel.ingest([doc], home=home)['written'] == 1
    assert otel.ingest([doc], home=home)['written'] == 0
    assert otel.ingest([log_doc(request_event(request_id=None, event__sequence=8))], home=home)['written'] == 1


def test_pretty_printed_single_document_and_bom(tmp_path, capsys):
    home = tmp_path / 'home'
    path = tmp_path / 'p.json'
    path.write_text('\ufeff' + json.dumps(log_doc(request_event()), indent=2), encoding='utf-8')
    assert cli(['ingest', 'otlp', str(path), '--home', str(home)], capsys)[0] == 0
    assert len(ledger(home, 'claude-code')) == 1


def test_dry_run_writes_nothing(tmp_path, capsys):
    home = tmp_path / 'home'
    code, out, _ = cli(['ingest', 'otlp', write(tmp_path, log_doc(request_event())), '--dry-run', '--home', str(home)],
                       capsys)
    assert code == 0 and 'valid 1' in out and not home.exists()


def test_stdin(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(log_doc(request_event()))))
    assert cli(['ingest', 'otlp', '-', '--home', str(tmp_path / 'h')], capsys)[0] == 0


def test_no_input_guard(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr('sys.stdin', None)
    code, _, err = cli(['ingest', 'otlp', '--home', str(tmp_path)], capsys)
    assert code == 3 and 'pipe' in err


def test_invalid_inputs_exit_3(tmp_path, capsys):
    bad = tmp_path / 'bad.json'
    bad.write_text('{"resourceLogs": [', encoding='utf-8')
    proto = tmp_path / 'p.bin'
    proto.write_bytes(b'\x0a\x8b\xff\xfe\x12\x00\x80')  # protobuf-looking bytes: not UTF-8
    other = tmp_path / 'o.json'
    other.write_text('{"hello": 1}', encoding='utf-8')
    for path, hint in ((bad, 'protobuf'), (proto, 'protobuf'), (other, 'resourceSpans'), (tmp_path / 'missing', 'read')):
        code, out, err = cli(['ingest', 'otlp', str(path), '--home', str(tmp_path / 'h')], capsys)
        assert code == 3 and hint in err, (path, err)
    assert 'Collector' in cli(['ingest', 'otlp', str(proto)], capsys)[2]
    assert cli(['ingest', 'otlp', str(other), '--agent', 'Bad Name'], capsys)[0] == 3


def test_ledger_not_writable_exit_2(tmp_path, capsys, monkeypatch):
    def broken(events, home=None):
        raise PermissionError('nope')
    monkeypatch.setattr(sdk, 'record_many', broken)
    assert cli(['ingest', 'otlp', write(tmp_path, log_doc(request_event())), '--home', str(tmp_path / 'h')],
               capsys)[0] == 2


# --- GenAI spans and the export round trip ----------------------------------------------------------------------

def test_export_ingest_round_trip(tmp_path, capsys):
    src, dst = tmp_path / 'src', tmp_path / 'dst'
    t = round(NOW - 100, 6)  # microsecond precision, the export's resolution; arbitrary digits stress float conversion
    events = [
        {'agent': 'bot', 'event_id': 'e1', 'outcome': 'success', 'started_at': t, 'ended_at': round(t + 2.5, 6),
         'provider': 'anthropic', 'model': 'claude-x', 'api_mode': 'messages', 'session_id': 's1', 'input_tokens': 1000,
         'cached_input_tokens': 700, 'cache_write_tokens': 100, 'output_tokens': 40, 'reasoning_tokens': 5,
         'retry_count': 1},
        {'agent': 'bot', 'event_id': 'e2', 'outcome': 'failure', 'started_at': round(t + 5, 6), 'ended_at': round(t + 6, 6),
         'provider': 'openai', 'model': 'gpt-z', 'error_type': 'rate_limit', 'status_code': 429},
        {'agent': 'bot', 'event_id': 'e3', 'outcome': 'success', 'started_at': round(t + 9.123457, 6), 'ended_at': round(t + 9.373457, 6),
         'kind': 'auxiliary'},  # no usage at all: stays NULL
    ]
    assert sdk.record_many(events, src) == (3, [])
    rows = export.load_rows(src, None, None, True)
    assert len(rows) == 3
    path = tmp_path / 'export.json'
    path.write_text(json.dumps(export.otlp(rows, include_ids=True)), encoding='utf-8')
    assert cli(['ingest', 'otlp', str(path), '--agent', 'bot', '--home', str(dst)], capsys)[0] == 0
    keep = ('kind', 'outcome', 'session_id', 'provider', 'model', 'api_mode', 'started_at', 'ended_at', 'retry_count',
            'error_type', 'status_code', 'input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens',
            'reasoning_tokens')
    before = [{k: r[k] for k in keep} for r in ledger(src, 'bot')]
    after = [{k: r[k] for k in keep} for r in ledger(dst, 'bot')]
    assert len(after) == 3 and after == before
    # and the service.name default: no --agent uses the export's resource (hermes-agent)
    assert otel.ingest([json.loads(path.read_text(encoding='utf-8'))], home=tmp_path / 'd2')['written'] == 3
    assert len(ledger(tmp_path / 'd2', 'hermes-agent')) == 3


def test_span_without_usage_and_other_operations(tmp_path):
    home = tmp_path / 'home'
    base = {'traceId': 'c' * 32, 'spanId': 'd' * 16, 'startTimeUnixNano': str(round(WHEN * 1e9))}
    tool = {**base, 'spanId': 'e' * 16, 'attributes': kv(gen_ai__operation__name='execute_tool')}
    http = {**base, 'spanId': 'f' * 16, 'attributes': kv(http__method='GET')}
    chat = {**base, 'attributes': kv(gen_ai__operation__name='chat', gen_ai__usage__input_tokens=12),
            'status': {'code': 2}}
    r = otel.ingest([span_doc(tool, http, chat)], home=home)
    assert r['skipped'] == {'unsupported span': 2} and r['written'] == 1 and r['rejected'] == 0
    (row,) = ledger(home, 'hermes-agent')
    assert row['outcome'] == 'failed' and row['input_tokens'] == 12 and row['output_tokens'] is None
    assert row['ended_at'] is None


# --- receiver ---------------------------------------------------------------------------------------------------

@pytest.fixture
def receiver(tmp_path):
    lines = []
    server = otel.Server('127.0.0.1', 0, None, tmp_path / 'home', 4000, lines.append)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.url = f'http://127.0.0.1:{server.server_address[1]}'
    server.lines, server.home_dir = lines, tmp_path / 'home'
    yield server
    server.shutdown()
    thread.join(10)
    server.server_close()


def send(server, path='/v1/logs', body=None, method='POST', headers=None, raw=None):
    data = raw if raw is not None else json.dumps(body).encode()
    req = urllib.request.Request(server.url + path, data=data if method == 'POST' else None, method=method,
                                 headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read()), dict(resp.headers)
    except urllib.error.HTTPError as err:
        with err:
            return err.code, json.loads(err.read()), dict(err.headers)


def test_receiver_accepts_json_and_writes(receiver):
    status, body, headers = send(receiver, body=log_doc(request_event()), headers={'Content-Type': 'application/json; charset=utf-8'})
    assert (status, body) == (200, {})
    assert not any(h.lower().startswith('access-control') for h in headers)
    assert len(ledger(receiver.home_dir, 'claude-code')) == 1
    assert send(receiver, body=log_doc(request_event()))[0] == 200  # replay is a no-op
    assert len(ledger(receiver.home_dir, 'claude-code')) == 1
    assert any('written 1' in line for line in receiver.lines) and SENTINEL not in ''.join(receiver.lines)
    span = {'traceId': 'a' * 32, 'spanId': 'b' * 16, 'startTimeUnixNano': str(round(WHEN * 1e9)),
            'attributes': kv(gen_ai__operation__name='chat', gen_ai__request__model='bad model name')}
    status, body, _ = send(receiver, '/v1/traces', span_doc(span))  # rejected by validate -> partial success
    assert status == 200 and body == {'partialSuccess': {'rejectedSpans': 1}}


def test_receiver_refuses(receiver):
    good = log_doc(request_event())
    assert send(receiver, body=good, headers={'Content-Type': 'application/x-protobuf'})[0] == 415
    assert send(receiver, body=good, headers={'Content-Type': 'text/plain'})[0] == 415
    assert send(receiver, body=good, headers={'Content-Encoding': 'gzip'})[0] == 415
    assert send(receiver, body=good, headers={'Host': 'evil.example:4318'})[0] == 403
    assert send(receiver, body=good, headers={'Host': 'localhost.evil.example'})[0] == 403
    assert send(receiver, body=good, headers={'Host': f'localhost:{receiver.server_address[1]}'})[0] == 200
    assert send(receiver, raw=b'x' * 4001)[0] == 413
    assert send(receiver, raw=b'not json')[0] == 400
    assert send(receiver, '/v1/metrics', good)[0] == 404
    for method in ('GET', 'OPTIONS', 'PUT', 'DELETE'):
        status, _, headers = send(receiver, method=method)
        assert status == 405 and headers['Allow'] == 'POST'
        assert not any(h.lower().startswith('access-control') for h in headers)
    assert len(ledger(receiver.home_dir, 'claude-code')) == 1  # only the one valid post landed


@pytest.mark.parametrize('host', ['0.0.0.0', '192.168.1.5', '', 'example.com'])
def test_receiver_refuses_non_loopback_without_binding(host, capsys, monkeypatch):
    def no_bind(*a, **k):
        raise AssertionError('must not bind')
    monkeypatch.setattr(otel.http.server.ThreadingHTTPServer, '__init__', no_bind)
    code, _, err = cli(['otlp-receiver', '--host', host, '--port', '0'], capsys)
    assert code == 3 and 'loopback' in err
