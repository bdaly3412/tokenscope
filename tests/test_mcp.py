"""`tokenscope mcp`: wire protocol, tools over a synthetic home, bad input, privacy. In-process and over real pipes."""
import io
import json
import subprocess
import sys
import time

import pytest

from tokenscope import mcpserver, sdk
from tokenscope.cli import main

BAD = ('invoice.py', '/home/demo', 'pytest -q', 'ruff check', 'src/')  # demo file paths and command lines


@pytest.fixture(scope='module')
def home(tmp_path_factory):
    h = tmp_path_factory.mktemp('mcp') / 'home'
    assert main(['demo', '--out', str(h), '--days', '3']) == 0
    now = time.time()
    for i in range(4):
        sdk.record(dict(agent='claude-code', event_id=f'c{i}', outcome='success', started_at=now - 600 * i, model='claude-x',
                        session_id='s1', input_tokens=10_000, output_tokens=200, cached_input_tokens=8000, cache_write_tokens=500), h)
        sdk.record(dict(agent='codex', event_id=f'x{i}', outcome='success', started_at=now - 600 * i, model='gpt-x',
                        session_id='s2', input_tokens=5000, output_tokens=100), h)
    return h


def talk(home, *msgs, raw=()):
    stdin = io.BytesIO(b''.join(json.dumps(m).encode() + b'\n' for m in msgs) + b''.join(raw))
    out = io.BytesIO()
    assert mcpserver.serve(stdin, out, home) == 0
    return [json.loads(line) for line in out.getvalue().splitlines()]


def rpc(id, method, **params):
    return dict(jsonrpc='2.0', id=id, method=method, params=params)


def call(home, name, **args):
    (r,) = talk(home, rpc(1, 'tools/call', name=name, arguments=args))
    return r['result']


def test_initialize_negotiates_version(home):
    for asked, want in (('2025-03-26', '2025-03-26'), ('2024-11-05', '2024-11-05'), ('2025-06-18', '2025-06-18'), ('1999-01-01', '2025-06-18')):
        (r,) = talk(home, rpc(1, 'initialize', protocolVersion=asked, capabilities={}))
        assert r['result']['protocolVersion'] == want
        assert r['result']['capabilities'] == {'tools': {}} and r['result']['serverInfo']['name'] == 'tokenscope'


def test_notification_gets_no_reply_and_ping(home):
    out = talk(home, dict(jsonrpc='2.0', method='notifications/initialized'), rpc(7, 'ping'))
    assert out == [{'jsonrpc': '2.0', 'id': 7, 'result': {}}]


def test_tools_list_schemas_and_annotations(home):
    (r,) = talk(home, rpc(1, 'tools/list'))
    tools = r['result']['tools']
    assert {t['name'] for t in tools} == {'usage_summary', 'expensive_sessions', 'context_waste', 'recommendations',
                                          'cache_efficiency', 'compare_agents'}
    for t in tools:
        assert t['description'].startswith('Use when')
        a = t['annotations']
        assert (a['readOnlyHint'], a['destructiveHint'], a['openWorldHint'], a['idempotentHint']) == (True, False, False, True)
        s = t['inputSchema']
        assert s['type'] == 'object' and s['additionalProperties'] is False
        assert (s['properties']['days']['minimum'], s['properties']['days']['maximum']) == (1, 90)
    props = {t['name']: t['inputSchema']['properties'] for t in tools}
    assert props['expensive_sessions']['limit']['maximum'] == 50
    assert props['usage_summary']['agent']['enum'] == ['all', 'hermes', 'claude-code', 'codex']
    assert 'agent' not in props['compare_agents']


@pytest.mark.parametrize('name', sorted(mcpserver.BY_NAME))
def test_every_tool_runs_and_is_private(home, name):
    res = call(home, name, days=3)
    assert res['isError'] is False
    text = res['content'][0]['text']
    blob = json.dumps(res['structuredContent'])
    assert text and len(blob) <= mcpserver.MAX_TEXT
    for bad in BAD:
        assert bad not in text and bad not in blob
    assert '$' not in text and 'usd' not in blob.lower()


