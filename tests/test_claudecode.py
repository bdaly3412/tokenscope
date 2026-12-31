import itertools
import json
import os
import sqlite3
import time
from collections import Counter

import pytest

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


def write(tmp_path, lines, name=SID, sub=None, fresh=False):
    d = tmp_path / 'projects' / f'C--Users-{SECRET}-proj'
    d = d / name / 'subagents' if sub else d
    d.mkdir(parents=True, exist_ok=True)
    f = d / ((sub or name) + '.jsonl')
    f.write_text('\n'.join(l if isinstance(l, str) else json.dumps(l) for l in lines) + '\n', encoding='utf-8')
    if not fresh:
        os.utime(f, (T0, T0))  # old enough that nothing counts as still streaming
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
    assert len(ledger(tmp_path / 'h')) == 1
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        db.row_factory = sqlite3.Row
        r = dict(db.execute('SELECT * FROM requests').fetchone())
    assert (r['input_tokens'], r['cached_input_tokens'], r['cache_write_tokens'], r['output_tokens']) == (112, 100, 10, 409)
    assert (r['provider'], r['model'], r['session_id'], r['outcome'], r['kind']) == (
        'anthropic', 'claude-sonnet-4-6', SID, 'success', 'main')
    assert r['ended_at'] is None and abs(r['started_at'] - T0) < 1


def test_a_response_put_off_for_one_file_is_not_forgotten_in_its_branch(tmp_path):
    """The parent was just written to, so its newest response is left for later. The branch that also holds it is old. When the
    parent is then deleted, the branch is the only file that still has the response."""
    fork = {'sessionId': 'branch', 'forkedFrom': {'sessionId': SID, 'messageUuid': 'u'}}
    write(tmp_path, [asst(0, 'm1', 'r1')], fresh=True)
    proj = write(tmp_path, [asst(0, 'm1', 'r1', **fork), asst(1, 'm2', 'r2', sessionId='branch')], name='branch')
    home, now = tmp_path / 'h', time.time()
    assert claudecode.ingest(proj, home, now=now, changed=True)['skipped'] == {'in_progress': 1}
    next(proj.glob(f'*/{SID}.jsonl')).unlink()
    claudecode.ingest(proj, home, now=now + 600, changed=True)
    assert len(ledger(home)) == 2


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
    # kind stays 'main': usage.v1 allows only main|auxiliary (item 8, see docs/claude-code.md)
    assert {r[2] for r in ledger(tmp_path / 'h')} == {'main'}
    with pytest.raises(ValueError):
        sdk.validate({'agent': 'claude-code', 'event_id': 'x', 'outcome': 'success', 'started_at': 1, 'kind': 'subagent'})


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
    (tmp_path / 'h').mkdir()
    args = ['--source', 'claude-code', '--claude-dir', str(proj), '--home', str(tmp_path / 'h'), '--json']
    assert main(['waste', *args]) == 0
    assert json.loads(capsys.readouterr().out)['findings'][0]['kind'] == 'repeated_file_reads'
    assert main(['tools', *args]) == 0
    assert json.loads(capsys.readouterr().out)['tools'][0]['tool'] == 'Read'


# --- review hardening ---------------------------------------------------------------------------------------

def can_link(tmp_path, target, name='probe'):
    try:
        os.symlink(target, tmp_path / name)
    except (OSError, NotImplementedError):
        return False
    return True


def test_symlinks_are_not_followed(tmp_path):  # review 1
    proj = write(tmp_path, [asst(0, 'm1', 'r1')])
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'x.jsonl').write_text(json.dumps(asst(1, 'm9', 'r9')) + '\n', encoding='utf-8')
    if not can_link(tmp_path, outside / 'x.jsonl'):
        pytest.skip('symlinks unavailable')
    os.symlink(outside / 'x.jsonl', proj / 'link.jsonl')
    os.symlink(outside, proj / 'linkdir', target_is_directory=True)
    skipped = Counter()
    assert len(claudecode.transcripts(proj, skipped)) == 1 and skipped['link'] == 2
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['files'], out['calls'], out['skipped']['link']) == (1, 1, 2)


