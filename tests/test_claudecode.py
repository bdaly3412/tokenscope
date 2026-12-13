import json
import sqlite3
import time

from tokenscope import attrib, claudecode, sdk
from tokenscope.cli import main

SECRET = 'SECRETMARKER-4711'
SID = '11111111-2222-3333-4444-555555555555'
T0 = time.time() - 3600


def iso(offset):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(T0 + offset))


def asst(i, mid, rid, content=(), usage=None, model='claude-sonnet-4-6', **kw):
    usage = {'input_tokens': 2, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 10,
             'output_tokens': 5} if usage is None else usage
    return {'type': 'assistant', 'sessionId': SID, 'timestamp': iso(i), 'requestId': rid,
            'message': {'id': mid, 'model': model, 'usage': usage, 'content': list(content)}, **kw}


def use(uid, name, **inp):
    return {'type': 'tool_use', 'id': uid, 'name': name, 'input': inp}


def result(i, uid, text, **kw):
    return {'type': 'user', 'sessionId': SID, 'timestamp': iso(i),
            'message': {'content': [{'type': 'tool_result', 'tool_use_id': uid, 'content': text}]}, **kw}


def write(tmp_path, lines, name=SID, sub=None):
    d = tmp_path / 'projects' / f'C--Users-{SECRET}-proj'
    d = d / name / 'subagents' if sub else d
    d.mkdir(parents=True, exist_ok=True)
    f = d / ((sub or name) + '.jsonl')
    f.write_text('\n'.join(l if isinstance(l, str) else json.dumps(l) for l in lines) + '\n', encoding='utf-8')
    return tmp_path / 'projects'


def ledger(home):
    with sqlite3.connect(sdk.ledger_path(home, 'claude-code')) as db:
        return db.execute('SELECT * FROM requests').fetchall()


def run(capsys, *args):
    code = main(['ingest', 'claude-code', *args])
    return code, capsys.readouterr().out


def test_dedupe_mapping_and_timestamp(tmp_path):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'input_tokens': 2, 'cache_read_input_tokens': 100,
                                                        'cache_creation_input_tokens': 10, 'output_tokens': 5}),
                            asst(1, 'm1', 'r1', usage={'input_tokens': 2, 'cache_read_input_tokens': 100,
                                                        'cache_creation_input_tokens': 10, 'output_tokens': 409}),
                            asst(2, 'm1', 'r1', usage={'input_tokens': 2, 'cache_read_input_tokens': 100,
                                                        'cache_creation_input_tokens': 10, 'output_tokens': 7}),
                            asst(3, 'm2', 'r2', model='<synthetic>')])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['files'], out['calls'], out['written'], out['duplicates']) == (1, 1, 1, 0)
    assert out['skipped'] == {'synthetic_model': 1} and out['merged_lines'] == 2
    (row,) = ledger(tmp_path / 'h')
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        db.row_factory = sqlite3.Row
        r = dict(db.execute('SELECT * FROM requests').fetchone())
    assert (r['input_tokens'], r['cached_input_tokens'], r['cache_write_tokens'], r['output_tokens']) == (112, 100, 10, 409)
    assert (r['provider'], r['model'], r['session_id'], r['outcome'], r['kind']) == (
        'anthropic', 'claude-sonnet-4-6', SID, 'success', 'main')
    assert r['ended_at'] is None and abs(r['started_at'] - T0) < 1 and row


def test_missing_usage_part_is_null_not_zero(tmp_path):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'input_tokens': 2, 'cache_read_input_tokens': 100,
                                                        'output_tokens': 5})])
    claudecode.ingest(proj, tmp_path / 'h')
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        assert db.execute('SELECT input_tokens, cached_input_tokens, cache_write_tokens, output_tokens '
                          'FROM requests').fetchone() == (None, 100, None, 5)


def test_reingest_is_idempotent_and_reports_duplicates(tmp_path, capsys):
    proj = write(tmp_path, [asst(0, 'm1', 'r1'), asst(1, 'm3', 'r3')])
    code, first = run(capsys, '--claude-dir', str(proj), '--home', str(tmp_path / 'h'), '--json')
    code2, second = run(capsys, '--claude-dir', str(proj), '--home', str(tmp_path / 'h'), '--json')
    assert code == code2 == 0
    assert (json.loads(first)['written'], json.loads(first)['duplicates']) == (2, 0)
    assert (json.loads(second)['written'], json.loads(second)['duplicates']) == (0, 2)
    assert len(ledger(tmp_path / 'h')) == 2


def test_dry_run_writes_nothing_and_since_filters(tmp_path, capsys):
    old = asst(0, 'm1', 'r1')
    old['timestamp'] = '2001-01-01T00:00:00Z'
    proj = write(tmp_path, [old, asst(1, 'm2', 'r2')])
    home = tmp_path / 'h'
    _, text = run(capsys, '--claude-dir', str(proj), '--home', str(home), '--dry-run', '--json', '--since', '2')
    out = json.loads(text)
    assert (out['calls'], out['skipped']) == (1, {'before_since': 1}) and out['dry_run']
    assert not home.exists()


def test_corrupt_line_skipped_and_counted(tmp_path):
    proj = write(tmp_path, ['{not json', '[1]', asst(0, 'm1', 'r1')])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert out['calls'] == 1 and out['skipped'] == {'corrupt_line': 2}


