import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from tokenscope import cachebust, core
from tokenscope.cachebust import Fingerprinter
from tokenscope.cli import main
from tokenscope.observer import Observer

MARK = 'SECRET-MARKER-9f3a'
TOOLS = [{'type': 'function', 'function': {'name': n, 'description': f'{MARK} {n}', 'parameters': {}}}
         for n in ('read_file', 'terminal')]


def pre(i, system='sys', tools=TOOLS, history=None, session='s1'):
    history = history if history is not None else [f'm{j}' for j in range(i + 1)]
    return {'session_id': session, 'api_request_id': f'r{i}', 'started_at': 100.0 + i, 'system_prompt': system,
            'request_messages': [{'role': 'system', 'content': system}] + [{'role': 'user', 'content': h} for h in history],
            'request': {'body': {'tools': tools}}}


def post(i, read, write, start, end=None, session='s1'):
    usage = {'input_tokens': 10, 'cache_read_tokens': read, 'cache_write_tokens': write, 'output_tokens': 5}
    return {'api_request_id': f'r{i}', 'session_id': session, 'started_at': start, 'ended_at': end or start + 1,
            'usage': usage}


def run(path, steps):
    """steps: (pre-payload, post-payload) per call, through the real observer queue."""
    fp = Fingerprinter(b'k' * 32, 3600)
    obs = Observer(path)
    for p, q in steps:
        obs.fingerprint_callback(fp)(**p)
        obs.callback('post_api_request')(**q)
    assert obs.close(timeout=15)


def causes(path, **kw):
    return [b['cause'] for b in sorted(cachebust.report(path, **kw)['top'], key=lambda b: b['started_at'])]


def two_calls(tmp_path, second_pre, gap=5.0):
    path = tmp_path / 'l.sqlite3'
    run(path, [(pre(0), post(0, 0, 50_000, 100)), (pre(1), post(1, 50_000, 100, 110)),
               (second_pre, post(2, 0, 60_000, 120 + gap))])
    return path


def test_no_raw_text_in_ledger_bytes(tmp_path):
    path = two_calls(tmp_path, pre(2, system=MARK * 50, history=['m0', MARK]))
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    blob = b''.join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith('l.sqlite3'))
    assert MARK.encode() not in blob and b'"description"' not in blob
    assert (tmp_path / 'l.sqlite3').stat().st_size > 0
    with core.reader(path) as db:
        row = dict(db.execute('SELECT * FROM cache_fingerprints WHERE api_request_id = "r2"').fetchone())
    assert row['tools_diff'] == '{"added":[],"removed":[]}' and row['tool_count'] == 2
    assert all(len(row[k]) == 32 for k in ('system_hash', 'tools_hash', 'history_hash'))


def test_system_prompt_change(tmp_path):
    r = cachebust.report(two_calls(tmp_path, pre(2, system='changed')))
    assert causes(tmp_path / 'l.sqlite3') == ['system_prompt'] and r['by_cause']['system_prompt']['write_tokens'] == 60_000


def test_tool_set_change_names_tool_diff(tmp_path):
    path = two_calls(tmp_path, pre(2, tools=TOOLS[:1]))
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'tool_set' and top['tool_diff'] == {'added': [], 'removed': ['terminal']}


def test_history_rewrite(tmp_path):
    assert causes(two_calls(tmp_path, pre(2, history=['m0', 'REWRITTEN', 'm2']))) == ['history_rewrite']


def test_appended_history_is_not_a_rewrite(tmp_path):
    # same prefix, so a write with no evidence for any segment stays unknown rather than blamed
    assert causes(two_calls(tmp_path, pre(2))) == ['unknown']


def test_idle_ttl_wins_and_lists_changed(tmp_path):
    path = two_calls(tmp_path, pre(2, system='changed'), gap=900)
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'idle_ttl' and top['also_changed'] == ['system_prompt'] and top['gap_s'] > 300
    assert causes(path, ttl=10_000) == ['system_prompt']


def test_idle_ttl_from_timing_without_fingerprints(tmp_path):
    path = tmp_path / 'l.sqlite3'
    for p in (post(0, 0, 50_000, 100), post(1, 50_000, 100, 110), post(2, 0, 60_000, 2000)):
        core.record(path, 'post_api_request', p)
    r = cachebust.report(path)
    assert r['fingerprint_rows'] == 0 and causes(path) == ['idle_ttl']


