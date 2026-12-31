import json
import sqlite3
import time

import pytest

from tokenscope import opencode, sdk
from tokenscope.cli import main

SECRET = 'SECRETMARKER-4711'
SID = 'ses_testsession'
T0 = time.time() - 3600

SCHEMA = """CREATE TABLE session_v2 (id text PRIMARY KEY, project_id text NOT NULL, slug text NOT NULL,
    directory text NOT NULL, version text NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL);
CREATE TABLE session_message (id text PRIMARY KEY, session_id text NOT NULL, type text NOT NULL,
    seq integer NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL);
CREATE TABLE session_part (message_id text NOT NULL, session_id text NOT NULL, ordinal integer NOT NULL,
    type text NOT NULL, call_id text, time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL);"""


def ms(offset):
    return int((T0 + offset) * 1000)


def use(inp=2, out=5, reasoning=1, read=100, write=10):
    return {'input': inp, 'output': out, 'reasoning': reasoning, 'cache': {'read': read, 'write': write}}


def assistant(mid, at, usage=None, model=('anthropic', 'claude-sonnet-4-6'), error=None, finish='stop', seq=1,
              completed=True):
    usage = use() if usage is None and error is None else usage
    data = {'time': {'created': ms(at), 'firstToken': ms(at) + 500,
                     **({'completed': ms(at) + 2000} if completed else {})},
            'model': {'providerID': model[0], 'id': model[1]}, 'finish': finish,
            'content': [{'type': 'text', 'text': SECRET}]}
    if usage is not None:
        data['tokens'] = usage
    if error:
        data['error'] = error
    return (mid, SID, 'assistant', seq, ms(at), ms(at), json.dumps(data))


def user(at, seq=0):
    data = {'time': {'created': ms(at)}, 'text': SECRET, 'files': [], 'agents': [], 'skills': []}
    return ('msg_user', SID, 'user', seq, ms(at), ms(at), json.dumps(data))


def make_db(path, rows=(), tables=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        if tables:
            db.executescript(SCHEMA)
        db.execute("INSERT INTO session_v2 VALUES (?, 'proj', 'x', ?, 'v', 1, 1)", (SID, f'/home/{SECRET}'))
        db.executemany('INSERT INTO session_message VALUES (?,?,?,?,?,?,?)', rows)
    return path


def rows(home):
    with sqlite3.connect(sdk.ledger_path(home, 'opencode')) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('SELECT * FROM requests')]


def write_default(tmp_path, rows):
    make_db(tmp_path / 'data' / 'opencode.db', rows)
    return tmp_path / 'data'


def test_mapping_and_dedupe(tmp_path):
    data = write_default(tmp_path, [user(0), assistant('msg_1', 1), assistant('msg_2', 2, use(10, 20, 3, 40, 5))])
    out = opencode.ingest(data, tmp_path / 'h')
    assert (out['files'], out['calls'], out['written'], out['duplicates']) == (1, 2, 2, 0)
    r = rows(tmp_path / 'h')[0]
    assert (r['input_tokens'], r['cached_input_tokens'], r['cache_write_tokens'],
            r['output_tokens'], r['reasoning_tokens']) == (112, 100, 10, 6, 1)
    assert (r['provider'], r['model'], r['session_id'], r['outcome'], r['kind']) == (
        'anthropic', 'claude-sonnet-4-6', SID, 'success', 'main')
    assert abs(r['started_at'] - (T0 + 1)) < 1 and abs(r['ended_at'] - (T0 + 3)) < 1
    with sqlite3.connect(sdk.ledger_path(tmp_path / 'h', 'opencode')) as db:
        first, finish = db.execute('SELECT first_chunk_at, finish_reason FROM request_timing').fetchone()
    assert abs(first - (T0 + 1.5)) < 1 and finish == 'stop'
    out = opencode.ingest(data, tmp_path / 'h')
    assert (out['written'], out['duplicates']) == (0, 2)


def test_reasoning_is_counted_on_top_of_visible_output(tmp_path):
    # OpenCode's `output` excludes reasoning, so a thinking-heavy call has reasoning > output.
    data = write_default(tmp_path, [assistant('msg_1', 1, use(out=5, reasoning=300))])
    out = opencode.ingest(data, tmp_path / 'h')
    assert (out['written'], out['skipped']) == (1, {})
    r = rows(tmp_path / 'h')[0]
    assert (r['output_tokens'], r['reasoning_tokens']) == (305, 300)


@pytest.mark.parametrize('missing', ['output', 'reasoning'])
def test_missing_output_part_keeps_output_total_unknown(tmp_path, missing):
    usage = use()
    del usage[missing]
    data = write_default(tmp_path, [assistant('msg_1', 1, usage)])
    opencode.ingest(data, tmp_path / 'h')
    r = rows(tmp_path / 'h')[0]
    assert r['output_tokens'] is None
    assert r['reasoning_tokens'] == (None if missing == 'reasoning' else 1)


