"""Opt-in: real installed DirectSDK adapter + relay under Hermes; only `claude` and the upstream are synthetic.

Needs TOKENSCOPE_HERMES_SOURCE, TOKENSCOPE_HERMES_PYTHON and the installed plugin directory
(TOKENSCOPE_DIRECTSDK_PLUGIN, default %LOCALAPPDATA%/hermes/plugins/<name>). The plugin is copied into a
disposable HERMES_HOME; the installed checkout is never written. See docs/directsdk-route.md.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import threading
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = 'claude-subscription-directsdk-experimental'
TOOL = 'counter_fixture_tool'
PROMPT = 'TOKENSCOPE_DIRECTSDK_FIXTURE_PROMPT'

# Scripted wire truth (independent of any code under test): (uncached input, cache read, 5m write, 1h write, output).
SUCCESS = (11, 70, 10, 20, 9)
TOOL_1, TOOL_2 = (5, 40, 7, 5, 6), (8, 52, 0, 0, 4)
AFTER_RETRY = (13, 21, 17, 0, 5)
REQ = {'ok': 'req_FIXTUREok', 'tool1': 'req_FIXTUREtool1', 'tool2': 'req_FIXTUREtool2',
       '429': 'req_FIXTURE429', '503': 'req_FIXTURE503', 'retry-ok': 'req_FIXTUREretryok', '400': 'req_FIXTURE400'}

# Stands in for Claude Code: replays history acks, POSTs to the adapter's relay, echoes the SSE as stream-json.
SYNTHETIC_CLAUDE = r'''
import http.client, json, os, sys
from pathlib import Path
from urllib.parse import urlsplit

argv = sys.argv[1:]
arg = lambda name: argv[argv.index(name) + 1]
out = lambda event: (sys.stdout.write(json.dumps(event) + '\n'), sys.stdout.flush())
frames = []
for line in sys.stdin:
    if not line.strip():
        continue
    frames.append(json.loads(line))
    if frames[-1].get('shouldQuery') is False:
        out({'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 0, 'usage': {}})
body = json.loads(json.loads(Path(arg('--settings')).read_text())['env']['CLAUDE_CODE_EXTRA_BODY'])
body.update(model=arg('--model'), stream=True, max_tokens=body.get('max_tokens', 1024),
            system=[{'type': 'text', 'text': Path(arg('--system-prompt-file')).read_text(encoding='utf-8')}],
            messages=[f['message'] for f in frames])
url = urlsplit(os.environ['ANTHROPIC_BASE_URL'])
conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
conn.request('POST', url.path + '/v1/messages', json.dumps(body),
             {'Content-Type': 'application/json', 'Authorization': 'Bearer synthetic-fixture-token'})
reply = conn.getresponse()
keep = ('CLAUDE_CONFIG_DIR', 'HOME', 'USERPROFILE', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY',
        'CLAUDE_CODE_MAX_RETRIES', 'CLAUDE_CODE_ENTRYPOINT')
with open(Path(__file__).with_name('calls.jsonl'), 'a') as log:
    log.write(json.dumps({'argv': argv, 'frames': len(frames), 'status': reply.status,
                          'env': {k: os.environ.get(k) for k in keep}}) + '\n')
if reply.status != 200:
    reply.read()
    out({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'num_turns': 1})
    sys.exit(1)
message, tool_use, buffer = {'role': 'assistant', 'content': []}, False, b''
while chunk := reply.read1(65536):
    buffer += chunk
    while b'\n\n' in buffer:
        frame, buffer = buffer.split(b'\n\n', 1)
        for text in frame.decode().splitlines():
            if text.startswith('data:'):
                event = json.loads(text[5:])
                out({'type': 'stream_event', 'event': event})
                tool_use = tool_use or event.get('content_block', {}).get('type') == 'tool_use'
out({'type': 'assistant', 'message': message})
out({'type': 'result', 'subtype': 'error_max_turns' if tool_use else 'success', 'is_error': False, 'num_turns': 1})
sys.exit(1 if tool_use else 0)
'''


def _sse(message_id, usage, *, text=None, tool=None):
    fresh, read, w5, w1, output = usage
    start = {'id': message_id, 'type': 'message', 'role': 'assistant', 'model': 'claude-sonnet-5-5', 'content': [],
             'stop_reason': None, 'stop_sequence': None,
             'usage': {'input_tokens': fresh, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': w5 + w1,
                       'cache_creation': {'ephemeral_5m_input_tokens': w5, 'ephemeral_1h_input_tokens': w1},
                       'output_tokens': 1}}
    block, delta = (({'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': text}) if tool is None else
                    ({'type': 'tool_use', 'id': 'toolu_fixture1', 'name': 'mcp__hermes__' + TOOL, 'input': {}},
                     {'type': 'input_json_delta', 'partial_json': '{}'}))
    events = [{'type': 'message_start', 'message': start},
              {'type': 'content_block_start', 'index': 0, 'content_block': block},
              {'type': 'content_block_delta', 'index': 0, 'delta': delta},
              {'type': 'content_block_stop', 'index': 0},
              {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn' if tool is None else 'tool_use',
                                                  'stop_sequence': None}, 'usage': {'output_tokens': output}},
              {'type': 'message_stop'}]
    return ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()


def _scripts():
    error = lambda kind: json.dumps({'type': 'error', 'error': {'type': kind, 'message': 'synthetic ' + kind}}).encode()
    return {
        'success': [(200, REQ['ok'], _sse('msg_fix_ok', SUCCESS, text='directsdk-ok'))],
        'tool': [(200, REQ['tool1'], _sse('msg_fix_t1', TOOL_1, tool=True)),
                 (200, REQ['tool2'], _sse('msg_fix_t2', TOOL_2, text='directsdk-ok'))],
        'retry': [(429, REQ['429'], error('rate_limit_error')),
                  (200, REQ['retry-ok'], _sse('msg_fix_r', AFTER_RETRY, text='directsdk-ok'))],
        'unmask': [(503, REQ['503'], error('overloaded_error')),
                   (200, REQ['retry-ok'], _sse('msg_fix_u', AFTER_RETRY, text='directsdk-ok'))],
        'terminal': [(400, REQ['400'], error('invalid_request_error'))],
    }


def _upstream(script):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append((self.path, body))
            status, request_id, payload = script[min(len(seen), len(script)) - 1]
            self.send_response(status)
            self.send_header('Content-Type', 'text/event-stream' if status == 200 else 'application/json')
            self.send_header('request-id', request_id)
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    return server, seen


def _run_case(tmp_path, case, script):
    plugin = Path(os.environ.get('TOKENSCOPE_DIRECTSDK_PLUGIN') or
                  Path(os.environ['LOCALAPPDATA']) / 'hermes' / 'plugins' / NAME)
    root, home, bin_dir = tmp_path / case, tmp_path / case / 'profile', tmp_path / case / 'bin'
    for target in (bin_dir, home / 'plugins'):
        target.mkdir(parents=True)
    ignore = shutil.ignore_patterns('__pycache__', '.git', 'tests', 'evals')
    shutil.copytree(plugin, home / 'plugins' / NAME, ignore=ignore)
    (home / 'plugins' / 'tokenscope').mkdir(parents=True, exist_ok=True)
    for entry in ('__init__.py', 'plugin.yaml'):  # the repo root is the Hermes plugin
        shutil.copy2(ROOT / entry, (home / 'plugins' / 'tokenscope') / entry)
    shutil.copytree(ROOT / 'tokenscope', home / 'plugins' / 'tokenscope' / 'tokenscope', ignore=ignore)
    (bin_dir / 'claude_synth.py').write_text(SYNTHETIC_CLAUDE, encoding='utf-8')
    claude = bin_dir / 'claude.cmd'
    claude.write_text(f'@echo off\r\n"{os.environ["TOKENSCOPE_HERMES_PYTHON"]}" -I -B "{bin_dir / "claude_synth.py"}" %*\r\n')
    server, seen = _upstream(script)
    try:
        (home / 'config.yaml').write_text(textwrap.dedent(f'''\
            plugins:
              enabled: [tokenscope]
              entries:
                {NAME}:
                  settings:
                    upstream_url: http://127.0.0.1:{server.server_port}
            model:
              provider: {NAME}
              default: claude-sonnet-5-5
            auxiliary:
              title_generation:
                enabled: false
            '''), encoding='utf-8')
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE') if k in os.environ}
        env.update({k: str(root) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR',
                                           'HERMES_MANAGED_DIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME')})
        env.update(HERMES_HOME=str(home), CLAUDE_CONFIG_DIR=str(root / 'claude-config'),
                   CLAUDE_SUBSCRIPTION_DIRECTSDK_COMMAND=str(claude))
        real_claude = Path(os.path.expanduser('~')) / '.claude'  # a name to refuse, never opened here
        result = subprocess.run([os.environ['TOKENSCOPE_HERMES_PYTHON'], '-B', '-I', __file__,
                                 os.environ['TOKENSCOPE_HERMES_SOURCE'], case, str(claude), str(real_claude)],
                                env=env, cwd=root, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=150)
    finally:
        server.shutdown()
    assert result.returncode == 0, result.stdout + result.stderr
    lines = {line.split(' ', 1)[0]: json.loads(line.split(' ', 1)[1]) for line in result.stdout.splitlines()
             if line.startswith(('FIXTURE_RESULT ', 'HOOKS ', 'SPAWNS '))}
    calls = [json.loads(line) for line in (bin_dir / 'calls.jsonl').read_text().splitlines()]
    ledger = home / 'tokenscope' / 'ledger.sqlite3'
    with (closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as led,
          closing(sqlite3.connect((home / 'state.db').as_uri() + '?mode=ro', uri=True)) as state):
        session = lines['FIXTURE_RESULT']['session_id']
        sessions = state.execute('SELECT api_call_count, input_tokens, output_tokens, cache_read_tokens, '
                                 'cache_write_tokens FROM sessions WHERE id=?', (session,)).fetchone()
        rows = led.execute('SELECT outcome, request_id, status_code, retry_count, error_type, input_tokens, '
                           'output_tokens, cached_input_tokens, cache_write_tokens, reasoning_tokens, provider, '
                           'api_mode FROM requests ORDER BY started_at, ended_at').fetchall()
    # Print what reached each store; docs/directsdk-route.md quotes this output.
    print(f'{case}: upstream_http={len(seen)} synthetic_claude_spawns={len(calls)} state.db={sessions} ledger={rows}')
    for hook in lines['HOOKS']:
        print(f'  {case} hook: {hook}')
    return dict(result=lines['FIXTURE_RESULT'], hooks=lines['HOOKS'], spawns=lines['SPAWNS'], calls=calls,
                seen=seen, state=sessions, rows=rows, ledger_bytes=ledger.read_bytes())


def _check_isolation(out, expected_calls):
    assert len(out['calls']) == len(out['spawns']) == expected_calls
    for call, spawn in zip(out['calls'], out['spawns']):
        env = call['env']
        assert '--no-session-persistence' in call['argv'] and call['argv'][call['argv'].index('--max-turns') + 1] == '1'
        assert env['ANTHROPIC_BASE_URL'].startswith('http://127.0.0.1:') and '/admit/' in env['ANTHROPIC_BASE_URL']
        assert env['ANTHROPIC_API_KEY'] is None and env['CLAUDE_CODE_MAX_RETRIES'] == '0'
        assert env['CLAUDE_CODE_ENTRYPOINT'] == 'hermes-agent'
        assert '.claude' not in env['HOME'] + env['USERPROFILE'] and Path(env['CLAUDE_CONFIG_DIR']).name == 'claude-config'
        assert spawn['argv0'].endswith('claude.cmd')
    assert b'req_FIXTURE' not in out['ledger_bytes'], 'wire request ids in ledger'


def _tokens(usage):
    fresh, read, w5, w1, output = usage
    return fresh, output, read, w5 + w1


def _ledger(usage):  # TokenScope stores the inclusive prompt total, cache read and cache write.
    fresh, output, read, write = _tokens(usage)
    return fresh + read + write, output, read, write


def _gate():
    import pytest

    if not all(os.environ.get(k) for k in ('TOKENSCOPE_HERMES_SOURCE', 'TOKENSCOPE_HERMES_PYTHON')):
        pytest.skip('set TOKENSCOPE_HERMES_SOURCE and TOKENSCOPE_HERMES_PYTHON for the DirectSDK route replay')
    plugin = os.environ.get('TOKENSCOPE_DIRECTSDK_PLUGIN') or str(
        Path(os.environ.get('LOCALAPPDATA', '')) / 'hermes' / 'plugins' / NAME)
    if not Path(plugin).is_dir():
        pytest.skip('installed DirectSDK plugin directory not found')
    if os.name != 'nt':
        pytest.skip('synthetic claude is a .cmd shim')


def test_directsdk_success_and_tool_turn(tmp_path):
    _gate()
    scripts = _scripts()
    ok = _run_case(tmp_path, 'success', scripts['success'])
    _check_isolation(ok, 1)
    assert len(ok['seen']) == 1 and ok['seen'][0][1]['model'].startswith('claude-sonnet-5-5')
    assert ok['result']['final_response'] == 'directsdk-ok'
    assert ok['state'] == (1, *_tokens(SUCCESS))
    (row,) = ok['rows']
    assert row[0] == 'success' and row[2:5] == (None, None, None) and row[5:9] == _ledger(SUCCESS) and row[9] == 0
    assert row[10:] == (NAME, 'chat_completions') and row[1] not in REQ.values()

    tool = _run_case(tmp_path, 'tool', scripts['tool'])
    _check_isolation(tool, 2)
    assert [len(c['argv']) for c in tool['calls']] == [len(tool['calls'][0]['argv'])] * 2
    assert tool['result']['final_response'] == 'directsdk-ok' and len(tool['seen']) == 2
    assert tool['seen'][1][1]['messages'][-1]['content'][0]['type'] == 'tool_result'
    assert tool['state'][0] == 2
    assert tool['state'][1:] == tuple(map(sum, zip(_tokens(TOOL_1), _tokens(TOOL_2))))
    assert [r[5:9] for r in tool['rows']] == [_ledger(TOOL_1), _ledger(TOOL_2)]
    assert len({r[1] for r in tool['rows']}) == 2


def test_directsdk_upstream_failures(tmp_path):
    _gate()
    scripts = _scripts()
    retry = _run_case(tmp_path, 'retry', scripts['retry'])
    _check_isolation(retry, 2)
    assert len(retry['seen']) == 2 and retry['result']['final_response'] == 'directsdk-ok'
    failed, ok = retry['rows']
    assert (failed[0], failed[2], failed[3], failed[4]) == ('failed', 429, 0, 'ClaudeAPIError')
    assert failed[5:9] == (None,) * 4 and ok[0] == 'success' and ok[5:9] == _ledger(AFTER_RETRY)
    assert failed[1] == ok[1] and failed[1] not in REQ.values()  # Hermes' logical id, not req_FIXTURE429
    assert retry['state'] == (1, *_tokens(AFTER_RETRY))  # the failed attempt is not an api call in state.db

    # A streamed 5xx is re-issued once non-streaming inside Hermes (chat_completion_helpers.py:3577), so the
    # second upstream request never passes api_request_error: it is absent from the ledger.
    unmask = _run_case(tmp_path, 'unmask', scripts['unmask'])
    _check_isolation(unmask, 2)
    assert len(unmask['seen']) == 2 and [r[0] for r in unmask['rows']] == ['success']
    assert not [h for h in unmask['hooks'] if h['hook'] == 'api_request_error']
    assert unmask['state'] == (1, *_tokens(AFTER_RETRY))

    terminal = _run_case(tmp_path, 'terminal', scripts['terminal'])
    _check_isolation(terminal, 1)
    assert len(terminal['seen']) == 1 and terminal['result']['failed']
    (row,) = terminal['rows']
    assert (row[0], row[2], row[4], row[5:9]) == ('failed', 400, 'ClaudeAPIError', (None,) * 4)
    assert terminal['state'][0] == 0 and terminal['state'][1:] == (0, 0, 0, 0)


# ---- child process: runs under the installed interpreter with the audit guard ----

def _guard(root, claude, forbidden):
    from types import ModuleType

    spawns = []
    bootstrap = ModuleType('hermes_bootstrap')
    bootstrap.__dict__['_happy_eyeballs_create_connection'] = (
        lambda address, timeout, *, source_address, socket_options:
        __import__('socket').create_connection(address, timeout, source_address=source_address))
    sys.modules['hermes_bootstrap'] = bootstrap
    loopback = ('127.0.0.1', '::1')
    forbidden = str(forbidden).lower()

    def audit(event, args):
        if event == 'subprocess.Popen':
            line = args[1] if isinstance(args[1], str) else subprocess.list2cmdline(args[1])  # Windows hands a string
            if os.path.normcase(line).lstrip('"').startswith(os.path.normcase(claude)):  # only the synthetic claude
                spawns.append({'argv0': claude, 'cwd': str(args[2])})
                return
            raise PermissionError(f'only the synthetic claude may be spawned, saw {str(args[1])[:400]!r}')
        if event in ('os.system', 'os.startfile', 'os.exec', 'os.posix_spawn'):
            raise PermissionError('integration cannot spawn external processes')
        if event in ('socket.sendto', 'socket.gethostbyname', 'socket.gethostbyaddr'):
            raise PermissionError('integration cannot send datagrams or resolve external hosts')
        if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo'):
            address = args[0] if event == 'socket.getaddrinfo' else args[1]
            if (address[0] if isinstance(address, tuple) else address) not in loopback:
                raise PermissionError(f'integration only permits loopback sockets, saw {address!r}')
        if event in ('open', 'os.listdir', 'os.scandir') and isinstance(args[0], (str, bytes)):
            raw = os.fsdecode(args[0])
            path = Path(raw).resolve()
            if str(path).lower().startswith(forbidden) or '.claude' in {p.lower() for p in path.parts}:
                raise PermissionError('the real Claude config directory is off limits')
            if event != 'open' or path.is_relative_to(root):
                return
            if (path.name.lower().startswith('.env')
                    or path.name.lower() in ('auth.json', 'nous_auth.json', 'credentials.json')):
                raise PermissionError(f'integration may only open credential paths inside its scratch profile: {path}')
            if raw != os.devnull and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
                raise PermissionError('integration can only write inside scratch')
        if event == 'sqlite3.connect' and not Path(args[0]).resolve().is_relative_to(root):
            raise PermissionError('integration can only open databases inside scratch')
    denied = open(root / 'denied.log', 'a', buffering=1)  # opened before the hook, so the hook can record a refusal

    def audited(event, args):
        try:
            audit(event, args)
        except PermissionError as error:
            denied.write(f'{event}: {error}\n')
            raise
    sys.addaudithook(audited)
    return spawns


def _child(source, case, claude, forbidden):
    import faulthandler

    faulthandler.dump_traceback_later(int(os.environ.get('TS_DEBUG_DUMP', '110')), exit=True)  # a hang names its frame
    root = Path(os.environ['HERMES_HOME']).parent
    spawns = _guard(root, claude, forbidden)
    sys.path.insert(0, source)
    from hermes_cli import lifecycle
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from hermes_state import SessionDB
    from run_agent import AIAgent
    from tools.registry import registry

    discover_plugins()
    hooks, invoke = [], lifecycle.invoke_hook

    def spy(name, **kwargs):  # what Hermes hands every subscriber, before TokenScope projects it
        if name in ('post_api_request', 'api_request_error'):
            hooks.append({'hook': name, **{k: kwargs.get(k) for k in (
                'api_request_id', 'api_call_count', 'status_code', 'retry_count', 'max_retries', 'retryable',
                'reason', 'provider', 'api_mode', 'usage', 'finish_reason')}, 'error': kwargs.get('error')})
        return invoke(name, **kwargs)
    lifecycle.invoke_hook = spy
    registry.register(name=TOOL, toolset='counter_fixture', handler=lambda _a, **_k: '{"result":"fixture-tool-ok"}',
                      schema={'name': TOOL, 'description': 'Local integration fixture.',
                              'parameters': {'type': 'object', 'properties': {}}})
    runtime = resolve_runtime_provider(requested=NAME)
    assert runtime['provider'] == NAME and runtime['command'] == claude, runtime
    session_id = f'fixture-directsdk-{case}'
    with closing(SessionDB(root / 'profile' / 'state.db')) as state:
        agent = AIAgent(base_url=runtime['base_url'], api_key=runtime['api_key'], provider=NAME,
                        requested_provider=NAME, api_mode=runtime['api_mode'], acp_command=runtime['command'],
                        acp_args=runtime['args'], model='claude-sonnet-5-5', platform='cli', max_iterations=3,
                        skip_background_review=True, skip_memory=True, skip_context_files=True, quiet_mode=True,
                        enabled_toolsets=['counter_fixture'] if case == 'tool' else [], cwd=str(root),
                        session_db=state, session_id=session_id)
        try:
            result = agent.run_conversation(PROMPT, system_message='Deterministic fixture only.')
            state.end_session(session_id, 'fixture_complete')
        finally:
            agent.close()
    print('FIXTURE_RESULT ' + json.dumps({'session_id': session_id, 'final_response': result.get('final_response'),
                                          'failed': bool(result.get('failed')), 'api_calls': result.get('api_calls')},
                                         default=str))
    print('HOOKS ' + json.dumps(hooks, default=str))
    print('SPAWNS ' + json.dumps(spawns))
    assert get_plugin_manager().unload('tokenscope')


if __name__ == '__main__':
    _child(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