@pytest.mark.skipif(os.name != 'nt', reason='Windows junctions')
def test_junction_dir_is_not_followed(tmp_path, monkeypatch):  # review re-check: junctions need no privilege, so this always runs
    import _winapi

    proj = write(tmp_path, [asst(0, 'm1', 'r1')])
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'x.jsonl').write_text(json.dumps(asst(1, 'm9', 'r9')) + '\n', encoding='utf-8')
    _winapi.CreateJunction(str(outside), str(proj / 'junc'))
    skipped = Counter()
    assert len(claudecode.transcripts(proj, skipped)) == 1 and skipped['link'] == 1
    monkeypatch.setattr(claudecode, '_isjunction', lambda p: False)  # Python < 3.12: resolve() must still prune it
    skipped = Counter()
    assert len(claudecode.transcripts(proj, skipped)) == 1 and skipped['link'] == 1


def test_oversize_line_skipped_and_drained(tmp_path, monkeypatch):  # review 2
    monkeypatch.setattr(claudecode, 'MAX_LINE', 1000)
    proj = write(tmp_path, [asst(0, 'm1', 'r1'), json.dumps({'pad': 'x' * 5000}), asst(1, 'm2', 'r2')])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert out['calls'] == 2 and out['skipped'] == {'oversize_line': 1}


def test_type_confused_lines_never_raise(tmp_path):  # review 3
    junk = [[1], {'a': 1}, True, 5, None]
    lines = ['[' * 100000, '{"a":' * 100000]
    for v in junk:
        lines += [asst(0, v, v, v if isinstance(v, list) else [], sessionId=v, model=v),
                  asst(1, 'm1', 'r1', [{'type': 'tool_use', 'id': v, 'name': v, 'input': v},
                                       {'type': 'text', 'text': v}]),
                  {**asst(2, 'm2', 'r2'), 'message': {'id': 'm2', 'usage': {'output_tokens': v}, 'content': v}},
                  {'type': 'user', 'sessionId': v, 'message': {'content': [{'type': 'tool_result', 'tool_use_id': v,
                                                                           'content': v}]}}]
    proj = write(tmp_path, lines)
    out = claudecode.ingest(proj, tmp_path / 'h', dry_run=True)
    assert out['files'] == 1 and out['skipped']['corrupt_line'] >= 2
    stats = Counter()
    res = claudecode.load_tool_results(proj, stats=stats)
    attrib.tools_report(res)
    attrib.waste_report([], res)
    assert stats['corrupt_line'] >= 2


def test_streaming_capture_is_completed_by_reingest(tmp_path):  # review 4
    part = {'input_tokens': 2, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 10, 'output_tokens': 5}
    proj = write(tmp_path, [asst(0, 'm0', 'r0'), asst(1, 'm1', 'r1', usage=part)], fresh=True)
    first = claudecode.ingest(proj, tmp_path / 'h')
    assert (first['calls'], first['written'], first['skipped']) == (1, 1, {'in_progress': 1})
    proj = write(tmp_path, [asst(0, 'm0', 'r0'), asst(1, 'm1', 'r1', usage=part),
                            asst(2, 'm1', 'r1', usage={**part, 'output_tokens': 409})])  # finished, aged
    second = claudecode.ingest(proj, tmp_path / 'h')
    assert (second['calls'], second['written'], second['duplicates']) == (2, 1, 1)
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        assert db.execute('SELECT output_tokens FROM requests ORDER BY output_tokens').fetchall() == [(5,), (409,)]


def test_partially_stored_response_is_upgraded_by_a_later_run(tmp_path):
    """A response stored mid-stream (one content block > IN_PROGRESS s) used to keep its partial output_tokens forever
    (docs/claude-code.md limit). A later run raises it, fills unknown input parts, never lowers anything, and adds
    no second row."""
    part = {'input_tokens': 2, 'output_tokens': 5}
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage=part)])  # aged file: stored at once, with 5
    assert claudecode.ingest(proj, tmp_path / 'h')['written'] == 1
    done = {'input_tokens': 2, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 10, 'output_tokens': 409}
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage=part), asst(1, 'm1', 'r1', usage=done)])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['calls'], out['written'], out['duplicates'], out['upgraded']) == (1, 0, 1, 1)
    db_path = sdk.ledger_path(tmp_path / 'h', 'claude-code')
    q = 'SELECT input_tokens, output_tokens, cached_input_tokens, cache_write_tokens FROM requests'
    with sqlite3.connect(db_path) as db:
        assert db.execute(q).fetchall() == [(112, 409, 100, 10)]
    again = claudecode.ingest(proj, tmp_path / 'h')  # idempotent
    assert (again['written'], again['upgraded']) == (0, 0)
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'input_tokens': 1, 'output_tokens': 3})])  # an older copy
    assert claudecode.ingest(proj, tmp_path / 'h')['upgraded'] == 0
    with sqlite3.connect(db_path) as db:
        assert db.execute(q).fetchall() == [(112, 409, 100, 10)]