def test_unknown_without_fingerprints_and_never_zero(tmp_path):
    path = tmp_path / 'l.sqlite3'
    for p in (post(0, 0, 50_000, 100), post(1, 50_000, 100, 110), post(2, 0, 60_000, 115)):
        core.record(path, 'post_api_request', p)
    r = cachebust.report(path)
    assert causes(path) == ['unknown'] and r['by_cause']['unknown']['calls'] == 1
    assert r['by_cause']['system_prompt']['calls'] == 0 and r['main_calls'] == 3


def test_key_change_makes_hashes_incomparable(tmp_path):
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path)
    for i, key in enumerate((b'a' * 32, b'a' * 32, b'b' * 32)):
        fp = Fingerprinter(key, 3600)
        fp._prev.clear()
        obs.fingerprint_callback(fp)(**pre(i, system=f'sys{i}'))
        obs.callback('post_api_request')(**post(i, 0 if i in (0, 2) else 50_000, 50_000 if i < 2 else 60_000, 100 + 10 * i))
    assert obs.close(timeout=15)
    assert causes(path) == ['unknown']


def test_unserialisable_or_missing_segments_are_null_not_guessed():
    fp = Fingerprinter(b'k' * 32, 60)
    row = fp.row({'session_id': 's', 'api_request_id': 'r', 'request': {'body': {'tools': [object()]}}})
    assert row[4] is None and row[5] is None and row[6] is None  # system, tools, history all unknown
    assert fp.row({'api_request_id': 'r'}) is None


def test_cli_report_and_toggle(tmp_path, capsys):
    path = two_calls(tmp_path, pre(2, system='changed'))
    assert main(['--db', str(path), 'cachebust', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['by_cause']['system_prompt']['calls'] == 1
    assert main(['--db', str(path), 'cachebust']) == 0 and 'system_prompt' in capsys.readouterr().out
    assert main(['--db', str(path), 'cachebust', 'status']) == 0 and json.loads(capsys.readouterr().out)['enabled'] is False
    assert main(['--db', str(path), 'cachebust', 'on']) == 0 and json.loads(capsys.readouterr().out)['enabled'] is True
    assert cachebust.enabled(tmp_path) and len(cachebust.load_key(tmp_path, create=False)) == 32
    assert main(['--db', str(path), 'cachebust', 'off']) == 0 and not cachebust.enabled(tmp_path)
    assert json.loads(capsys.readouterr().out)['key_deleted'] is True


def test_fingerprints_expire_with_retention(tmp_path, monkeypatch):
    path = tmp_path / 'l.sqlite3'
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    run(path, [(pre(0), post(0, 0, 10, 100))])
    now += 8 * 86400
    assert Observer(path).close(timeout=15)
    with core.reader(path) as db:
        assert db.execute('SELECT count(*) FROM cache_fingerprints').fetchone()[0] == 0


@pytest.mark.parametrize('history', [30, 100])
def test_hook_cost_bound(history):
    """Loose CI bound (the documented numbers come from benchmarks/cachebust.py): the hook is opt-in because the
    realistic cost is above 1 ms, but it must stay far from the model-call scale."""
    from importlib import util
    from pathlib import Path
    spec = util.spec_from_file_location('bench', Path(__file__).parents[1] / 'benchmarks' / 'cachebust.py')
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    result = mod.run(calls=20, history=history)
    assert result['tools_json_bytes'] > 90_000 and result['p95_ms'] < 250


# ---- review findings: one test (or more) per finding ----

ROOT = Path(__file__).resolve().parents[1]


def marker(ttl=None):
    return {'type': 'ephemeral', **({'ttl': ttl} if ttl else {})}


def marked(content, ttl=None):
    """What agent/prompt_caching.py `_apply_cache_marker` sends: a string becomes one marked text part; a list gets
    the marker on its last part."""
    if type(content) is str:
        return [{'type': 'text', 'text': content, 'cache_control': marker(ttl)}]
    return content[:-1] + [{**content[-1], 'cache_control': marker(ttl)}]


def hermes_messages(n, edit=None):
    msgs = [{'role': 'user' if j % 2 == 0 else 'assistant', 'content': f'turn {j} text'} for j in range(n)]
    msgs[1] = {'role': 'assistant', 'content': [{'type': 'text', 'text': 'calling'},
                                                {'type': 'tool_use', 'id': 't1', 'name': 'read_file', 'input': {'p': 'a'}}]}
    msgs[2] = {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'file body'}]}
    if edit is not None:
        msgs[edit] = {**msgs[edit], 'content': 'EDITED'}
    return msgs