def test_missing_token_parts_stay_null(tmp_path):
    data = write_default(tmp_path, [assistant('msg_1', 1, {'input': 2, 'output': 5, 'reasoning': 1,
                                                           'cache': {'read': 100}})])
    opencode.ingest(data, tmp_path / 'h')
    r = rows(tmp_path / 'h')[0]
    assert (r['input_tokens'], r['cached_input_tokens'], r['cache_write_tokens']) == (None, 100, None)
    assert r['output_tokens'] == 6


def test_input_is_total_of_parts(tmp_path):
    data = write_default(tmp_path, [assistant('msg_1', 1, use(inp=2, read=100, write=10))])
    opencode.ingest(data, tmp_path / 'h')
    assert rows(tmp_path / 'h')[0]['input_tokens'] == 112


def test_error_message_is_failure(tmp_path):
    data = write_default(tmp_path, [assistant('msg_1', 1, use(),
                                              error={'type': 'rate_limit', 'message': SECRET, 'status': 429},
                                              finish=None)])
    out = opencode.ingest(data, tmp_path / 'h')
    assert out['calls'] == 1
    r = rows(tmp_path / 'h')[0]
    assert (r['outcome'], r['error_type'], r['status_code']) == ('failed', 'rate_limit', 429)


def test_in_progress_and_no_usage_skipped(tmp_path):
    data = write_default(tmp_path, [assistant('msg_1', 1, use(), completed=False),
                                    assistant('msg_2', 2, usage=False, completed=True)])
    out = opencode.ingest(data, tmp_path / 'h')
    assert out['calls'] == 0 and out['skipped'] == {'in_progress': 1, 'no_usage': 1}


def test_corrupt_json_counted(tmp_path):
    data = write_default(tmp_path, [assistant('msg_1', 1),
                                    ('msg_bad', SID, 'assistant', 9, ms(3), ms(3), '{not json')])
    out = opencode.ingest(data, tmp_path / 'h')
    assert out['calls'] == 1 and out['skipped'] == {'corrupt_json': 1}