def test_upgrade_is_skipped_on_dry_run_and_for_events_this_run_wrote(tmp_path):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'output_tokens': 5})])
    assert claudecode.ingest(proj, tmp_path / 'h', dry_run=True)['upgraded'] == 0
    assert claudecode.ingest(proj, tmp_path / 'h')['upgraded'] == 0
    # mixed batch: one stored-and-partial, one new -> one written, one upgraded
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'output_tokens': 50}), asst(1, 'm2', 'r2', usage={'output_tokens': 7})])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['written'], out['duplicates'], out['upgraded']) == (1, 1, 1)


def test_upgrade_never_writes_an_event_validation_rejects(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    good = {'agent': 'claude-code', 'event_id': 'cc-x', 'kind': 'main', 'outcome': 'success', 'started_at': 1000.0, 'output_tokens': 5}
    assert sdk.record_many([good], home) == (1, [])
    bad = dict(good, output_tokens='999')  # wrong type: validate() rejects it
    assert sdk.record_many([bad], home)[1]
    assert claudecode._upgrade([bad], home) == 0
    with sqlite3.connect(sdk.ledger_path(home, 'claude-code')) as db:
        assert db.execute('SELECT output_tokens FROM requests').fetchall() == [(5,)]


def test_upgrade_fills_input_parts_only_as_a_consistent_group(tmp_path):
    """A stored input total with unknown parts is not given parts that do not add up to it."""
    home = tmp_path / 'h'
    assert sdk.record_many([{'agent': 'claude-code', 'event_id': 'cc-y', 'kind': 'main', 'outcome': 'success', 'started_at': 1000.0,
                             'input_tokens': 10, 'output_tokens': 1}], home) == (1, [])
    later = {'agent': 'claude-code', 'event_id': 'cc-y', 'kind': 'main', 'outcome': 'success', 'started_at': 1000.0, 'input_tokens': 500,
             'cached_input_tokens': 400, 'cache_write_tokens': 50, 'output_tokens': 2}
    assert claudecode._upgrade([later], home) == 1
    with sqlite3.connect(sdk.ledger_path(home, 'claude-code')) as db:
        assert db.execute('SELECT input_tokens, cached_input_tokens, cache_write_tokens, output_tokens FROM requests').fetchone() == (10, None, None, 2)


def test_upgrade_does_what_its_comment_says_for_every_small_row_and_event():
    """Every stored row and event with counts from {unknown, 0, 1}, then every row that produces, against the rule in
    plain Python: larger output; input group only as a whole; a split only if it adds up to the write total."""
    cols = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', *sdk.SPLIT_COLUMNS)
    known = (None, 0, 1)
    events = sorted({(None if None in (new, read, wrote) else new + read + wrote, out, read, wrote, *split)
                     for new in known for read in known for wrote in known for out in known
                     for split in [(None, None), *((five, wrote - five) for five in range((-1 if wrote is None else wrote) + 1))]}, key=repr)

    def expected(row, event):
        group = event if row[0] is None and event[0] is not None else row
        outs = [r[1] for r in (row, event) if r[1] is not None]
        split = next((r[4:] for r in (row, event) if None not in (group[3], *r[4:]) and sum(r[4:]) == group[3]), (None, None))
        return (group[0], max(outs, default=None), *group[2:4], *split)

    seen, todo = set(events), events
    while todo:
        pairs = [(row, event) for row in todo for event in events]
        with sqlite3.connect(':memory:') as db:
            db.execute(f"CREATE TABLE requests (event_id INTEGER PRIMARY KEY, {', '.join(f'{c} INTEGER' for c in cols)})")
            db.executemany('INSERT INTO requests VALUES (?,?,?,?,?,?,?)', [(i, *row) for i, (row, _) in enumerate(pairs)])
            db.executemany(claudecode._UPGRADE, [{'id': i, **dict(zip(('inp', 'out', 'cached', 'write', 'w5', 'w1'), event))}
                                                 for i, (_, event) in enumerate(pairs)])
            after = db.execute(f"SELECT {', '.join(cols)} FROM requests ORDER BY event_id").fetchall()
        wrong = [(row, event, got) for (row, event), got in zip(pairs, after) if got != expected(row, event)]
        assert not wrong, f'{len(wrong)} of {len(pairs)}; first (stored, event, result): {wrong[0]}'
        todo = sorted(set(after) - seen, key=repr)
        seen |= set(after)


def test_upgrade_keeps_the_cache_write_split_consistent_with_its_total(tmp_path):
    """A stored split used to survive a changed write total, and an event without input counts erased stored ones."""
    part = {'cache_read_input_tokens': 50, 'cache_creation_input_tokens': 100, 'output_tokens': 1,
            'cache_creation': {'ephemeral_5m_input_tokens': 60, 'ephemeral_1h_input_tokens': 40}}  # input_tokens missing
    full = {'input_tokens': 5, 'cache_read_input_tokens': 50, 'cache_creation_input_tokens': 1000, 'output_tokens': 10}
    q = ('SELECT input_tokens, output_tokens, cached_input_tokens, cache_write_tokens, cache_write_5m_tokens, '
         'cache_write_1h_tokens FROM requests')
    for home, later, row in (('a', {'output_tokens': 10}, (None, 10, 50, 100, 60, 40)), ('b', full, (1055, 10, 50, 1000, None, None))):
        claudecode.ingest(write(tmp_path, [asst(0, 'm1', 'r1', usage=part)]), tmp_path / home)
        assert claudecode.ingest(write(tmp_path, [asst(0, 'm1', 'r1', usage=later)]), tmp_path / home)['upgraded'] == 1
        with sqlite3.connect(sdk.ledger_path(tmp_path / home, 'claude-code')) as db:
            assert db.execute(q).fetchall() == [row]


@pytest.mark.parametrize('out, split, after', [(11, (None, None), (11, None, None)), (11, (700, 300), (11, 700, 300)),
                                               (10, (700, 300), (10, 60, 40))])
def test_upgrade_corrects_an_earlier_bad_split_only_when_the_output_grows(tmp_path, out, split, after):
    event = {'agent': 'claude-code', 'event_id': 'cc-z', 'kind': 'main', 'outcome': 'success', 'started_at': 1000.0, 'input_tokens': 1055,
             'cached_input_tokens': 50, 'cache_write_tokens': 1000, 'output_tokens': 10}
    assert sdk.record_many([event], tmp_path) == (1, [])
    with sqlite3.connect(sdk.ledger_path(tmp_path, 'claude-code')) as db:
        db.execute('UPDATE requests SET cache_write_5m_tokens = 60, cache_write_1h_tokens = 40')  # what earlier releases could leave
    claudecode._upgrade([{**event, 'output_tokens': out, **dict(zip(sdk.SPLIT_COLUMNS, split))}], tmp_path)
    with sqlite3.connect(sdk.ledger_path(tmp_path, 'claude-code')) as db:
        assert db.execute('SELECT output_tokens, cache_write_5m_tokens, cache_write_1h_tokens FROM requests').fetchone() == after


def test_upgrade_failure_does_not_fail_an_ingest_that_committed(tmp_path, monkeypatch):
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'output_tokens': 5})])
    claudecode.ingest(proj, tmp_path / 'h')
    proj = write(tmp_path, [asst(0, 'm1', 'r1', usage={'output_tokens': 9}), asst(1, 'm2', 'r2', usage={'output_tokens': 7})])

    def locked(*a, **k):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(claudecode.core, 'connect_writer', locked)
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert out['written'] == 1 and out['upgraded'] is None and out['issues'] == ['upgrade skipped: OperationalError']