def test_privacy_no_secret_in_ledger_or_output(tmp_path, capsys):
    lines = [asst(0, 'm1', 'r1', [{'type': 'text', 'text': SECRET}, use('t1', 'Read', file_path=f'/x/{SECRET}.py')],
                  cwd=f'/home/{SECRET}'),
             result(1, 't1', f'{SECRET} body')]
    proj = write(tmp_path, lines)
    home = tmp_path / 'h'
    _, text = run(capsys, '--claude-dir', str(proj), '--home', str(home), '--json')
    assert SECRET not in text
    assert all(SECRET.encode() not in p.read_bytes() for p in home.rglob('*') if p.is_file())
    assert claudecode.load_tool_results(proj)[0]['path'].endswith(f'{SECRET}.py')  # in memory only


def test_tool_results_shape_family_and_mcp(tmp_path):
    proj = write(tmp_path, [
        asst(0, 'm1', 'r1', [use('a', 'Bash', command='git status'), use('b', 'mcp__srv__lookup', q=1),
                             use('c', 'Read', file_path='C:\\w\\f.py')]),
        {**result(1, 'a', 'x' * 40), 'x': 1},
        result(1, 'b', [{'type': 'text', 'text': 'y' * 80}, {'type': 'image', 'source': {}}]),
        result(1, 'c', 'z'),
        asst(2, 'm2', 'r2'), asst(2, 'm2', 'r2'), asst(3, 'm3', 'r3')])
    stats = {}
    from collections import Counter
    stats = Counter()
    res = claudecode.load_tool_results(proj, stats=stats)
    by = {r['tool']: r for r in res}
    assert by['Bash']['family'] == 'git' and by['Bash']['chars'] == 40 and by['Bash']['later_calls'] == 2
    assert by['mcp__srv__lookup']['chars'] == 80 and stats['images'] == 1
    assert by['Read']['path'] == 'C:/w/f.py' and not by['Read']['bounded']
    rep = attrib.tools_report(res)
    assert 'mcp:srv' in [t['tool'] for t in rep['tools']]
    assert rep['terminal_families'][0]['family'] == 'git'


def test_compaction_boundary_bounds_later_calls(tmp_path):
    proj = write(tmp_path, [
        asst(0, 'm1', 'r1', [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 40),
        asst(2, 'm2', 'r2'),
        {'type': 'system', 'subtype': 'compact_boundary', 'sessionId': SID},
        asst(3, 'm3', 'r3'), asst(4, 'm4', 'r4')])
    (r,) = claudecode.load_tool_results(proj)
    assert (r['later_calls'], r['bounded']) == (1, True)


def test_subagent_is_its_own_context(tmp_path):
    write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Bash', command='ls')]), result(1, 'a', 'x'), asst(2, 'm2', 'r2')])
    proj = write(tmp_path, [asst(3, 's1', 'sr1', [use('b', 'Bash', command='ls')], isSidechain=True),
                            result(4, 'b', 'x'), asst(5, 's2', 'sr2'), asst(6, 's3', 'sr3')],
                 sub='agent-abc')
    res = sorted(claudecode.load_tool_results(proj), key=lambda r: r['ts'])
    assert [r['later_calls'] for r in res] == [1, 2] and res[1]['session'] == f'{SID}:agent-abc'
    assert claudecode.ingest(proj, tmp_path / 'h')['calls'] == 5  # subagent calls are usage too


def test_unreferenced_big_result(tmp_path):
    body = ' '.join(f'file_{i}_abcdef.py' for i in range(5))
    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Grep'), use('b', 'Grep')]),
                            result(1, 'a', body), result(1, 'b', body + ' tail_3_zzzzzz.py'),
                            asst(2, 'm2', 'r2', [{'type': 'text', 'text': 'see file_1_abcdef.py'}])])
    res = claudecode.load_tool_results(proj, big_tokens=1)
    assert [r['unreferenced'] for r in res] == [False, False]
    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Grep')]), result(1, 'a', body),
                            asst(2, 'm2', 'r2', [{'type': 'text', 'text': 'nothing'}])])
    assert claudecode.load_tool_results(proj, big_tokens=1)[0]['unreferenced'] is True


def test_waste_sees_repeated_read_and_old_code_would_not(tmp_path, monkeypatch):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Read', file_path='/w/a.py'), use('b', 'Read', file_path='/w/a.py')]),
                            result(1, 'a', 'x' * 400), result(2, 'b', 'x' * 400)])
    res = claudecode.load_tool_results(proj)
    kinds = [f['kind'] for f in attrib.waste_report([], res)['findings']]
    assert kinds == ['repeated_file_reads']
    monkeypatch.setattr(attrib, 'READ_TOOLS', frozenset({'read_file'}))  # the pre-change behaviour
    assert attrib.waste_report([], res)['findings'] == []


def test_cli_tools_and_waste_source(tmp_path, capsys):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Read', file_path='/w/a.py'), use('b', 'Read', file_path='/w/a.py')]),
                            result(1, 'a', 'x' * 400), result(2, 'b', 'x' * 400)])
    args = ['--source', 'claude-code', '--claude-dir', str(proj), '--home', str(tmp_path / 'h'), '--json']
    assert main(['waste', *args]) == 0
    assert json.loads(capsys.readouterr().out)['findings'][0]['kind'] == 'repeated_file_reads'
    assert main(['tools', *args]) == 0
    assert json.loads(capsys.readouterr().out)['tools'][0]['tool'] == 'Read'
