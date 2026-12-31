"""CLI, dashboard and MCP say the same about one agent's tool output (#194): one scenario per agent, on synthetic data."""

import json
import os
import shutil
import sqlite3
import time
from unittest import mock

import pytest

from tokenscope import claudecode, core, mcpserver, webdash
from tokenscope import codex as codex_reader
from tokenscope import opencode as opencode_reader
from tokenscope.cli import main

T0 = time.time() - 3600
BIG = 'x = 1\n' * 20_000  # over the 20K-token threshold
AGENTS = {'claude-code': 'agent:claude-code', 'codex': 'agent:codex', 'opencode': 'agent:opencode', 'hermes': 'default'}
READS = 4


def iso(at):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(T0 + at))


def jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')


def claude(base):
    lines, sid = [], 'claude-session'
    for i in range(READS):
        usage = {'input_tokens': 2, 'cache_read_input_tokens': 1000, 'cache_creation_input_tokens': 10, 'output_tokens': 5}
        lines.append({'type': 'assistant', 'sessionId': sid, 'timestamp': iso(i * 10), 'requestId': f'r{i}', 'message': {
            'id': f'm{i}', 'model': 'claude-sonnet-4-6', 'usage': usage,
            'content': [{'type': 'tool_use', 'id': f'u{i}', 'name': 'Read', 'input': {'file_path': '/w/big.py'}}]}})
        lines.append({'type': 'user', 'sessionId': sid, 'timestamp': iso(i * 10 + 1), 'message': {
            'content': [{'type': 'tool_result', 'tool_use_id': f'u{i}', 'content': BIG}]}})
    jsonl(base / 'projects' / 'w' / f'{sid}.jsonl', lines)


def codex(base):
    sid = 'codex-session'
    lines = [{'timestamp': iso(0), 'type': 'session_meta', 'payload': {'id': sid, 'source': 'exec', 'model_provider': 'openai'}},
             {'timestamp': iso(0), 'type': 'turn_context', 'payload': {'turn_id': 't', 'model': 'gpt-x'}}]
    for i in range(READS):
        use = {'input_tokens': 1000, 'cached_input_tokens': 600, 'output_tokens': 5, 'reasoning_output_tokens': 0,
               'total_tokens': 1005, 'cache_write_input_tokens': 0}
        lines += [{'timestamp': iso(i * 10), 'type': 'response_item', 'payload': {
                       'type': 'function_call', 'call_id': f'c{i}', 'name': 'shell', 'arguments': '{"command":["cat","big.py"]}'}},
                  {'timestamp': iso(i * 10), 'type': 'token_usage_record',
                   'payload': {'session_id': sid, 'thread_id': sid, 'turn_id': 't', 'response_id': f'r{i}', 'usage': use}},
                  {'timestamp': iso(i * 10 + 1), 'type': 'response_item',
                   'payload': {'type': 'function_call_output', 'call_id': f'c{i}', 'output': BIG}}]
    jsonl(base / 'sessions' / '2026' / '01' / '01' / f'rollout-x-{sid}.jsonl', lines)


def opencode(base):
    base.mkdir(parents=True)
    with sqlite3.connect(base / 'opencode.db') as db:
        db.executescript(
            'CREATE TABLE session_message (id text, session_id text, type text, seq integer, time_created integer, data text);'
            'CREATE TABLE session_part (message_id text, session_id text, ordinal integer, type text, call_id text, data text);')
        for i in range(READS):
            at = int((T0 + i * 10) * 1000)
            data = {'time': {'created': at, 'completed': at + 1000}, 'finish': 'stop',
                    'model': {'providerID': 'anthropic', 'id': 'claude-sonnet-4-6'},
                    'tokens': {'input': 2, 'output': 5, 'reasoning': 0, 'cache': {'read': 1000, 'write': 10}},
                    'content': [{'type': 'tool', 'id': f'c{i}', 'name': 'read', 'state': {
                        'status': 'completed', 'input': {'filePath': '/w/big.py'},
                        'content': [{'type': 'text', 'text': BIG}]}, 'time': {'completed': at + 500}}]}
            db.execute('INSERT INTO session_message VALUES (?,?,?,?,?,?)',
                       (f'm{i}', 'ses_parity', 'assistant', i, at, json.dumps(data)))


