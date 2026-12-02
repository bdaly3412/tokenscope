import json

from tokenscope.context import FixtureContext, MAX_CHARS, MAX_FILE_BYTES, MAX_REQUESTS, inspect_fixture
from tokenscope.cli import main


def test_inspect_reports_only_completed_fixture_replay(tmp_path, capsys):
    db = tmp_path / 'ledger.sqlite3'
    observer = FixtureContext(db, 12345)
    marker = 'private user text'
    common = dict(api_mode='chat_completions', provider='custom', model='fixture-model',
                  base_url='http://127.0.0.1:12345/v1', session_id='private-session')
    messages = [{'role': 'system', 'content': 'private system'}, {'role': 'user', 'content': marker}]
    for i in range(2):
        observer.pre(**common, request_messages=messages, api_request_id=f'private-request-{i}', started_at=float(i))
        observer.post(**common, api_request_id=f'private-request-{i}', started_at=float(i),
                      usage={'prompt_tokens': 21, 'output_tokens': 8})
    observer.pre(**common, request_messages=messages, api_request_id='unfinished', started_at=3.0)
    observer.close()
    assert main(['--db', str(db), 'context', 'inspect']) == 0
    output = capsys.readouterr().out
    assert 'private' not in output
    report = json.loads(output)
    assert [r['message_index'] for r in report['requests']] == [1, 1]
    assert [r['fixture_usage']['prompt_tokens'] for r in report['requests']] == [21, 21]
    assert [r['slot_observation'] for r in report['requests']] == ['first_observed', 'same_slot_replay']
    assert [r['unexplained_prompt_gap_diagnostic'] for r in report['requests']] == [16, 16]
    assert 'not reconciled' in report['prompt_gap_method']
    component, = report['analysis']['components']
    assert component['source'] == 'chat_user_text'
    assert component['requests_present'] == 2
    assert component['repeated_estimate'] == 5
    assert component['forecast_token_exposures'] is None
    assert 'fingerprint' not in component
    assert report['analysis']['measured_savings'] is None
    assert not db.exists()


def test_capture_abstains_on_nonfixture_or_unsupported_slots_and_caps_file(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    observer = FixtureContext(db, 12345)
    common = dict(api_mode='chat_completions', provider='custom', model='fixture-model', session_id='s')
    fixture = 'http://127.0.0.1:12345/v1'
    plain = [{'role': 'user', 'content': 'same text'}]
    observer.pre(**common, base_url='http://localhost:12345/v1', api_request_id='outside',
                 started_at=1.0, request_messages=plain)
    observer.post(**common, base_url=fixture, api_request_id='outside', started_at=1.0)
    for i, content in enumerate(([{'type': 'text', 'text': 'multipart'}], 'a' * (MAX_CHARS + 1))):
        observer.pre(**common, base_url=fixture, api_request_id=f'unsupported-{i}', started_at=1.0,
                     request_messages=[{'role': 'user', 'content': content}, *plain])
    for i in range(MAX_REQUESTS + 1):
        attempt = dict(common, base_url=fixture, api_request_id=f'limit-{i}', started_at=1.0)
        observer.pre(**attempt, request_messages=plain)
        observer.post(**dict(attempt, started_at=2.0), usage={'prompt_tokens': 999})
        observer.post(**attempt, usage={'prompt_tokens': 0, 'output_tokens': True})
        observer.post(**attempt, usage={'prompt_tokens': 999})
    observer.close()
    report = inspect_fixture(db)
    assert report['skipped'] == dict(attempt_limit=1, unsupported_slot=2, incomplete=0)
    assert len(report['requests']) == MAX_REQUESTS
    assert all(r['fixture_usage']['prompt_tokens'] == 0 and r['fixture_usage']['output_tokens'] is None
               for r in report['requests'])
    assert db.with_name('context-fixture.json').stat().st_size <= MAX_FILE_BYTES


def test_inspect_is_read_only_and_rejects_oversized_evidence(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    assert inspect_fixture(db)['status'] == 'not_captured'
    assert not list(tmp_path.iterdir())
    db.with_name('context-fixture.json').write_bytes(b' ' * (MAX_FILE_BYTES + 1))
    assert inspect_fixture(db)['status'] == 'invalid'


def test_same_text_in_different_sessions_or_slots_is_not_a_replay(tmp_path):
    db = tmp_path / 'ledger.sqlite3'
    observer = FixtureContext(db, 12345)
    for i, (session, index) in enumerate((('s', 0), ('s', 1), ('other', 0), ('s', 0))):
        attempt = dict(api_mode='chat_completions', provider='custom', model='fixture-model',
                       base_url='http://127.0.0.1:12345/v1', session_id=session,
                       api_request_id=f'call-{i}', started_at=1.0)
        messages = [{'role': 'system'}] * index + [{'role': 'user', 'content': 'same text'}]
        observer.pre(**attempt, request_messages=messages)
        observer.post(**attempt)
    observer.close()
    rows = inspect_fixture(db)['requests']
    assert [r['component'] for r in rows] == [1, 2, 3, 1]
    assert all(r['unexplained_prompt_gap_diagnostic'] is None for r in rows)
