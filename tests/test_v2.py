import json
import sqlite3
import time

from tokenscope.cli import main
from tokenscope.core import record
from tokenscope.summary import build, context_meter, diff_metrics, digest_metrics

NOW = time.time()
HOME_DIR = 'C:/Users/jpdal'


def call(db, n, sid, start, end, inp, write=0, read=0, out=10, **extra):
    usage = {'input_tokens': inp - read - write, 'cache_read_tokens': read, 'cache_write_tokens': write,
             'output_tokens': out, 'prompt_tokens': inp}
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start,
                                           'ended_at': end, 'usage': usage, 'provider': 'p', **extra})


def make_home(tmp_path):
    home = tmp_path / 'hermes'
    (home / 'profiles' / 'coder').mkdir(parents=True)
    t = NOW - 600
    call(home / 'tokenscope' / 'ledger.sqlite3', 1, 'hub', t, t + 1, 1000, write=1000)
    call(home / 'tokenscope' / 'ledger.sqlite3', 2, 'hub', t + 10, t + 11, 50_000, write=40_000)
    call(home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3', 3, 'kid', t + 20, t + 21, 130_000, model='m')
    call(home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3', 4, 'solo', t + 30, t + 31, 100)
    with sqlite3.connect(home / 'state.db') as c:
        c.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        c.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,'
                  ' active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)')
        c.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [
            ('hub', 'opus', 'C:\\Users\\jpdal', None, None), ('kid', 'sonnet', 'C:\\x\\proj', 'C:\\x\\proj', 'hub'),
            ('solo', 'sonnet', 'C:\\Users\\jpdal', None, None)])
        rd = json.dumps([{'id': 'c1', 'function': {'name': 'read_file', 'arguments': json.dumps({'path': 'C:\\a\\f.py'})}}])
        msgs = [('hub', 'assistant', '', None, rd, None, t), ('hub', 'tool', 'x' * 400, 'c1', None, 'read_file', t + 1),
                ('hub', 'assistant', '', None, rd.replace('c1', 'c2'), None, t + 2),
                ('hub', 'tool', 'x' * 400, 'c2', None, 'read_file', t + 3),
                ('hub', 'assistant', 'secret reply', None, None, None, t + 4),
                ('hub', 'tool', 'y' * 100_000, 'c3', None, 'mcp__cce__search', t + 5), ('hub', 'assistant', '', None, None, None, t + 6)]
        c.executemany('INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp)'
                      ' VALUES (?,?,?,?,?,?,?)', msgs)
    return home


def run(capsys, home, *args):
    assert main([*args, '--home', str(home), '--json']) == 0
    return json.loads(capsys.readouterr().out)


def test_tools_projects_waste(tmp_path, capsys):
    home = make_home(tmp_path)
    tools = {t['tool']: t for t in run(capsys, home, 'tools')['tools']}
    assert tools['read_file']['calls'] == 2 and tools['read_file']['result_tokens'] == 200
    assert tools['read_file']['reread_tokens'] == 100 * 3 + 100 * 2  # later assistant turns after each result
    assert tools['mcp:cce']['result_tokens'] == 25_000 and tools['mcp:cce']['reread_tokens'] == 25_000
    projects = run(capsys, home, 'projects')
    names = {p['project']: p for p in projects['projects']}
    assert names['no project (home folder)']['sessions'] == 2 and names['proj']['sessions'] == 1
    assert projects['delegation_trees'][0]['sessions'] == 2  # hub + child across profiles
    waste = {w['kind']: w for w in run(capsys, home, 'waste')['findings']}
    assert waste['repeated_file_reads']['tokens'] == 100 and waste['results_over_20k_tokens']['count'] == 1
    assert 'idle_gap_cache_rebuilds' not in waste  # the only rebuild had a 9s gap
    only = run(capsys, home, 'projects', '--profile', 'coder')
    assert sum(p['sessions'] for p in only['projects']) == 2


def test_summary_context_windows_privacy(tmp_path, capsys):
    home = make_home(tmp_path)
    d = build(home, days=1, now=NOW)
    assert d['calls'] == 4 and d['label'] == 'proxy, not billing'
    m = context_meter(home)
    assert m['context_tokens'] == 100 and m['status'] == 'ok' and len(str(m['session'])) == 8
    big = context_meter(home, ['coder'])
    assert big['profile'] == 'coder'
    w = run(capsys, home, 'windows', '--limit-5h', '1000000')
    assert w['routes']['p']['5h']['pct_of_limit'] != 'unknown' and w['routes']['p']['week']['limit'] == 'unknown'
    for cmd in ('today', 'week', 'tools', 'waste', 'projects', 'windows', 'context'):
        out = json.dumps(run(capsys, home, cmd))
        assert '"hub"' not in out and 'secret reply' not in out
    assert main(['today', '--home', str(home)]) == 0
    assert len(capsys.readouterr().out.splitlines()) <= 40


def test_digest_diff_same_profiles(tmp_path):
    home = make_home(tmp_path)
    base = digest_metrics(home, None, 1, NOW)
    cur = digest_metrics(home, ['coder'], 1, NOW)
    d = diff_metrics(base, cur)
    assert d['common_profiles'] == 1 and d['excluded'] == ['default']
    assert d['baseline_per_day'] == d['current_per_day']