def test_merge_across_files_uses_max_and_fills_parts(tmp_path):  # review 4, 7
    full = {'input_tokens': 2, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 10, 'output_tokens': 50}
    write(tmp_path, [asst(0, 'm1', 'r1', usage={'input_tokens': 2, 'output_tokens': 5})], name='a')
    proj = write(tmp_path, [asst(1, 'm1', 'r1', usage=full)], name='b')
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['calls'], out['written']) == (1, 1)
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        assert db.execute('SELECT input_tokens, output_tokens, started_at FROM requests').fetchone()[:2] == (112, 50)


def counts(new, read, wrote, out=None, split=None):
    """A usage object holding only the counts that are known."""
    usage = {'input_tokens': new, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': wrote, 'output_tokens': out}
    if split:
        usage['cache_creation'] = dict(zip(claudecode.SPLIT, split))
    return {k: v for k, v in usage.items() if v is not None}


@pytest.mark.parametrize('copies, row', [
    ([counts(None, 2, 3), counts(1, 0, 4, 0)], (5, 0, 0, 4, None, None)),  # was total 6, read 2, write 3, output unknown
    ([counts(1, 0, 4, 0), counts(None, 2, 3)], (5, 0, 0, 4, None, None)),
    ([counts(1, 2, 3, 5), counts(1, 0, 4, 9)], (6, 9, 2, 3, None, None)),  # both complete: the first one's
    ([counts(None, 2, 3, 5), counts(None, 0, 4)], (None, 5, 2, 3, None, None)),  # neither complete: the first one's
    ([counts(None, 2, 100, 1, (60, 40)), counts(5, 2, 200, 9)], (207, 9, 2, 200, None, None)),  # a split stays with its total
    ([counts(None, 2, 100, 1, (70, 30)), counts(5, 0, 100, 9, (60, 40))], (105, 9, 0, 100, 60, 40)),
    ([counts(5, 2, 100, 1, (60, 60)), counts(5, 2, 100, 1, (60, 40))], (107, 1, 2, 100, 60, 40)),  # the split that adds up
    ([counts(5, 2, 100, 1, (60, None)), counts(5, None, 100, 1, (None, 40))], (107, 1, 2, 100, 60, 40)),  # copies that agree
    ([counts(5, 2, None, 1, (60, 40)), counts(5, 2, None, 1, (70, 30)), counts(5, 2, 100, 1)], (107, 1, 2, 100, 60, 40)),  # first split
])
def test_copies_that_disagree_are_never_mixed(tmp_path, copies, row):
    for n, usage in enumerate(copies):
        proj = write(tmp_path, [asst(n, 'm1', 'r1', usage=usage)], name=f'copy{n}')
    assert claudecode.ingest(proj, tmp_path / 'h')['written'] == 1
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'claude-code')) as db:
        assert db.execute('SELECT input_tokens, output_tokens, cached_input_tokens, cache_write_tokens, cache_write_5m_tokens, '
                          'cache_write_1h_tokens FROM requests').fetchall() == [row]


