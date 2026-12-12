import csv
import io
import json
import re
import time

from tokenscope import export
from tokenscope.cli import main
from tokenscope.core import record
from tokenscope.sources import sid8

NOW = time.time()


def call(db, n, sid, start, end, inp=None, write=0, read=0, out=10, **extra):
    usage = None if inp is None else {'input_tokens': inp - read - write, 'cache_read_tokens': read,
                                      'cache_write_tokens': write, 'output_tokens': out, 'prompt_tokens': inp}
    payload = {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start, 'ended_at': end, 'provider': 'prov',
               'model': 'm1', **extra}
    if usage:
        payload['usage'] = usage
    assert record(db, 'post_api_request', payload)


def make_home(tmp_path):
    home = tmp_path / 'hermes'
    (home / 'profiles' / 'coder').mkdir(parents=True)
    old, new = NOW - 10 * 86400, NOW - 600
    call(home / 'tokenscope' / 'ledger.sqlite3', 1, 'sess-secret', old, old + 1, 1000, write=200, read=300)
    call(home / 'tokenscope' / 'ledger.sqlite3', 2, 'sess-secret', new, new + 2.5, 500, read=100, out=7)
    call(home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3', 3, 'other', new + 5, new + 6)  # no usage
    assert record(home / 'tokenscope' / 'ledger.sqlite3', 'api_request_error',
                  {'api_request_id': 'r4', 'session_id': 'sess-secret', 'started_at': new + 9, 'ended_at': new + 10,
                   'provider': 'prov', 'model': 'm1', 'error_type': 'RateLimitError', 'status_code': 429})
    return home


def run(capsys, home, *args):
    code = main(['export', '--home', str(home), *args])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_csv_header_and_null_stays_empty(tmp_path, capsys):
    code, out, _ = run(capsys, make_home(tmp_path), '--format', 'csv')
    rows = list(csv.DictReader(io.StringIO(out)))
    assert code == 0 and out.splitlines()[0].split(',') == list(export.COLUMNS)
    assert len(rows) == 3  # successful calls only
    nousage = next(r for r in rows if r['profile'] == 'coder')
    assert nousage['input_tokens'] == '' and nousage['cache_write_tokens'] == '' and nousage['weighted'] == ''
    assert nousage['error_type'] == '' and nousage['status_code'] == ''
    full = rows[0]
    assert full['input_tokens'] == '1000' and full['cached_input_tokens'] == '300' and full['duration_ms'] == '1000'
    assert full['started_at'].endswith('Z') and float(full['started_at_epoch']) > 0
    assert float(full['weighted']) == 500 * 1 + 300 * 0.1 + 200 * 1.25 + 10 * 5


def test_jsonl_null_and_hashing(tmp_path, capsys):
    home = make_home(tmp_path)
    recs = [json.loads(line) for line in run(capsys, home, '--format', 'jsonl')[1].splitlines()]
    assert recs[1]['session_id'] == sid8('sess-secret') and re.fullmatch(r'[0-9a-f]{8}', recs[1]['event_id'])
    nousage = next(r for r in recs if r['profile'] == 'coder')
    assert nousage['input_tokens'] is None and nousage['weighted'] is None
    raw = run(capsys, home, '--format', 'jsonl', '--include-session-ids')[1]
    assert 'sess-secret' in raw and 'sess-secret' not in json.dumps(recs)


def test_otlp_structure(tmp_path, capsys):
    home = make_home(tmp_path)
    code, out, _ = run(capsys, home, '--format', 'otlp-json', '--all-outcomes')
    doc = json.loads(out)
    rs = doc['resourceSpans'][0]
    res = {a['key']: a['value'] for a in rs['resource']['attributes']}
    assert code == 0 and res['service.name'] == {'stringValue': 'hermes-agent'}
    spans = rs['scopeSpans'][0]['spans']
    assert len(spans) == 4
    for s in spans:
        assert re.fullmatch(r'[0-9a-f]{32}', s['traceId']) and re.fullmatch(r'[0-9a-f]{16}', s['spanId'])
        assert s['kind'] == 3 and s['name'] == 'chat m1'
        assert s['startTimeUnixNano'].isdigit() and s['endTimeUnixNano'].isdigit()
        assert int(s['endTimeUnixNano']) >= int(s['startTimeUnixNano'])
    assert len({s['spanId'] for s in spans}) == 4
    attrs = [{a['key']: a['value'] for a in s['attributes']} for s in spans]
    first = attrs[0]
    assert first['gen_ai.operation.name'] == {'stringValue': 'chat'}
    assert first['gen_ai.provider.name'] == {'stringValue': 'prov'}
    assert first['gen_ai.request.model'] == {'stringValue': 'm1'}
    assert first['gen_ai.usage.input_tokens'] == {'intValue': '1000'}
    assert first['gen_ai.usage.output_tokens'] == {'intValue': '10'}
    assert first['gen_ai.usage.cache_read.input_tokens'] == {'intValue': '300'}
    assert first['gen_ai.usage.cache_write.input_tokens'] == {'intValue': '200'}
    assert 'error.type' not in first and spans[0]['status'] == {'code': 1}
    nousage = next(a for a in attrs if a['tokenscope.profile'] == {'stringValue': 'coder'})
    assert not any(k.startswith('gen_ai.usage') for k in nousage)  # unknown is omitted, not zero
    failed = attrs[-1]
    assert failed['error.type'] == {'stringValue': 'RateLimitError'} and failed['tokenscope.outcome']['stringValue'] != 'success'
    assert spans[-1]['status'] == {'code': 2}
    assert spans[0]['traceId'] == json.loads(run(capsys, home, '--format', 'otlp-json', '--all-outcomes')[1])[
        'resourceSpans'][0]['scopeSpans'][0]['spans'][0]['traceId']  # deterministic
    assert 'sess-secret' not in out


def test_all_outcomes_and_time_filters(tmp_path, capsys):
    home = make_home(tmp_path)
    n = lambda *a: len(run(capsys, home, '--format', 'jsonl', *a)[1].splitlines())
    assert n() == 3 and n('--all-outcomes') == 4
    assert n('--days', '2') == 2 and n('--days', '2', '--all-outcomes') == 3
    since = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(NOW - 86400))
    assert n('--since', since) == 2
    assert n('--profile', 'coder') == 1
    assert run(capsys, home, '--format', 'csv', '--since', 'garbage')[0] == 2


def test_out_atomic_and_refuse_overwrite(tmp_path, capsys):
    home, target = make_home(tmp_path), tmp_path / 'o.csv'
    code, out, err = run(capsys, home, '--format', 'csv', '--out', str(target))
    assert code == 0 and out == '' and 'wrote 3 rows' in err
    first = target.read_text(encoding='utf-8')
    assert first.startswith('profile,event_id') and list(tmp_path.glob('*.tmp*')) == []
    code, _, err = run(capsys, home, '--format', 'jsonl', '--out', str(target))
    assert code == 2 and 'exists' in err and target.read_text(encoding='utf-8') == first
    assert run(capsys, home, '--format', 'jsonl', '--out', str(target), '--force')[0] == 0
    assert target.read_text(encoding='utf-8').startswith('{')
    assert run(capsys, home, '--format', 'csv', '--out', str(tmp_path / 'nodir' / 'x.csv'))[0] == 2


def test_missing_ledger_and_bad_format(tmp_path, capsys):
    code, out, _ = run(capsys, tmp_path / 'empty', '--format', 'csv')
    assert code == 0 and out.strip() == ','.join(export.COLUMNS)
    try:
        main(['export', '--format', 'xml'])
    except SystemExit as exc:
        assert exc.code == 2