def hermes(home):
    ledger = home / 'tokenscope' / 'ledger.sqlite3'
    core.connect_writer(ledger).close()
    with sqlite3.connect(ledger) as db:
        for i in range(READS):
            db.execute('INSERT INTO requests (event_id, request_id, kind, outcome, session_id, provider, model, api_mode,'
                       ' started_at, ended_at, input_tokens, cached_input_tokens, cache_write_tokens, output_tokens)'
                       " VALUES (?, ?, 'main', 'success', 's', 'p', 'm', 'x', ?, ?, 1012, 1000, 10, 5)",
                       (f'e{i}', f'e{i}', T0 + i * 10, T0 + i * 10 + 1))
    with sqlite3.connect(home / 'state.db') as db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        db.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp,'
                   ' active INTEGER DEFAULT 1, id INTEGER PRIMARY KEY AUTOINCREMENT)')
        for i in range(READS):
            call = json.dumps([{'id': f'c{i}', 'function': {'name': 'read_file', 'arguments': '{"path":"/w/big.py"}'}}])
            db.execute("INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES ('s','assistant','',?,?)",
                       (call, T0 + i * 10))
            db.execute('INSERT INTO messages (session_id, role, content, tool_call_id, tool_name, timestamp)'
                       " VALUES ('s','tool',?,?,'read_file',?)", (BIG, f'c{i}', T0 + i * 10 + 1))


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    dirs = {k: tmp_path / k for k in ('claude', 'codex', 'opencode')}
    for var, k in (('CLAUDE_CONFIG_DIR', 'claude'), ('CODEX_HOME', 'codex'), ('OPENCODE_DATA_DIR', 'opencode')):
        monkeypatch.setenv(var, str(dirs[k]))
    claude(dirs['claude'])
    codex(dirs['codex'])
    opencode(dirs['opencode'])
    home = tmp_path / 'home'
    hermes(home)
    for agent in ('claude-code', 'codex', 'opencode'):
        assert main(['ingest', agent, '--home', str(home)]) == 0
    capsys.readouterr()
    mcpserver._memo.clear()
    return home, dirs


def cli(capsys, *args):
    assert main([*args, '--json']) == 0
    return json.loads(capsys.readouterr().out)


def page(home, route, source=None):
    service = webdash.Service(home)
    try:
        code, out = service.handle(route, {'source': [source]} if source else {})
    finally:
        service.close()
    assert code == 200 and out['status'] == 'ok', out
    return out


def mcp(home, tool, agent):
    out = mcpserver.call_tool(home, tool, {'agent': agent})
    assert not out['isError'], out
    return out['content'][0]['text'], out['structuredContent']


def waste_of(findings):
    return sorted((f['kind'], f['count'], f['tokens']) for f in findings)


@pytest.mark.parametrize('agent', AGENTS)
def test_cli_dashboard_and_mcp_agree(world, capsys, agent):
    home, _ = world
    name = AGENTS[agent]
    flags = ('--home', str(home), '--source', 'all', '--profile', name)
    waste = waste_of(cli(capsys, 'waste', *flags)['findings'])
    kinds = {k for k, _, _ in waste}
    assert 'results_over_20k_tokens' in kinds
    if agent != 'codex':  # Codex has no whole-file read tool
        assert 'repeated_file_reads' in kinds
    dash, (text, tool) = page(home, 'waste', name), mcp(home, 'context_waste', agent)
    assert waste_of(dash['findings']) == waste_of(tool['findings']) == waste
    assert dash['tool_output'] == {'status': 'checked', 'not_checked': []} == tool['tool_output']
    assert 'not checked' not in text and 'no waste findings' not in text

    ids = [f['id'] for f in cli(capsys, 'optimise', *flags)['findings']]
    assert {i.split('-')[0] for i in ids} & {'R01', 'R02'}
    assert [f['id'] for f in page(home, 'optimise', name)['findings']] == ids[:5]
    assert [f['id'] for f in mcp(home, 'recommendations', agent)[1]['findings']] == ids[:5]
    assert page(home, 'tools', name)['tool_results'] == READS
    assert {r['kind'] for r in page(home, 'recommendations', name)['recommendations']} >= {'results_over_20k_tokens'}


def test_opencode_is_an_mcp_agent(world):
    home, _ = world
    out = mcpserver.call_tool(home, 'compare_agents', {})
    assert out['structuredContent']['agents']['opencode']['has_data']


def test_a_separate_home_never_reads_your_transcripts(world, tmp_path):
    """The transcripts exist, but this home never ingested Claude Code."""
    home = tmp_path / 'other'
    hermes(home)
    assert page(home, 'tools')['tool_results'] == READS
    assert mcp(home, 'context_waste', 'all')[1]['findings'] == mcp(home, 'context_waste', 'hermes')[1]['findings']
    big = next(f for f in page(home, 'waste')['findings'] if f['kind'] == 'results_over_20k_tokens')
    assert big['count'] == READS  # the Hermes results alone, none of the transcript's