def test_merging_any_two_small_copies_keeps_one_or_fills_gaps():
    """Every pair of copies with input counts and output from {unknown, 0, 1}: copies that agree complete each other,
    copies that do not are stored as one of them, a complete one if there is one."""
    small = list(itertools.product((None, 0, 1), repeat=3))
    outs = (None, 0, 1)
    event = lambda parts, out: {'started_at': 1.0, 'model': None, 'session_id': None, 'output_tokens': out, '_p': list(parts), '_w': [None, None]}
    for a, b, x, y in itertools.product(small, small, outs, outs):
        merged = event(a, x)
        claudecode._merge(merged, event(b, y))
        if all(None in pair or pair[0] == pair[1] for pair in zip(a, b)):
            want = [q if p is None else p for p, q in zip(a, b)]
        else:
            want = list(b if None in a and None not in b else a)
        assert merged['_p'] == want, (a, b)
        assert merged['output_tokens'] == max((o for o in (x, y) if o is not None), default=None), (x, y)


def test_duplicates_exclude_rejected(tmp_path, monkeypatch):  # review 5
    proj = write(tmp_path, [asst(0, 'm1', 'r1'), asst(1, 'm2', 'r2')])
    monkeypatch.setattr(sdk, 'record_files', lambda *a, **kw: dict(written=1, rejected=[(0, 'bad')], unstored=0, full_from=None))
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert (out['calls'], out['written'], out['duplicates'], out['skipped']) == (2, 1, 0, {'rejected_invalid': 1})


def test_since_judged_on_first_line_of_response(tmp_path):  # review 6
    lines = [asst(0, 'm1', 'r1', usage={'input_tokens': 2, 'cache_read_input_tokens': 1, 'cache_creation_input_tokens': 1,
                                        'output_tokens': 5}),
             asst(7200 - 3600 + 3000, 'm1', 'r1')]  # second line is recent, first is >1 h old
    proj = write(tmp_path, lines)
    out = claudecode.ingest(proj, tmp_path / 'h', since_days=1 / 24 / 2, dry_run=True)  # 30 min window
    assert out['calls'] == 0 and out['skipped'] == {'before_since': 1}