def test_agent_scoping_and_unknowns(home):
    cc = call(home, 'usage_summary', days=3, agent='claude-code')['structuredContent']
    assert cc['totals']['calls'] == 4 and cc['by_model'][0]['model'] == 'claude-x'
    cmp = call(home, 'compare_agents', days=3)['structuredContent']['agents']
    assert cmp['hermes']['calls'] > 100 and cmp['claude-code']['calls'] == 4 and cmp['codex']['calls'] == 4
    assert cmp['hermes']['latency_available'] and not cmp['codex']['latency_available']
    assert cmp['codex']['cache_read_share'] is None  # unknown, not 0
    assert cmp['codex']['unknown_rows']['cached_input_tokens'] == 4
    s = call(home, 'expensive_sessions', days=3, limit=2)['structuredContent']['sessions']
    assert len(s) == 2 and s[0]['weighted'] >= s[1]['weighted'] and set(s[0]) >= {'session', 'agent', 'model', 'calls'}
    assert call(home, 'context_waste', days=3, agent='codex')['structuredContent']['context'] is None


def test_empty_home_is_unknown_not_error(tmp_path):
    res = call(tmp_path, 'compare_agents')
    assert res['isError'] is False
    assert res['structuredContent']['agents']['codex']['weighted'] is None


@pytest.mark.parametrize('args', [dict(days=0), dict(days=91), dict(days='7'), dict(days=True), dict(agent='nobody'),
                                  dict(bogus=1), dict(limit=1)])
def test_bad_params_are_tool_errors(home, args):
    res = call(home, 'usage_summary', **args)
    assert res['isError'] is True and res['content'][0]['text'].startswith('Invalid arguments')
    assert 'nobody' not in res['content'][0]['text']  # values are never echoed
    assert 'structuredContent' not in res


def test_limit_bounds(home):
    assert call(home, 'expensive_sessions', limit=51)['isError'] is True
    assert call(home, 'expensive_sessions', limit=50)['isError'] is False


def test_protocol_errors(home):
    unknown_tool, unknown_method, not_obj = talk(home, rpc(1, 'tools/call', name='rm_rf'), rpc(2, 'resources/list'), raw=[b'[1]\n'])
    assert unknown_tool['error']['code'] == -32602
    assert unknown_method['error']['code'] == -32601
    assert not_obj['error']['code'] == -32600


def test_malformed_and_oversize_lines_keep_server_running(home):
    big = b'{"jsonrpc":"2.0","id":9,"method":"ping","x":"' + b'a' * (mcpserver.MAX_LINE + 10) + b'"}\n'
    out = talk(home, raw=[b'{not json\n', b'\xff\xfe\n', big, json.dumps(rpc(2, 'ping')).encode() + b'\n'])
    assert [r.get('error', {}).get('code') for r in out] == [-32700, -32700, -32600, None]
    assert out[-1] == {'jsonrpc': '2.0', 'id': 2, 'result': {}}


def test_ledger_failure_gives_fixed_error(home, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('SECRET-PATH C:/Users/x')
    monkeypatch.setitem(mcpserver.RUN, 'usage_summary', boom)
    res = call(home, 'usage_summary')
    assert res['isError'] is True and res['content'][0]['text'] == mcpserver.ERR_READ


def test_subprocess_session_stdout_is_only_jsonrpc_and_eof_exits(home):
    msgs = [rpc(1, 'initialize', protocolVersion='2025-06-18', capabilities={}), dict(jsonrpc='2.0', method='notifications/initialized'),
            rpc(2, 'tools/list'), rpc(3, 'tools/call', name='compare_agents', arguments=dict(days=3))]
    p = subprocess.run([sys.executable, '-m', 'tokenscope.cli', 'mcp', '--home', str(home)], capture_output=True, timeout=120,
                       input=b''.join(json.dumps(m).encode() + b'\n' for m in msgs) + b'garbage\n')
    assert p.returncode == 0
    lines = p.stdout.splitlines()
    assert len(lines) == 4
    parsed = [json.loads(line) for line in lines]  # every stdout line is JSON-RPC
    assert all(r['jsonrpc'] == '2.0' for r in parsed) and parsed[-1]['error']['code'] == -32700
    assert parsed[1]['result']['tools'] and 'agents' in parsed[2]['result']['structuredContent']