def anthropic_pre(i, n, ttl=None, edit=None, system_text='dynamic suffix', session='s1'):
    """A native-Anthropic pre_api_request payload as Hermes builds it: system is a list of blocks, rolling
    breakpoints on the last two messages, and the last tool marked."""
    msgs = hermes_messages(n, edit)
    for j in (n - 2, n - 1):
        msgs[j] = {**msgs[j], 'content': marked(msgs[j]['content'], ttl)}
    system = [{'type': 'text', 'text': 'static prefix', 'cache_control': marker(ttl)},
              {'type': 'text', 'text': system_text, 'cache_control': marker(ttl)}]
    tools = [{'name': 'read_file', 'input_schema': {}}, {'name': 'terminal', 'input_schema': {}, 'cache_control': marker(ttl)}]
    body = {'model': 'claude', 'system': system, 'messages': msgs, 'tools': tools}
    return {'session_id': session, 'api_request_id': f'r{i}', 'started_at': 100.0 + i, 'system_prompt': system,
            'request_messages': msgs, 'request': {'method': 'POST', 'body': body}}


def fingerprints(path):
    with core.reader(path) as db:
        return {r['api_request_id']: dict(r) for r in db.execute('SELECT * FROM cache_fingerprints')}


def health(path):
    with core.reader(path) as db:
        return dict(db.execute('SELECT name, count FROM observer_health'))


# 4: request-local cache decoration is not a content change
def test_rolling_breakpoint_is_not_a_history_rewrite(tmp_path):
    path = tmp_path / 'l.sqlite3'
    run(path, [(anthropic_pre(0, 4), post(0, 0, 50_000, 100)), (anthropic_pre(1, 6), post(1, 50_000, 100, 110)),
               (anthropic_pre(2, 8), post(2, 0, 60_000, 120))])
    rows = fingerprints(path)
    assert all(rows[f'r{i}']['system_hash'] for i in range(3))  # a list of system blocks is hashed
    assert rows['r1']['history_prefix_hash'] == rows['r0']['history_hash']
    assert rows['r2']['history_prefix_hash'] == rows['r1']['history_hash']
    assert rows['r0']['system_hash'] == rows['r2']['system_hash'] and rows['r0']['tools_hash'] == rows['r2']['tools_hash']
    assert causes(path) == ['unknown']


def test_real_edit_to_an_old_message_is_a_history_rewrite(tmp_path):
    path = tmp_path / 'l.sqlite3'
    run(path, [(anthropic_pre(0, 4), post(0, 0, 50_000, 100)), (anthropic_pre(1, 6), post(1, 50_000, 100, 110)),
               (anthropic_pre(2, 8, edit=3), post(2, 0, 60_000, 120))])
    assert causes(path) == ['history_rewrite']


def test_anthropic_system_change_is_named(tmp_path):
    path = tmp_path / 'l.sqlite3'
    run(path, [(anthropic_pre(0, 4), post(0, 0, 50_000, 100)), (anthropic_pre(1, 6), post(1, 50_000, 100, 110)),
               (anthropic_pre(2, 8, system_text='new memory'), post(2, 0, 60_000, 120))])
    assert causes(path) == ['system_prompt']


def test_same_content_with_or_without_marker_hashes_equal():
    fp = Fingerprinter(b'k' * 32, 60)
    plain = [{'type': 'text', 'text': 'static prefix'}, {'type': 'text', 'text': 'tail'}]
    deco = [{**plain[0], 'cache_control': marker()}, {**plain[1], 'cache_control': marker('1h')}]
    a = fp.row({'session_id': 'x', 'api_request_id': 'a', 'system_prompt': plain, 'request_messages': ['hi']})
    b = fp.row({'session_id': 'y', 'api_request_id': 'b', 'system_prompt': deco,
                'request_messages': [[{'type': 'text', 'text': 'hi', 'cache_control': marker()}]]})
    assert a[4] == b[4] and a[6] == b[6]
    # a multi-part split is different provider content and stays distinct
    c = fp.row({'session_id': 'z', 'api_request_id': 'c', 'system_prompt': plain[:1] + plain[1:] + plain[1:]})
    assert c[4] != a[4]


