"""Opt-in integration against installed Hermes; child imports no test dependencies."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = 'TOKENSCOPE_PRIVATE_FIXTURE_TEXT'


def _exercise(tmp_path, variant, port=0):
    import pytest

    if not all(os.environ.get(k) for k in ('TOKENSCOPE_HERMES_SOURCE', 'TOKENSCOPE_HERMES_PYTHON')):
        pytest.skip('set TOKENSCOPE_HERMES_SOURCE and TOKENSCOPE_HERMES_PYTHON for installed Hermes integration')
    return _launch(tmp_path, variant, port)[0]


def _isolated_env(tmp_path, home):
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE') if k in os.environ}
    env.update({k: str(tmp_path) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR')})
    env.update(HERMES_HOME=str(home), HERMES_MANAGED_DIR=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path),
               XDG_CACHE_HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path))
    return env


def _launch(tmp_path, variant, port):
    enabled = variant != 'replay-off'
    home = tmp_path / 'profile'
    plugin = home / 'plugins' / 'tokenscope'
    shutil.copytree(ROOT / 'plugins' / 'hermes', plugin, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'tokenscope', plugin / 'tokenscope', ignore=shutil.ignore_patterns('__pycache__'))
    config = f'plugins:\n  enabled: {"[tokenscope]" if enabled else "[]"}\n'
    if port:
        config += (f'model:\n  provider: custom\n  default: fixture-model\n  base_url: http://127.0.0.1:{port}/v1\n'
                   '  context_length: 65536\n  streaming: false\n')
    (home / 'config.yaml').write_text(config, encoding='utf-8')
    env = _isolated_env(tmp_path, home)
    if variant == 'replay-on':
        env['TOKENSCOPE_CONTEXT_FIXTURE_PORT'] = str(port)
    result = subprocess.run([os.environ['TOKENSCOPE_HERMES_PYTHON'], '-B', '-I', __file__,
                             os.environ['TOKENSCOPE_HERMES_SOURCE'], variant, str(port)], env=env,
                            cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert PRIVATE not in result.stderr + result.stdout
    assert 'Exception in thread tokenscope-writer' not in result.stderr, result.stderr
    db = home / 'tokenscope' / 'ledger.sqlite3'
    assert db.is_file() == enabled
    if enabled:
        assert PRIVATE.encode() not in db.read_bytes()
    if port:
        timing, = [line for line in result.stdout.splitlines() if line.startswith('FIXTURE_TIMING ')]
        return db, json.loads(timing.removeprefix('FIXTURE_TIMING '))
    return db, None


def test_installed_hermes_dispatches_synthetic_payloads(tmp_path):
    from tokenscope.core import inspect_task, summary

    db = _exercise(tmp_path, 'synthetic')
    data = summary(db)
    assert (data['requests'], data['input_tokens'], data['output_tokens'], data['cached_input_tokens']) == (4, 30, 9, 13)
    assert data['coverage']['auxiliary'] == 2
    assert data['coverage']['failed'] == 2
    assert data['coverage']['without_usage'] == 2
    assert len(inspect_task(db, None)) == 2


def test_installed_hermes_matches_replayed_user_slot_on_wire(tmp_path, capsys):
    from tokenscope.cli import main

    with _loopback() as (port, requests):
        db = _exercise(tmp_path, 'replay-on', port)
    assert len(requests) == 2
    first_users = [next((i, m['content']) for i, m in enumerate(r[3]) if m['role'] == 'user')
                   for r in requests]
    assert first_users == [(1, PRIVATE), (1, PRIVATE)]
    assert main(['--db', str(db), 'context', 'inspect']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'captured'
    assert [r['message_index'] for r in report['requests']] == [i for i, _ in first_users]
    assert [r['fixture_usage'] for r in report['requests']] == [
        dict(prompt_tokens=21, output_tokens=8, cache_read_tokens=7, reasoning_tokens=3)] * 2
    assert [r['slot_observation'] for r in report['requests']] == ['first_observed', 'same_slot_replay']
    assert [r['unexplained_prompt_gap_diagnostic'] for r in report['requests']] == [13, 13]
    component, = report['analysis']['components']
    assert component['requests_present'] == 2
    assert component['repeated_estimate'] == (len(PRIVATE) + 3) // 4
    assert component['forecast_token_exposures'] is None
    assert PRIVATE.encode() not in db.with_name('context-fixture.json').read_bytes()


@contextmanager
def _loopback():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    requests = []

    class Fixture(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.headers.get('Authorization') != 'Bearer fixture-dummy-key':
                self.send_error(400)
                return
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.command, self.path, data['model'], data['messages']))
            body = json.dumps({'id': 'local-completion', 'object': 'chat.completion', 'created': 1,
                               'model': 'fixture-model', 'choices': [{'index': 0, 'finish_reason': 'stop',
                               'message': {'role': 'assistant', 'content': 'fixture-ok'}}],
                               'usage': {'prompt_tokens': 21, 'completion_tokens': 8, 'total_tokens': 29,
                                         'prompt_tokens_details': {'cached_tokens': 7},
                                         'completion_tokens_details': {'reasoning_tokens': 3}}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            worker.join()


def test_installed_hermes_agent_uses_loopback_fixture_only(tmp_path):
    from tokenscope.core import summary

    with _loopback() as (port, requests):
        db = _exercise(tmp_path, 'loopback', port)
    assert [r[:3] for r in requests] == [('POST', '/v1/chat/completions', 'fixture-model')]
    assert not db.with_name('context-fixture.json').exists()
    data = summary(db)
    assert (data['requests'], data['input_tokens'], data['output_tokens'], data['cached_input_tokens'],
            data['reasoning_tokens']) == (1, 21, 8, 7, 3)


def _guard(root, port, *, allow_spawn=None):
    # Launch machinery can provision runtimes or recover a source update. The caller
    # already supplied an installed interpreter; exercise the agent, not its updater.
    bootstrap = ModuleType('hermes_bootstrap')
    bootstrap.__dict__['_happy_eyeballs_create_connection'] = (
        lambda address, timeout, *, source_address, socket_options:
        socket.create_connection(address, timeout, source_address=source_address)
    )
    sys.modules['hermes_bootstrap'] = bootstrap

    # Windows implements asyncio's internal socketpair via its own loopback listener.
    socketpair = socket.socketpair
    local = threading.local()

    def internal_pair(*args, **kwargs):
        local.pairing = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            local.pairing = False

    socket.socketpair = internal_pair

    def audit(event, args):
        if event == 'subprocess.Popen' and allow_spawn is not None and allow_spawn(*args):
            return
        if event in ('subprocess.Popen', 'os.system', 'os.startfile', 'os.exec', 'os.posix_spawn'):
            raise PermissionError('integration cannot spawn external processes')
        if event in ('socket.sendto', 'socket.gethostbyname', 'socket.gethostbyaddr'):
            raise PermissionError('integration cannot send datagrams or resolve external hosts')
        if event in ('socket.connect', 'socket.getaddrinfo'):
            address = args[1] if event == 'socket.connect' else args[:2]
            internal = (getattr(local, 'pairing', False) and isinstance(address, tuple)
                        and address[0] in ('127.0.0.1', '::1'))
            if not internal and (not port or address != ('127.0.0.1', port)):
                raise PermissionError('integration only permits its loopback fixture')
        if event == 'open' and isinstance(args[0], (str, bytes)):
            raw_path = os.fsdecode(args[0])
            path = Path(raw_path).resolve()
            if path.is_relative_to(root):
                return
            if (path.name.lower().startswith('.env')
                    or path.name.lower() in ('auth.json', 'nous_auth.json', 'credentials.json')):
                raise PermissionError('integration may only open credential paths inside its scratch profile')
            if raw_path != os.devnull and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
                raise PermissionError('integration can only write inside scratch')
        if event == 'sqlite3.connect' and not Path(args[0]).resolve().is_relative_to(root):
            raise PermissionError('integration can only open databases inside scratch')
    sys.addaudithook(audit)


def _child(source, variant, port, *, selected_home=None):
    if selected_home is None:
        root = Path(os.environ['HERMES_HOME']).parent
        _guard(root, port)
        sys.path.insert(0, source)
        selected_home = root / 'profile'
    else:
        # Named-profile runner installed the guard before importing the real CLI.
        root = selected_home.parents[2]
    from hermes_cli import lifecycle
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from hermes_constants import get_hermes_home

    assert get_hermes_home() == selected_home
    discover_plugins()
    enabled = variant != 'replay-off'
    for hook in ('post_api_request', 'api_request_error', 'post_auxiliary_call'):
        assert bool(lifecycle.has_hook(hook)) == enabled, hook
    assert bool(lifecycle.has_hook('pre_api_request')) == (variant == 'replay-on')
    if variant == 'synthetic':
        common = dict(api_request_id='turn:api:1', session_id='synthetic-session', task_id='task',
                      turn_id='turn', provider='openai-codex', api_mode='codex_responses', started_at=1.0)
        usage = dict(input_tokens=10, prompt_tokens=21, output_tokens=6, cache_read_tokens=9,
                     cache_write_tokens=2, reasoning_tokens=4)
        for _ in range(2):
            lifecycle.invoke_hook('post_api_request', **common, usage=usage, response={'content': PRIVATE})
            lifecycle.invoke_hook('api_request_error', **common, ended_at=2.0, retry_count=0, status_code=429,
                                  error={'type': 'RateLimitError', 'message': PRIVATE}, request={'body': PRIVATE})
        aux = dict(api_request_id='aux:1', provider='anthropic', api_mode='anthropic_messages', aux_task='title')
        lifecycle.invoke_hook('post_auxiliary_call', **aux, started_at=1.0, retry_count=0,
                              error=PRIVATE, error_type='TimeoutError')
        lifecycle.invoke_hook('post_auxiliary_call', **aux, started_at=2.0, retry_count=1,
                              usage=dict(prompt_tokens=9, input_tokens=4, cache_read_tokens=4,
                                         cache_write_tokens=1, output_tokens=3, reasoning_tokens=0))
    else:
        from run_agent import AIAgent

        url = f'http://127.0.0.1:{port}/v1'
        agent = AIAgent(base_url=url, api_key='fixture-dummy-key', provider='custom', requested_provider='custom',
                        api_mode='chat_completions', model='fixture-model', platform='cli', max_iterations=1,
                        skip_background_review=True, skip_memory=True, skip_context_files=True, quiet_mode=True,
                        enabled_toolsets=[], cwd=str(root))
        try:
            outputs = []
            start = time.perf_counter_ns()
            result = agent.run_conversation(PRIVATE, system_message='Deterministic fixture only.')
            outputs.append(result['final_response'])
            if variant.startswith('replay-'):
                result = agent.run_conversation('Second deterministic fixture turn.',
                                                system_message='Deterministic fixture only.',
                                                conversation_history=result['messages'])
                outputs.append(result['final_response'])
            elapsed = time.perf_counter_ns() - start
            assert outputs == ['fixture-ok'] * (2 if variant.startswith('replay-') else 1)
            print('FIXTURE_TIMING ' + json.dumps(dict(elapsed_ns=elapsed, outputs=outputs)))
        finally:
            agent.close()
    if enabled:
        assert get_plugin_manager().unload('tokenscope')


if __name__ == '__main__':
    _child(sys.argv[1], sys.argv[2], int(sys.argv[3]))