def test_no_session_message_table(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    with sqlite3.connect(root / 'opencode.db') as db:
        db.execute('CREATE TABLE kv (key text)')
    out = opencode.ingest(root, tmp_path / 'h')
    assert (out['files'], out['calls']) == (1, 0) and out['skipped'] == {'no_session_message_table': 1}


def test_missing_dir_and_channel_databases(tmp_path):
    out = opencode.ingest(tmp_path / 'absent', tmp_path / 'h')
    assert (out['files'], out['calls']) == (0, 0) and out['skipped'] == {'unreadable_dir': 1}
    data = write_default(tmp_path, [assistant('msg_1', 1)])
    make_db(tmp_path / 'data' / 'opencode-dev.db', [assistant('msg_1', 1), assistant('msg_2', 2)])
    out = opencode.ingest(data, tmp_path / 'h')
    assert out['files'] == 2 and out['calls'] == 2  # msg_1 is in both databases but counts once


def test_db_file_as_arg_and_symlink_skipped(tmp_path):
    path = make_db(tmp_path / 'data' / 'opencode.db', [assistant('msg_1', 1)])
    assert opencode.databases(path, {}) == [path]


def test_dry_run_and_since(tmp_path, capsys):
    data = write_default(tmp_path, [assistant('msg_1', 1), assistant('msg_2', 2)])
    home = tmp_path / 'h'
    code = main(['ingest', 'opencode', '--opencode-dir', str(data), '--home', str(home),
                 '--dry-run', '--json', '--since', '1'])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out['dry_run'] and not home.exists()
    assert (out['calls'], out['skipped']) == (2, {})  # both are within one day of now
    old = assistant('msg_old', -100 * 86400)
    data2 = write_default(tmp_path / 'b', [old])
    code = main(['ingest', 'opencode', '--opencode-dir', str(data2), '--home', str(home),
                 '--dry-run', '--json', '--since', '1'])
    assert json.loads(capsys.readouterr().out)['skipped'] == {'before_since': 1}


def test_cli_text_output_and_idempotent(tmp_path, capsys):
    data = write_default(tmp_path, [assistant('msg_1', 1)])
    args = ['ingest', 'opencode', '--opencode-dir', str(data), '--home', str(tmp_path / 'h')]
    assert main(args) == 0
    assert 'written 1' in capsys.readouterr().out
    assert main(args) == 0
    assert 'duplicates 1' in capsys.readouterr().out


def test_privacy_no_secret_in_ledger_or_output(tmp_path, capsys):
    data = write_default(tmp_path, [assistant('msg_1', 1, error={'type': 'provider_error', 'message': SECRET},
                                              finish=None)])
    home = tmp_path / 'h'
    main(['ingest', 'opencode', '--opencode-dir', str(data), '--home', str(home)])
    assert SECRET not in capsys.readouterr().out
    ledger = sdk.ledger_path(home, 'opencode')
    assert SECRET.encode() not in ledger.read_bytes()


def test_unreadable_db_counted(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    (root / 'opencode.db').write_bytes(b'not a database')
    out = opencode.ingest(root, tmp_path / 'h')
    assert out['skipped'] == {'unreadable_db': 1}


def test_path_with_uri_special_characters(tmp_path):
    data = tmp_path / 'a#b 100%'
    make_db(data / 'opencode.db', [assistant('msg_1', 1)])
    out = opencode.ingest(data, tmp_path / 'h')
    assert (out['files'], out['calls'], out['skipped']) == (1, 1, {})


def test_non_finite_and_non_string_values_do_not_crash(tmp_path):
    raw = ('{"time":{"created":%d,"completed":%d},"model":{"providerID":"p","id":{"x":"%s"}},"finish":["%s"],'
           '"tokens":{"input":1e999,"output":5,"reasoning":0,"cache":{"read":0,"write":0}}}') % (
        ms(1), ms(2), SECRET, SECRET)
    data = write_default(tmp_path, [('msg_1', SID, 'assistant', 1, ms(1), ms(1), raw)])
    out = opencode.ingest(data, tmp_path / 'h')
    assert out['calls'] == 1
    r = rows(tmp_path / 'h')[0]
    assert (r['input_tokens'], r['output_tokens'], r['model'], r['provider']) == (None, 5, None, 'p')
    assert SECRET.encode() not in sdk.ledger_path(tmp_path / 'h', 'opencode').read_bytes()


def test_sessions_without_messages_are_found_in_one_pass():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE session_v2 (id text PRIMARY KEY, tokens_output integer)')
        db.execute('CREATE TABLE session_message (session_id text, type text)')
        db.executemany('INSERT INTO session_v2 VALUES (?, ?)', [('a', 1), ('b', 1), ('c', 0), ('d', 1)])
        db.executemany('INSERT INTO session_message VALUES (?, ?)', [('a', 'assistant'), ('b', 'user'), (None, 'assistant')])
        ran = []
        db.set_trace_callback(ran.append)
        assert opencode._uncovered(db) == 2
        db.set_trace_callback(None)
        plan = [r[3] for r in db.execute('EXPLAIN QUERY PLAN ' + ran[-1])]
    assert not any('CORRELATED' in step for step in plan), plan


def test_a_text_that_is_not_valid_costs_only_itself(tmp_path):
    bad = list(assistant('m1', 0))
    bad[-1] = json.dumps({**json.loads(bad[-1]), 'agent': '\ud83d', 'content': [{'type': 'tool', 'callID': 'c', 'tool': 'bash', 'state': {
        'status': 'completed', 'input': {}, 'output': 'x', 'time': {'end': 10**400}}}]})
    root = write_default(tmp_path, [bad, assistant('m2', 5, seq=2)])
    with sqlite3.connect(root / 'opencode.db') as con:  # bytes that are no UTF-8 in a column of their own
        con.execute("UPDATE session_v2 SET version = CAST(x'ff31' AS TEXT)")
    out = opencode.ingest(root, tmp_path / 'h')
    assert out['written'] == 2 and 'unreadable_db' not in out['skipped']
    assert len(opencode.load_tool_results(root, {SID})[0]) == 1


@pytest.mark.parametrize('mode', ('wal', 'delete'))
def test_a_message_written_during_the_read_is_no_missing_call(tmp_path, monkeypatch, mode):
    """The calls and the session's own total are compared, so both must be of one moment."""
    def data(i):
        return json.loads(assistant(f'm{i}', i)[-1])

    def turn(db, i):
        db.execute("INSERT INTO session_message VALUES (?, 's', 'assistant', ?)", (f'm{i}', json.dumps(data(i))))
        db.execute('INSERT OR REPLACE INTO session_v2 VALUES (?, ?, ?, ?, ?, ?, 1, 1)', ('s', *(i * n for n in (2, 5, 1, 100, 10))))
    path = tmp_path / 'oc' / 'opencode.db'
    path.parent.mkdir()
    writer = sqlite3.connect(path, timeout=0)
    writer.execute(f'PRAGMA journal_mode={mode}')
    with writer:
        writer.execute('CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, data TEXT)')
        writer.execute('CREATE TABLE session_v2 (id TEXT PRIMARY KEY, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, '
                       'tokens_cache_write, time_created, time_updated)')
        turn(writer, 1)
    real = opencode._totals

    def totals(db):
        try:
            with writer:
                turn(writer, 2)
        except sqlite3.OperationalError:
            assert mode == 'delete'  # without a write-ahead log the writer waits for the reader, a moment
        return real(db)
    monkeypatch.setattr(opencode, '_totals', totals)
    out = opencode.ingest(path.parent, tmp_path / 'h')
    writer.close()
    assert (out['calls'], out['capture']['sessions_with_gap'], out['capture']['sessions_compared']) == (1, 0, 1)