def test_a_hermes_scope_leaves_other_agents_out(world):
    home, _ = world
    assert page(home, 'tools', 'default')['tool_results'] == READS


@pytest.mark.parametrize('agent', ['claude-code', 'codex', 'opencode', 'hermes'])
def test_unread_tool_output_is_not_checked_never_none(world, capsys, agent):
    home, dirs = world
    if agent == 'hermes':
        (home / 'state.db').unlink()
    else:
        shutil.rmtree(dirs['claude' if agent == 'claude-code' else agent])
    name = AGENTS[agent]
    unread = {'status': 'not_checked', 'not_checked': [name]}
    for route in ('waste', 'tools', 'recommendations', 'optimise'):
        assert page(home, route, name)['tool_output'] == unread, route
    text, data = mcp(home, 'context_waste', agent)
    assert data['tool_output'] == {'status': 'not_checked', 'not_checked': [agent]}
    assert 'not checked' in text and 'no waste findings' not in text
    assert 'not checked' in mcp(home, 'recommendations', agent)[0]
    flags = ('--home', str(home), '--source', 'all', '--profile', name)
    assert cli(capsys, 'waste', *flags)['tool_output'] == unread
    doc = cli(capsys, 'optimise', *flags)
    assert doc['coverage']['tool_output'] == unread and 'not checked' in doc['notes'][0]
    assert main(['profile', '--home', str(home), '--source', 'all', '--profile', name]) == 0
    assert 'REPEATED FILE READS: not checked' in capsys.readouterr().out


def budget_check(capsys, home, name, limit):
    code = main(['check', '--home', str(home), '--profile', name, '--max-waste-per-day', str(limit), '--strict', '--json'])
    return code, json.loads(capsys.readouterr().out)['rules'][0]


@pytest.mark.parametrize('agent', AGENTS)
def test_today_week_check_and_whatif_count_the_same_waste(world, capsys, agent):
    home, _ = world
    name = AGENTS[agent]
    flags = ('--home', str(home), '--profile', name)
    for command, days in (('today', '1'), ('week', '7')):
        waste = waste_of(cli(capsys, 'waste', *flags, '--source', 'all', '--days', days)['findings'])
        report = cli(capsys, command, *flags)
        assert waste_of(report['waste']) == waste and report['tool_output'] == {'status': 'checked', 'not_checked': []}
    total = sum(t for k, _, t in waste_of(cli(capsys, 'waste', *flags, '--source', 'all', '--days', '1')['findings'])
                if not k.startswith('unreferenced'))
    code, rule = budget_check(capsys, home, name, 1)
    assert (code, rule['status'], rule['observed']) == (1, 'breach', total)
    within = budget_check(capsys, home, name, total * 2)[1]  # an hour of record cannot confirm a day, but it was measured
    assert (within['state'], within['observed']) == ('insufficient_coverage', total)
    sim = cli(capsys, 'whatif', *flags)
    assert sim['tool_output']['status'] == 'checked'
    assert next(p for p in sim['policies'] if p['policy'] == 'clip results to 2K')['total'] != 0  # the results were there to clip


@pytest.mark.parametrize('agent', AGENTS)
def test_the_other_reports_say_not_checked(world, capsys, agent):
    home, dirs = world
    if agent == 'hermes':
        (home / 'state.db').unlink()
    else:
        shutil.rmtree(dirs['claude' if agent == 'claude-code' else agent])
    name = AGENTS[agent]
    flags = ('--home', str(home), '--profile', name)
    for command in ('today', 'week'):
        assert cli(capsys, command, *flags)['tool_output'] == {'status': 'not_checked', 'not_checked': [name]}
        assert main([command, *flags]) == 0
        text = capsys.readouterr().out
        assert 'waste:   not checked' in text and 'none found' not in text and 'tool re-read (est. tokens): not checked' in text
        assert 'FIRST: no waste finding in what was read' in text
    code, rule = budget_check(capsys, home, name, 10**9)
    assert (code, rule['status'], rule['observed']) == (4, 'unknown', None)
    assert (agent if agent != 'hermes' else 'state.db') in rule['reason']
    assert budget_check(capsys, home, name, 1)[1]['status'] == 'unknown'  # nothing was seen that could prove a breach
    assert main(['budgets', 'suggest', *flags, '--days', '3', '--json']) in (0, 3)
    detail = json.loads(capsys.readouterr().out)['rules']
    assert next(r for r in detail if r['key'] == 'max_waste_tokens_per_day')['periods_used'] == 0
    clip = next(p for p in cli(capsys, 'whatif', *flags)['policies'] if p['policy'] == 'clip results to 2K')
    assert clip['total'] is None and clip['by_profile'][name] is None
    assert main(['whatif', *flags]) == 0
    assert 'not checked' in capsys.readouterr().out