def test_command_family_never_carries_paths(tmp_path):  # could-not-verify: command_family
    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Bash', command=f'cd /home/{SECRET} && /abs/{SECRET}/bin/git x'),
                                                use('b', 'Bash', command=f'/abs/{SECRET}/bin/tool')]),
                            result(1, 'a', 'x'), result(1, 'b', 'x')])
    assert [r['family'] for r in claudecode.load_tool_results(proj)] == ['git', 'other']


def test_report_privacy_readonly_and_exit_codes(tmp_path, capsys, monkeypatch):  # review 11
    cmd = f'echo {SECRET}-cmd'
    lines = [asst(0, 'm1', 'r1', [use('a', 'Read', file_path=f'/x/{SECRET}/a.py'), use('b', 'Read', file_path=f'/x/{SECRET}/a.py'),
                                  use('c', 'Bash', command=cmd)]),
             result(1, 'a', 'x' * 400), result(2, 'b', 'x' * 400), result(3, 'c', 'y')]
    proj = write(tmp_path, lines)
    f = next(proj.rglob('*.jsonl'))
    before = (f.read_bytes(), f.stat().st_mtime_ns)
    home = tmp_path / 'h'
    base = ['--claude-dir', str(proj), '--home', str(home)]
    code, text = run(capsys, *base)  # non-JSON ingest output
    assert code == 0 and text.startswith('files 1, calls 1, written 1, duplicates 0, skipped: none')
    outs = [text]
    for cmdline in (['waste', '--source', 'claude-code', *base], ['waste', '--source', 'claude-code', *base, '--json'],
                    ['tools', '--source', 'claude-code', '--terminal', *base],
                    ['tools', '--source', 'claude-code', '--terminal', *base, '--json']):
        assert main(cmdline) == 0
        outs.append(capsys.readouterr().out)
    for o in outs:
        assert SECRET not in o and 'projects' not in o and 'C--Users' not in o and cmd not in o
    assert (f.read_bytes(), f.stat().st_mtime_ns) == before
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', 'bogus')  # exit 3, fixed text
    assert main(['ingest', 'claude-code', *base[:2], '--home', str(tmp_path / 'h3')]) == 3
    assert 'bogus' not in capsys.readouterr().err
    monkeypatch.delenv('TOKENSCOPE_MAX_BYTES')
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    assert main(['ingest', 'claude-code', '--claude-dir', str(proj), '--home', str(blocker)]) == 2


def test_waste_source_claude_code_ignores_hermes_rows(tmp_path, monkeypatch):  # review 9
    proj = write(tmp_path, [asst(0, 'm1', 'r1')])
    home = tmp_path / 'h'
    claudecode.ingest(proj, home)
    sdk.record({'agent': 'other-agent', 'event_id': 'o1', 'outcome': 'success', 'started_at': time.time(),
                'input_tokens': 9, 'output_tokens': 9}, home)
    seen, real = [], attrib.waste_report
    monkeypatch.setattr(attrib, 'waste_report', lambda rows, res, *a, **k: seen.append([r['profile'] for r in rows]) or real(rows, res, *a, **k))
    assert main(['waste', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(home), '--json']) == 0
    assert seen == [['agent:claude-code']]

# --- profile --source ----------------------------------------------------------------------------------------

def test_profile_source_claude_code(tmp_path, capsys):
    reads = [use('a', 'Read', file_path=f'/{SECRET}/a.py'), use('b', 'Read', file_path=f'/{SECRET}/a.py')]
    proj = write(tmp_path, [asst(0, 'm1', 'r1', reads), result(1, 'a', 'x' * 400), result(2, 'b', 'x' * 400),
                            asst(3, 'm2', 'r2')])
    home = tmp_path / 'h'
    claudecode.ingest(proj, home)
    sdk.record({'agent': 'other-agent', 'event_id': 'o1', 'outcome': 'success', 'started_at': time.time(),
                'input_tokens': 9, 'output_tokens': 9}, home)
    args = ['profile', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(home), '--days', '30']
    assert main([*args, '--json']) == 0
    text = capsys.readouterr().out
    d = json.loads(text)
    assert (d['calls'], d['profiles']) == (2, ['agent:claude-code'])  # usage limited to the same agent
    assert d['consumers']['tools'][0]['tool'] == 'Read'
    assert [f['kind'] for f in d['waste']['findings']] == ['repeated_file_reads']
    assert main(args) == 0
    text += capsys.readouterr().out
    assert SECRET not in text and 'a.py' in text  # basenames only, never directories or the project slug