# 17: the request's own markers say how long its cache lives
def test_cache_ttl_comes_from_the_markers(tmp_path):
    fp = Fingerprinter(b'k' * 32, 60)
    ttl = core.FINGERPRINT_COLUMNS.index('cache_ttl_s')
    assert fp.row(anthropic_pre(0, 4, ttl='1h'))[ttl] == 3600
    assert fp.row(anthropic_pre(1, 4))[ttl] == 300
    assert fp.row(pre(0, session='plain'))[ttl] is None
    path = tmp_path / 'l.sqlite3'
    run(path, [(anthropic_pre(0, 4, ttl='1h'), post(0, 0, 50_000, 100)),
               (anthropic_pre(1, 6, ttl='1h'), post(1, 50_000, 100, 110)),
               (anthropic_pre(2, 8, ttl='1h', system_text='x'), post(2, 0, 60_000, 120 + 900))])
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'system_prompt' and top['ttl_s'] == 3600 and top['ttl_source'] == 'request'
    path5 = tmp_path / 'five.sqlite3'
    run(path5, [(anthropic_pre(0, 4), post(0, 0, 50_000, 100)), (anthropic_pre(1, 6), post(1, 50_000, 100, 110)),
                (anthropic_pre(2, 8, system_text='x'), post(2, 0, 60_000, 120 + 900))])
    assert causes(path5) == ['idle_ttl'] and causes(path5, ttl=10_000) == ['idle_ttl']  # the marker wins over --ttl
    top, = cachebust.report(two_calls(tmp_path, pre(2, system='changed'), gap=900), ttl=10_000)['top']
    assert top['cause'] == 'system_prompt' and top['ttl_source'] == 'default'  # no markers: --ttl applies


# 10: a retry reuses its api_request_id
def test_same_id_retry_is_compared_with_the_state_before_it(tmp_path):
    path = tmp_path / 'l.sqlite3'
    fp, obs = Fingerprinter(b'k' * 32, 3600), Observer(path)
    hook, done = obs.fingerprint_callback(fp), obs.callback('post_api_request')
    hook(**pre(0)), done(**post(0, 0, 50_000, 100))
    hook(**pre(1))  # first attempt fails
    obs.callback('api_request_error')(api_request_id='r1', session_id='s1', started_at=101.0, error_type='Timeout')
    hook(**pre(1)), done(**post(1, 50_000, 100, 110))  # the retry succeeds
    hook(**pre(2, history=['m0', 'REWRITTEN', 'm2'])), done(**post(2, 0, 60_000, 120))
    assert obs.close(timeout=15)
    rows = fingerprints(path)
    assert rows['r1']['prev_api_request_id'] == 'r0' and rows['r1']['prev_message_count'] == 1
    assert rows['r2']['prev_api_request_id'] == 'r1'
    assert causes(path) == ['history_rewrite']


def test_a_failed_call_between_two_successes_makes_history_not_comparable(tmp_path):
    path = tmp_path / 'l.sqlite3'
    fp, obs = Fingerprinter(b'k' * 32, 3600), Observer(path)
    hook, done = obs.fingerprint_callback(fp), obs.callback('post_api_request')
    hook(**pre(0)), done(**post(0, 50_000, 100, 100))
    hook(**pre(1, tools=TOOLS[:1]))  # never succeeds, so it is not in the report's chain
    hook(**pre(2, history=['m0', 'REWRITTEN', 'm2'])), done(**post(2, 0, 60_000, 110))
    assert obs.close(timeout=15)
    assert fingerprints(path)['r2']['prev_api_request_id'] == 'r1'
    top, = cachebust.report(path)['top']
    assert top['cause'] == 'unknown' and top['tool_diff'] is None  # neither the rewrite nor r1's diff is blamed


