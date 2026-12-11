"""Opt-in: upstream HTTP attempts on the DirectSDK route stay under the pinned-profile bound.

Needs TOKENSCOPE_HERMES_SOURCE, TOKENSCOPE_HERMES_PYTHON and the installed DirectSDK plugin (see
test_directsdk_route.py). A disposable HERMES_HOME is configured with exactly the pilot pins; the loopback
upstream counts every HTTP request it receives, and that count is the independent truth. The formula under
test lives in tokenscope.pilot_check (attempt_bounds); Hermes/relay constants are documented in
docs/pilot-check.md. See that file for the file:line evidence per bounded path.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_directsdk_route as route  # noqa: E402  (stdlib-only at import time, so the -I child can load it)

ROOT = Path(__file__).resolve().parents[1]
PINS = dict(max_turns=60, api_max_retries=2, auto_recovery_cycles=0)
RETRYING_POST = '''def post():
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    conn.request('POST', url.path + '/v1/messages', json.dumps(body),
                 {'Content-Type': 'application/json', 'Authorization': 'Bearer synthetic-fixture-token'})
    return conn.getresponse()
reply = post()
for _ in range(3):  # a real Claude Code re-issues after 401/429/5xx; the relay decides what reaches upstream
    if reply.status not in (401, 429, 500, 503, 529):
        break
    reply.read()
    reply = post()
'''
ORIGINAL_POST = route.SYNTHETIC_CLAUDE[route.SYNTHETIC_CLAUDE.index('conn = http.client'):
                                        route.SYNTHETIC_CLAUDE.index('reply = conn.getresponse()') + len('reply = conn.getresponse()\n')]
assert 'conn.request' in ORIGINAL_POST
RETRYING_CLAUDE = route.SYNTHETIC_CLAUDE.replace(ORIGINAL_POST, RETRYING_POST)
assert RETRYING_CLAUDE != route.SYNTHETIC_CLAUDE


def _error(kind, status):
    return (status, f'req_FIXTURE{status}', json.dumps({'type': 'error', 'error': {'type': kind, 'message': 'x'}}).encode())


def _text(usage_id, usage=route.SUCCESS, text='directsdk-ok'):
    return (200, f'req_FIXTURE{usage_id}', route._sse(f'msg_{usage_id}', usage, text=text))


def _tool(usage_id):
    return (200, f'req_FIXTURE{usage_id}', route._sse(f'msg_{usage_id}', route.TOOL_1, tool=True))


def _gate():
    route._gate()


def _run(tmp_path, case, script, *, prompts=('hello',), tool=False, claude=route.SYNTHETIC_CLAUDE, timeout=420):
    """One disposable-home run. Returns the loopback's own request count plus what Hermes persisted."""
    _gate()
    plugin = Path(os.environ.get('TOKENSCOPE_DIRECTSDK_PLUGIN') or Path(os.environ['LOCALAPPDATA']) / 'hermes' / 'plugins' / route.NAME)
    root, home, bin_dir = tmp_path / case, tmp_path / case / 'profile', tmp_path / case / 'bin'
    for target in (bin_dir, home / 'plugins'):
        target.mkdir(parents=True)
    ignore = shutil.ignore_patterns('__pycache__', '.git', 'tests', 'evals')
    shutil.copytree(plugin, home / 'plugins' / route.NAME, ignore=ignore)
    (home / 'plugins' / 'tokenscope').mkdir(parents=True, exist_ok=True)
    for entry in ('__init__.py', 'plugin.yaml'):  # the repo root is the Hermes plugin
        shutil.copy2(ROOT / entry, (home / 'plugins' / 'tokenscope') / entry)
    shutil.copytree(ROOT / 'tokenscope', home / 'plugins' / 'tokenscope' / 'tokenscope', ignore=ignore)
    (bin_dir / 'claude_synth.py').write_text(claude, encoding='utf-8')
    cmd = bin_dir / 'claude.cmd'
    cmd.write_text(f'@echo off\r\n"{os.environ["TOKENSCOPE_HERMES_PYTHON"]}" -I -B "{bin_dir / "claude_synth.py"}" %*\r\n')
    server, seen = route._upstream(script)
    try:
        (home / 'config.yaml').write_text(textwrap.dedent(f'''\
            plugins:
              enabled: [tokenscope]
              entries:
                {route.NAME}:
                  settings:
                    upstream_url: http://127.0.0.1:{server.server_port}
            model:
              provider: {route.NAME}
              default: claude-sonnet-5-5
            agent:
              max_turns: {PINS['max_turns']}
              api_max_retries: {PINS['api_max_retries']}
              auto_recovery_cycles: {PINS['auto_recovery_cycles']}
            fallback_providers: []
            auxiliary:
              title_generation:
                enabled: false
            '''), encoding='utf-8')
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE') if k in os.environ}
        env.update({k: str(root) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR',
                                           'HERMES_MANAGED_DIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME')})
        env.update(HERMES_HOME=str(home), CLAUDE_CONFIG_DIR=str(root / 'claude-config'),
                   CLAUDE_SUBSCRIPTION_DIRECTSDK_COMMAND=str(cmd), TS_DEBUG_DUMP=str(timeout - 20))
        spec = json.dumps({'prompts': list(prompts), 'tool': tool})
        result = subprocess.run([os.environ['TOKENSCOPE_HERMES_PYTHON'], '-B', '-I', __file__, os.environ['TOKENSCOPE_HERMES_SOURCE'],
                                 case, str(cmd), str(Path(os.path.expanduser('~')) / '.claude'), spec],
                                env=env, cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    finally:
        server.shutdown()
    assert result.returncode == 0, result.stdout + result.stderr
    out = json.loads(next(line for line in result.stdout.splitlines() if line.startswith('{"session_id"')))
    with closing(sqlite3.connect((home / 'state.db').as_uri() + '?mode=ro', uri=True)) as state:
        calls = state.execute('SELECT api_call_count FROM sessions WHERE id=?', (out['session_id'],)).fetchone()[0]
        users = state.execute("SELECT count(*) FROM messages WHERE session_id=? AND role='user'", (out['session_id'],)).fetchone()[0]
    return dict(upstream=len(seen), S=calls, T=users, **out)


def _report(rows, case, run):
    from tokenscope.pilot_check import attempt_bounds

    bound = attempt_bounds(sessions=1, successes=run['S'], user_turns=run['T'], **PINS)
    rows.append((case, run['upstream'], run['S'], run['T'], bound['attempt_upper_bound'], run['T'] * bound['per_turn_bound']))
    print(f"{case}: upstream_http={run['upstream']} S={run['S']} T={run['T']} k(S+T)-bound={bound['attempt_upper_bound']} "
          f"T*B={run['T'] * bound['per_turn_bound']} k={bound['k']} B={bound['per_turn_bound']}")
    assert run['upstream'] <= bound['attempt_upper_bound'], (case, run, bound)
    assert run['upstream'] <= run['T'] * bound['per_turn_bound'] + 1, (case, run, bound)
    return bound


def test_pins_reach_the_agent_and_formula_constants(tmp_path):
    run = _run(tmp_path, 'pins', [_text('ok')])
    assert run['pins'] == dict(api_max_retries=2, auto_recovery_cycles=0, fallback_chain=[], max_iterations=60,
                               stream_retries_env=None)
    assert (run['upstream'], run['S'], run['T']) == (1, 1, 1)


def test_attempt_bound_cases(tmp_path):
    rows = []
    bound = None
    # Multi-call tool turn followed by a second user turn.
    run = _run(tmp_path, 'tools', [_tool('t1'), _text('t2'), _text('t3')], prompts=('one', 'two'), tool=True)
    assert (run['upstream'], run['S'], run['T']) == (3, 3, 2)
    bound = _report(rows, 'multi-call tool turn + second turn', run)
    # Recovered retry: 429 then success.
    run = _run(tmp_path, 'retry', [_error('rate_limit_error', 429), _text('r')])
    assert (run['upstream'], run['S'], run['T']) == (2, 1, 1)
    _report(rows, 'recovered 429 retry', run)
    # Streamed 5xx that triggers the unmask re-issue, then success.
    run = _run(tmp_path, 'unmask', [_error('overloaded_error', 503), _text('u')])
    assert (run['upstream'], run['S'], run['T']) == (2, 1, 1)
    _report(rows, 'streamed 503 -> unmask re-issue', run)
    # Retry exhaustion: every attempt 503 ends the turn after api_max_retries.
    run = _run(tmp_path, 'exhaust', [_error('overloaded_error', 503)])
    assert run['S'] == 0 and run['T'] == 1 and run['failed']
    _report(rows, 'retry exhaustion (all 503)', run)
    run = _run(tmp_path, 'exhaust529', [_error('overloaded_error', 529)])
    assert run['S'] == 0 and run['failed']
    _report(rows, 'retry exhaustion (all 529)', run)
    # Terminal 400.
    run = _run(tmp_path, 'terminal', [_error('invalid_request_error', 400)])
    assert (run['upstream'], run['S'], run['T'], run['failed']) == (1, 0, 1, True)
    _report(rows, 'terminal 400', run)
    # 401: a real Claude Code refreshes and re-issues; the relay lets exactly one such retry reach upstream.
    run = _run(tmp_path, 'auth', [_error('authentication_error', 401)], claude=RETRYING_CLAUDE)
    assert run['S'] == 0 and run['failed']
    assert run['upstream'] >= 2, 'the relay auth retry is an upstream attempt Hermes never sees'
    _report(rows, '401 auth (relay retry visible only upstream)', run)
    # Native retries after a 503 are denied by the relay and never reach upstream.
    run = _run(tmp_path, 'denied', [_error('overloaded_error', 503), _text('d')], claude=RETRYING_CLAUDE)
    _report(rows, '503 with native re-issue (denied by relay)', run)
    # Endless tool calls: the turn cap holds at max_turns (+ the one toolless summary request).
    run = _run(tmp_path, 'endless', [_tool('e')], tool=True, timeout=900)
    assert run['S'] <= PINS['max_turns'] and run['T'] <= 2
    _report(rows, 'endless tool calls (max_turns cap)', run)
    print('CASES', json.dumps(rows))


def _truncated(usage_id, text='part one '):
    status, request_id, body = _text(usage_id, text=text)
    return status, request_id, body.replace(b'"end_turn"', b'"max_tokens"')


def test_length_continuation_and_overflow_restart(tmp_path):
    rows = []
    run = _run(tmp_path, 'length', [_truncated('l1'), _truncated('l2'), _text('l3')])
    assert (run['upstream'], run['S'], run['T']) == (3, 1, 3)  # truncated replies are not api calls; each adds a user nudge row
    _report(rows, 'max_tokens continuation x2', run)
    run = _run(tmp_path, 'overflow', [_error('invalid_request_error', 400)[:2] + (json.dumps({'type': 'error', 'error': {
        'type': 'invalid_request_error', 'message': 'prompt is too long: 250000 tokens > 200000 maximum'}}).encode(),), _text('o')])
    assert (run['upstream'], run['S'], run['T']) == (2, 1, 1)  # one refunded compression restart, no extra user row
    _report(rows, 'context overflow 400 then success', run)


# ---- child process: installed interpreter, audit guard from test_directsdk_route ----

def _child(source, case, claude, forbidden, spec):
    import faulthandler

    faulthandler.dump_traceback_later(int(os.environ.get('TS_DEBUG_DUMP', '400')), exit=True)
    spec = json.loads(spec)
    root = Path(os.environ['HERMES_HOME']).parent
    route._guard(root, claude, forbidden)
    sys.path.insert(0, source)
    from hermes_cli.config import load_config, resolve_turn_limit
    from hermes_cli.fallback_config import get_fallback_chain
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from hermes_state import SessionDB
    from run_agent import AIAgent
    from tools.registry import registry

    discover_plugins()
    config = load_config()
    registry.register(name=route.TOOL, toolset='counter_fixture', handler=lambda _a, **_k: '{"result":"fixture-tool-ok"}',
                      schema={'name': route.TOOL, 'description': 'Local integration fixture.',
                              'parameters': {'type': 'object', 'properties': {}}})
    runtime = resolve_runtime_provider(requested=route.NAME)
    assert get_fallback_chain(config) == []
    session_id = f'fixture-bound-{case}'
    with closing(SessionDB(root / 'profile' / 'state.db')) as state:
        agent = AIAgent(base_url=runtime['base_url'], api_key=runtime['api_key'], provider=route.NAME,
                        requested_provider=route.NAME, api_mode=runtime['api_mode'], acp_command=runtime['command'],
                        acp_args=runtime['args'], model='claude-sonnet-5-5', platform='cli',
                        max_iterations=resolve_turn_limit(config['agent']['max_turns']),
                        skip_background_review=True, skip_memory=True, skip_context_files=True, quiet_mode=True,
                        enabled_toolsets=['counter_fixture'] if spec['tool'] else [], cwd=str(root),
                        session_db=state, session_id=session_id)
        try:
            history, failed, final = None, False, None
            for prompt in spec['prompts']:
                result = agent.run_conversation(prompt, system_message='Deterministic fixture only.', conversation_history=history)
                history, failed, final = result['messages'], bool(result.get('failed')), result.get('final_response')
            state.end_session(session_id, 'fixture_complete')
            pins = dict(api_max_retries=agent._api_max_retries, auto_recovery_cycles=agent._auto_recovery_cycles,
                        fallback_chain=agent._fallback_chain, max_iterations=agent.max_iterations,
                        stream_retries_env=os.environ.get('HERMES_STREAM_RETRIES'))
        finally:
            agent.close()
    print(json.dumps({'session_id': session_id, 'failed': failed, 'final': final, 'pins': pins}, default=str))
    assert get_plugin_manager().unload('tokenscope')


if __name__ == '__main__':
    _child(*sys.argv[1:6])