def test_profile_source_claude_code_without_ledger(tmp_path, capsys):
    proj = write(tmp_path, [asst(0, 'm1', 'r1')])
    sdk.record({'agent': 'other-agent', 'event_id': 'o1', 'outcome': 'success', 'started_at': time.time(),
                'input_tokens': 9, 'output_tokens': 9}, tmp_path / 'h')
    assert main(['profile', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(tmp_path / 'h')]) == 3
    assert 'tokenscope ingest claude-code' in capsys.readouterr().err


def test_profile_collect_results_sources(tmp_path):
    from tokenscope import profile

    proj = write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'Bash', command='ls')]), result(1, 'a', 'x')])
    home = tmp_path / 'h'
    home.mkdir()
    assert profile.collect_results(home, None, None) == []  # default hermes: transcripts untouched
    assert len(profile.collect_results(home, None, None, 'claude-code', proj)) == 1
    assert len(profile.collect_results(home, None, None, 'all', proj)) == 1
    assert profile.collect_results(home, ['coder'], None, 'all', proj) == []  # --profile leaves agent:claude-code out


def _hermes_home(home):
    """A Hermes default-profile ledger row plus a state.db with a tool result, beside any Claude ledger."""
    from tokenscope.core import record

    record(home / 'tokenscope' / 'ledger.sqlite3', 'post_api_request',
           {'api_request_id': 'h1', 'session_id': 'hermes-sess', 'started_at': time.time() - 60, 'ended_at': time.time() - 59,
            'usage': {'input_tokens': 50, 'output_tokens': 5, 'prompt_tokens': 50}, 'provider': 'p'})
    rd = json.dumps([{'id': 'h1', 'function': {'name': 'hermes_only_tool', 'arguments': '{}'}}])
    with sqlite3.connect(home / 'state.db') as c:
        c.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        c.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,'
                  ' active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)')
        c.executemany('INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp)'
                      ' VALUES (?,?,?,?,?,?,?)', [('hermes-sess', 'assistant', '', None, rd, None, time.time() - 60),
                                                  ('hermes-sess', 'tool', 'z' * 4000, 'h1', None, 'hermes_only_tool', time.time() - 59)])


def _cc_home(tmp_path, bash=False):
    calls = [use('a', 'Read', file_path=f'/{SECRET}/a.py'), use('b', 'Read', file_path=f'/{SECRET}/a.py')]
    if bash:
        calls.append(use('c', 'Bash', command=f'cat /{SECRET}/x'))
    lines = [asst(0, 'm1', 'r1', calls), result(1, 'a', 'x' * 400), result(2, 'b', 'x' * 400)]
    if bash:
        lines.append(result(2, 'c', 'out'))
    proj = write(tmp_path, [*lines, asst(3, 'm2', 'r2')])
    home = tmp_path / 'h'
    claudecode.ingest(proj, home)
    return proj, home