def test_the_other_reports_leave_your_transcripts_alone_in_a_separate_home(world, tmp_path, capsys):
    home = tmp_path / 'other'
    hermes(home)
    for command in ('today', 'week'):
        big = next(w for w in cli(capsys, command, '--home', str(home))['waste'] if w['kind'] == 'results_over_20k_tokens')
        assert big['count'] == READS
    total = sum(f['tokens'] for f in cli(capsys, 'waste', '--home', str(home))['findings'] if not f.get('heuristic'))
    assert budget_check(capsys, home, 'default', 1)[1]['observed'] == total
    with mock.patch.object(claudecode, 'load_tool_results', side_effect=AssertionError('read your transcripts')):
        for command in (['today'], ['week'], ['whatif'], ['check', '--max-waste-per-day', '1'], ['budgets', 'suggest']):
            assert main([*command, '--home', str(home)]) in (0, 1, 3)


def test_old_codex_and_opencode_history_is_not_parsed_for_a_short_window(world):
    _, dirs = world
    since = time.time() - 7200
    old = time.time() - 40 * 86400
    rollout = next(dirs['codex'].rglob('*.jsonl'))
    os.utime(rollout, (old, old))
    assert codex_reader.load_tool_results(dirs['codex'], {'codex-session'}, since) == ([], set())
    assert codex_reader.load_tool_results(dirs['codex'], {'codex-session'})[1] == {'codex-session'}  # no window: all of it
    with sqlite3.connect(dirs['opencode'] / 'opencode.db') as db:
        db.execute('UPDATE session_message SET time_created = ?', (int(old * 1000),))
    assert opencode_reader.load_tool_results(dirs['opencode'], {'ses_parity'}, since) == ([], set())


def test_an_old_parent_is_still_read_when_a_codex_fork_copies_it(world):
    """Skipping files by their time must not let a fork's copies of its parent's results be counted as its own."""
    _, dirs = world
    parent = next(dirs['codex'].rglob('*.jsonl'))
    lines = [json.loads(x) for x in parent.read_text(encoding='utf-8').splitlines()]
    old = time.time() - 40 * 86400
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(old))
    jsonl(parent, [dict(x, timestamp=stamp) for x in lines])
    os.utime(parent, (old, old))
    meta = {'timestamp': iso(0), 'type': 'session_meta', 'payload': {'id': 'fork-session', 'source': 'exec'}}
    jsonl(parent.with_name('rollout-y-fork-session.jsonl'), [meta, *lines])
    rows, read = codex_reader.load_tool_results(dirs['codex'], {'codex-session', 'fork-session'}, time.time() - 7200)
    assert rows == [] and read == {'codex-session', 'fork-session'}


@pytest.mark.parametrize('agent', AGENTS)
def test_waste_tools_profile_and_health_read_every_agent_without_source(world, capsys, agent):
    home, _ = world
    flags = ('--home', str(home), '--profile', AGENTS[agent])
    for command in ('waste', 'tools', 'profile'):
        assert cli(capsys, command, *flags) == cli(capsys, command, *flags, '--source', 'all'), command
    assert cli(capsys, 'waste', *flags)['tool_output']['status'] == 'checked'
    assert cli(capsys, 'tools', *flags)['tool_results'] == READS
    assert cli(capsys, 'profile', *flags)['waste']['tool_output']['status'] == 'checked'
    kinds = cli(capsys, 'health', *flags)['capabilities']
    assert kinds == cli(capsys, 'health', *flags, '--source', 'all')['capabilities']
    if agent != 'hermes':
        assert kinds != cli(capsys, 'health', *flags, '--source', 'hermes')['capabilities']


def test_the_defaults_leave_your_transcripts_alone_unless_named(world, tmp_path, capsys):
    """profile counts every agent's usage by default, and a separate home reads transcripts only when told where."""
    home, dirs = world
    assert set(cli(capsys, 'profile', '--home', str(home))['profiles']) == set(AGENTS.values())  # usage is not limited
    other = tmp_path / 'other'
    hermes(other)
    with mock.patch.object(claudecode, 'load_tool_results', side_effect=AssertionError('read your transcripts')):
        for command in ('waste', 'tools', 'profile', 'health'):
            cli(capsys, command, '--home', str(other))
    assert cli(capsys, 'tools', '--home', str(other))['tool_results'] == READS
    assert cli(capsys, 'tools', '--home', str(other), '--claude-dir', str(dirs['claude']))['tool_results'] == 2 * READS