# 14
def test_tool_count_is_every_tool_and_long_diffs_say_truncated():
    fp = Fingerprinter(b'k' * 32, 60)
    tools = [{'name': 'ok'}, {'name': 'bad name with spaces'}, {'no_name': 1}]
    first = fp.row({'session_id': 's', 'api_request_id': 'a', 'request': {'body': {'tools': tools}}})
    assert first[10] == 3
    many = [{'name': f't{k}'} for k in range(cachebust.MAX_NAMES + 10)]
    diff = json.loads(fp.row({'session_id': 's', 'api_request_id': 'b', 'request': {'body': {'tools': many}}})[11])
    assert diff['truncated'] is True and len(diff['added']) == cachebust.MAX_NAMES and diff['removed'] == ['ok']


# 15
def test_segments_are_domain_separated():
    fp = Fingerprinter(b'k' * 32, 60)
    row = fp.row({'session_id': 's', 'api_request_id': 'a', 'system_prompt': [], 'request_messages': [],
                  'request': {'body': {'tools': []}}})
    assert row[4] and row[5] and row[6] and len({row[4], row[5], row[6]}) == 3  # all serialise to '[]'


# 13
def test_oversized_history_is_not_hashed_and_never_blamed(tmp_path):
    fp = Fingerprinter(b'k' * 32, 60, max_history_bytes=1000)
    row = fp.row(pre(0, history=['x' * 2000]))
    assert row[6] is None and row[7] is None and row[4] and row[5]  # system and tools still hashed
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path)
    hook = obs.fingerprint_callback(Fingerprinter(b'k' * 32, 3600, max_history_bytes=1000))
    hook(**pre(0, history=['a'])), obs.callback('post_api_request')(**post(0, 50_000, 100, 100))
    hook(**pre(1, history=['b' * 2000])), obs.callback('post_api_request')(**post(1, 0, 60_000, 110))
    assert obs.close(timeout=15)
    assert causes(path) == ['unknown']


def test_hook_cost_with_images_is_bounded():
    from importlib import util
    spec = util.spec_from_file_location('bench_img', ROOT / 'benchmarks' / 'cachebust.py')
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    over = mod.run(calls=5, history=30, images=3)
    assert over['history_hashed'] is False and over['p95_ms'] < 250
    assert mod.run(calls=5, history=30, images=1)['history_hashed'] is True