def test_profile_source_claude_code_excludes_hermes_rows_and_results(tmp_path, capsys):  # review 1
    from tokenscope import profile

    proj, home = _cc_home(tmp_path)
    _hermes_home(home)
    assert main(['profile', '--source', 'hermes', '--home', str(home), '--json']) == 0
    seen = json.loads(capsys.readouterr().out)
    assert 'hermes_only_tool' in json.dumps(seen['consumers']) and seen['calls'] >= 1  # the fixture is visible
    assert main(['profile', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(home), '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['profiles'] == ['agent:claude-code'] and d['calls'] == 2
    assert 'hermes_only_tool' not in json.dumps(d['consumers'])
    res = profile.collect_results(home, ['agent:claude-code'], None, 'all', proj)
    assert res and {r['tool'] for r in res} == {'Read'}


def test_profile_source_claude_code_rejects_conflicting_profile(tmp_path, capsys):  # review 2
    proj, home = _cc_home(tmp_path)
    base = ['profile', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(home)]
    assert main([*base, '--profile', 'coder']) == 2
    assert 'agent:claude-code only' in capsys.readouterr().err
    assert main([*base, '--profile', 'agent:claude-code']) == 0  # naming the agent is fine


def test_profile_claude_code_commands_never_print_paths_or_commands(tmp_path, capsys):  # review 3 + 4
    proj, home = _cc_home(tmp_path, bash=True)
    base = ['profile', '--source', 'claude-code', '--claude-dir', str(proj), '--home', str(home)]
    outs = []
    for extra in ([], ['--json']):
        assert main([*base, *extra]) == 0
        outs.append(capsys.readouterr().out)
    sid8 = sources_sid8(SID)
    assert main([*base, '--session', sid8]) == 0
    timeline = capsys.readouterr().out
    assert main([*base, '--session', sid8, '--json']) == 0
    sj = capsys.readouterr().out
    outs += [timeline, sj]
    for o in outs:
        assert SECRET not in o
    tools = {t['tool'] for c in json.loads(sj)['timeline'] for t in c['tools']}
    assert {'Read', 'Bash'} <= tools  # tool results land between the calls: the transcript session id matches the ledger's


def test_profile_source_all_without_claude_dir(tmp_path, capsys):  # review 5
    home = tmp_path / 'h'
    _hermes_home(home)
    cmd = ['profile', '--home', str(home), '--json']
    assert main(cmd) == 0
    plain = json.loads(capsys.readouterr().out)
    assert main([*cmd, '--source', 'all', '--claude-dir', str(tmp_path / 'nope')]) == 0
    assert json.loads(capsys.readouterr().out)['consumers'] == plain['consumers']


def sources_sid8(sid):
    from tokenscope import sources

    return sources.sid8(sid)


def test_optimise_reads_transcripts_only_for_a_home_that_recorded_claude_code(tmp_path, capsys, monkeypatch):
    """`--home` does not move Claude Code's transcripts. A demo, or any home that never recorded Claude Code, must not
    report the tool results of the person running it."""
    write(tmp_path, [asst(0, 'm1', 'r1', [use('a', 'mcp__private__lookup')]), result(1, 'a', 'x' * 200_000),
                     asst(2, 'm2', 'r2')])
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))
    home = tmp_path / 'demo'
    assert main(['demo', '--out', str(home)]) == 0

    def results_read(*extra):
        capsys.readouterr()
        assert main(['optimise', '--home', str(home), '--json', *extra]) == 0
        return json.loads(capsys.readouterr().out)['coverage']['tool_results']

    demo_only = results_read('--source', 'hermes')
    assert results_read() == demo_only
    assert results_read('--source', 'all') == demo_only
    assert results_read('--claude-dir', str(tmp_path / 'projects')) == demo_only + 1  # a folder named is a folder read
    assert run(capsys, '--home', str(home))[0] == 0
    assert results_read() == demo_only + 1  # this home now records Claude Code


def test_a_file_time_ahead_of_the_clock_does_not_hold_the_last_response_back(tmp_path):
    proj, now = write(tmp_path, [asst(0, 'm1', 'r1'), asst(1, 'm2', 'r2')]), time.time()
    (path,) = proj.rglob('*.jsonl')
    os.utime(path, (now + 5, now + 5))  # a file server whose clock is a little ahead: it may still be written
    assert claudecode.ingest(proj, tmp_path / 'h', now=now)['skipped'] == {'in_progress': 1}
    os.utime(path, (now + 40 * 86400, now + 40 * 86400))  # copied from a machine with a wrong clock, or this clock was set back
    out = claudecode.ingest(proj, tmp_path / 'h', now=now, changed=True)
    assert out['skipped'] == {} and len(ledger(tmp_path / 'h')) == 2


@pytest.mark.parametrize('field', ('requestId', 'id', 'sessionId'))
def test_an_id_that_is_no_valid_text_costs_no_other_response(tmp_path, field):
    bad = asst(0, 'm1', 'r1')
    (bad['message'] if field == 'id' else bad)[field] = '\ud83d'  # half of a surrogate pair: valid JSON, no valid text
    proj = write(tmp_path, [bad, asst(1, 'm2', 'r2')])
    claudecode.ingest(proj, tmp_path / 'h')
    assert len(ledger(tmp_path / 'h')) == (1 if field == 'sessionId' else 2)
    claudecode.load_contexts(proj, {SID})


@pytest.mark.parametrize('before', ('\0' * 4096, '\ufeff'))
def test_a_line_after_a_hole_in_the_file_is_read(tmp_path, before):
    """A power cut can leave a run of NUL bytes where the end of the file was; a resumed session appends after it."""
    proj = write(tmp_path, [asst(0, 'm1', 'r1'), before + json.dumps(asst(1, 'm2', 'r2')), before, asst(2, 'm3', 'r3')])
    out = claudecode.ingest(proj, tmp_path / 'h')
    assert out['calls'] == 3 and out['skipped'] == {'corrupt_line': 1}  # the hole with nothing after it