# 9
def test_concurrent_sessions_from_many_threads(tmp_path):
    import threading
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path, capacity=8192)
    fp = Fingerprinter(b'k' * 32, 3600, max_sessions=8)
    hook = obs.fingerprint_callback(fp)
    start = threading.Barrier(8)

    def agent(t):
        start.wait()
        for m in range(40):
            hook(**pre(m % 3, session=f't{t}-s{m % 20}'))
    threads = [threading.Thread(target=agent, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert obs.close(timeout=30)
    assert len(fp._prev) <= 8 and 'fingerprint_invalid' not in health(path)


# 2
def test_fingerprints_never_take_a_request_rows_place(tmp_path):
    import threading
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path, capacity=8)
    release, persist = threading.Event(), obs._persist

    def stalled(row=None):
        release.wait(10)
        return persist(row)
    obs._persist = stalled  # a writer stuck behind another process's lock
    fp = obs.fingerprint_callback(Fingerprinter(b'k' * 32, 3600))
    for i in range(30):
        fp(**pre(i))
    assert obs.queue.qsize() <= 4 and obs._counts['fingerprint_dropped'] >= 25
    for i in range(4):
        obs.callback('post_api_request')(**post(100 + i, 0, 0, 100 + i))
    assert obs._counts['dropped'] == 0
    release.set()
    assert obs.close(timeout=15)
    counts = health(path)
    assert core.summary(path)['requests'] == 4 and 'dropped' not in counts and counts['fingerprint_dropped'] >= 25


# 3
def test_fingerprint_write_failures_use_their_own_counters(tmp_path, monkeypatch):
    from tokenscope import observer as observer_module
    path = tmp_path / 'l.sqlite3'

    def broken(db, row):
        raise sqlite3.OperationalError('disk I/O error')
    monkeypatch.setattr(observer_module, 'insert_fingerprint', broken)
    obs = Observer(path)
    obs.fingerprint_callback(Fingerprinter(b'k' * 32, 3600))(**pre(0))
    obs.callback('post_api_request')(**post(0, 0, 10, 100))
    assert obs.close(timeout=15)
    counts = health(path)
    assert counts['fingerprint_dropped'] == counts['fingerprint_permanent'] == counts['fingerprint_write_errors'] == 1
    assert not any(counts.get(k) for k in ('dropped', 'permanent', 'write_errors', 'disk_dropped', 'retry_exhausted'))
    assert core.summary(path)['requests'] == 1


def test_fingerprint_at_its_disk_headroom_is_counted_apart_and_does_not_mark_a_write(tmp_path, monkeypatch):
    from tokenscope import observer as observer_module
    path = tmp_path / 'l.sqlite3'
    obs = Observer(path)
    assert obs.close(timeout=15)
    obs._db, obs._wrote = None, False
    row = Fingerprinter(b'k' * 32, 3600).row(pre(0))
    obs._write(row)
    assert obs._wrote is False  # an optional row does not pull housekeeping forward
    monkeypatch.setattr(observer_module, 'FINGERPRINT_DISK_HEADROOM', 1.0)  # no room left for diagnostics
    assert obs._persist(row) is True
    assert obs._counts['fingerprint_disk_dropped'] == 1 and not obs._counts['dropped']
    obs._persist(core.project('post_api_request', post(0, 0, 10, 100)))
    assert obs._wrote is True
    obs._db.close()
    assert core.summary(path)['requests'] == 1


# 5
def test_off_deletes_the_key_and_the_digests(tmp_path, capsys):
    path = two_calls(tmp_path, pre(2))
    assert main(['--db', str(path), 'cachebust', 'on']) == 0
    old = json.loads(capsys.readouterr().out)['key_id']
    assert len(fingerprints(path)) == 3
    assert main(['--db', str(path), 'cachebust', 'off']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['key_deleted'] is True and out['fingerprint_rows_deleted'] == 3 and out['enabled'] is False
    assert not (tmp_path / cachebust.KEY_FILE).exists() and fingerprints(path) == {}
    assert main(['--db', str(path), 'cachebust', 'on']) == 0
    assert json.loads(capsys.readouterr().out)['key_id'] not in (None, old)  # a fresh key


def test_off_with_a_busy_ledger_still_deletes_the_key_and_says_rows_expire(tmp_path):
    path = two_calls(tmp_path, pre(2))
    cachebust.set_enabled(tmp_path, True)
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute('BEGIN IMMEDIATE')
        cachebust.set_enabled(tmp_path, False)
        out = cachebust.forget(tmp_path, path, wait_s=0.2)
        other.execute('ROLLBACK')
    assert out['key_deleted'] is True and out['fingerprint_rows_deleted'] is None
    assert 'expire with retention' in out['fingerprint_rows_note']
    assert not (tmp_path / cachebust.KEY_FILE).exists()


# 8
def test_empty_or_short_key_file_is_replaced(tmp_path):
    (tmp_path / cachebust.KEY_FILE).write_bytes(b'')
    assert cachebust.load_key(tmp_path, create=False) is None
    key = cachebust.load_key(tmp_path)
    assert len(key) == 32 and (tmp_path / cachebust.KEY_FILE).read_bytes() == key
    assert (tmp_path / (cachebust.KEY_FILE + '.invalid')).exists()
    assert not list(tmp_path.glob('*.tmp'))


def test_concurrent_key_creation_agrees_on_one_whole_key(tmp_path):
    import threading
    keys, start = [], threading.Barrier(12)

    def create():
        start.wait()
        keys.append(cachebust.load_key(tmp_path))
    threads = [threading.Thread(target=create) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(keys)) == 1 and len(keys[0]) == 32
    assert (tmp_path / cachebust.KEY_FILE).read_bytes() == keys[0] and not list(tmp_path.glob('*.tmp'))


def test_wrong_key_length_is_refused():
    with pytest.raises(ValueError):
        Fingerprinter(b'', 60)


# 16
def test_observer_imports_without_the_cachebust_module():
    import subprocess
    import sys
    code = ("import sys; sys.modules['tokenscope.cachebust'] = None\n"
            "import tokenscope.observer, tokenscope.core\n"
            "assert 'tokenscope.cachebust' not in [k for k, v in sys.modules.items() if v is not None]\n"
            "print('ok')")
    done = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == 'ok', done.stderr


# 12
def test_dashboard_route_payload_and_cache(tmp_path, monkeypatch):
    pytest.importorskip('fastapi')
    import importlib.util
    import sys
    import types
    home = tmp_path / 'home'
    hc = types.ModuleType('hermes_constants')
    hc.get_hermes_home = lambda: home
    monkeypatch.setitem(sys.modules, 'hermes_constants', hc)
    spec = importlib.util.spec_from_file_location('ts_plugin_api_cb', ROOT / 'dashboard' / 'plugin_api.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    assert api.get_cachebust() == {'status': 'missing'}
    (home / 'tokenscope').mkdir(parents=True)
    two_calls(home / 'tokenscope', pre(2, system='changed'))
    (home / 'tokenscope' / 'l.sqlite3').rename(home / 'tokenscope' / 'ledger.sqlite3')
    for suffix in ('-wal', '-shm'):
        with __import__('contextlib').suppress(FileNotFoundError):
            (home / 'tokenscope' / f'l.sqlite3{suffix}').rename(home / 'tokenscope' / f'ledger.sqlite3{suffix}')
    out = api.get_cachebust()
    assert out['status'] == 'ok' and out['busts'] == 1 and out['by_cause']['system_prompt']['calls'] == 1
    assert out['top'][0]['cause'] == 'system_prompt' and 'session' in out['top'][0]
    calls = []
    monkeypatch.setattr(cachebust, 'report', lambda db: calls.append(db) or {'busts': -1})
    assert api.get_cachebust() is out and calls == []  # served from the cache within CACHE_TTL
    monkeypatch.setattr(api, 'CACHE_TTL', 0)
    assert api.get_cachebust()['busts'] == -1


# 18 and 19: the CLI writes the settings where register() reads them; the hook is registered only when on
class _Ctx:
    def __init__(self):
        self.hooks, self.unload = [], []

    def register_hook(self, name, fn):
        self.hooks.append(name)

    def on_unload(self, fn):
        self.unload.append(fn)

    def register_cli_command(self, *a, **k):
        pass


def _plugin(monkeypatch, home):
    import importlib.util
    import sys
    import types
    hc = types.ModuleType('hermes_constants')
    hc.get_hermes_home = lambda: home
    monkeypatch.setitem(sys.modules, 'hermes_constants', hc)
    monkeypatch.delenv('TOKENSCOPE_CONTEXT_FIXTURE_PORT', raising=False)
    spec = importlib.util.spec_from_file_location('ts_plugin_root', ROOT / '__init__.py',
                                                  submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, 'ts_plugin_root', mod)
    spec.loader.exec_module(mod)
    return mod


def _register(plugin):
    ctx = _Ctx()
    plugin.register(ctx)
    for fn in ctx.unload:
        fn()
    return ctx.hooks


def test_register_adds_pre_api_request_only_when_enabled_by_the_cli(tmp_path, monkeypatch, capsys):
    home = tmp_path / 'profile'
    plugin = _plugin(monkeypatch, home)
    assert 'pre_api_request' not in _register(plugin)
    assert main(['cachebust', 'on']) == 0  # no --db: the active profile, as `hermes tokenscope cachebust on`
    status = json.loads(capsys.readouterr().out)
    assert status['settings_dir'] == str(home / 'tokenscope') and status['hook'] is None
    assert _register(plugin).count('pre_api_request') == 1
    assert main(['cachebust', 'status']) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['hook']['hook_registered'] is True and status['hook_uses_current_key'] is True
    assert main(['cachebust', 'off']) == 0
    capsys.readouterr()
    assert 'pre_api_request' not in _register(plugin)
    assert not (home / 'tokenscope' / cachebust.STATUS).exists()


def test_status_reports_a_hook_that_failed_to_register(tmp_path, monkeypatch, capsys):
    home = tmp_path / 'profile'
    plugin = _plugin(monkeypatch, home)
    cachebust.set_enabled(home / 'tokenscope', True)
    import importlib
    plugin_cachebust = importlib.import_module('ts_plugin_root.tokenscope.cachebust')
    monkeypatch.setattr(plugin_cachebust, 'load_key', lambda *a, **k: b'short')
    assert 'pre_api_request' not in _register(plugin)  # the observer itself still loaded
    assert main(['cachebust', 'status']) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['enabled'] is True and status['hook']['hook_registered'] is False
    assert status['hook']['error'] == 'ValueError' and status['hook_uses_current_key'] is False
