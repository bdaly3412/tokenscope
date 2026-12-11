"""Offline pilot: real Hermes -p/sticky resolver, CLI, ASGI dashboard and rollback."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

if __name__ == '__main__':  # -I omits the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core_hermes_integration import ROOT, _child, _guard, _isolated_env, _loopback


def _worker(operation, source, sandbox, port, *argv):
    # The same guard used by the standalone loopback integration goes on before
    # Hermes's CLI import. Only bootstrap/provisioning, not selection, is bypassed.
    root = Path(sandbox).resolve()
    host_cmd = [sys.executable, '-B', '-I', __file__, 'plugin-host', source, sandbox, '0']

    # Hermes >= 1.0 builds the host command inline ([launcher..., python, -P, -m, plugin_host_child]) and no
    # longer calls PluginHost._argv, so accept that shape too; the cwd/HERMES_HOME checks below still apply.
    v1_tail = [sys.executable, '-P', '-m', 'hermes_cli.plugin_host_child']

    def host_command(command):
        if command in (host_cmd, subprocess.list2cmdline(host_cmd)):
            return True
        if isinstance(command, str):  # Windows audits the joined command line
            return command.endswith(subprocess.list2cmdline(v1_tail))
        return isinstance(command, (list, tuple)) and [str(c) for c in command[-4:]] == v1_tail

    def allow_host(executable, command, cwd, env):
        return (operation == 'dashboard' and host_command(command)
                and (executable is None or Path(executable).resolve() == Path(sys.executable).resolve()) and cwd and env
                and Path(cwd).resolve().parent == root / '.hermes' / 'profiles'
                and Path(env.get('HERMES_HOME', '')).resolve() == Path(cwd).resolve())

    _guard(root, port if operation == 'workload' else 0, allow_spawn=allow_host)
    sys.path[:0] = [source, str(ROOT)]
    if operation == 'plugin-host':
        from hermes_cli.plugin_host_child import main as plugin_main
        raise SystemExit(plugin_main())
    sys.argv = ['hermes', *argv]
    from hermes_cli import main
    from hermes_constants import get_hermes_home

    if operation == 'hermes':
        raise SystemExit(main.main())
    home = get_hermes_home()
    assert home.is_relative_to(Path(sandbox)), home
    if operation == 'cli':
        from tokenscope.cli import main as report
        raise SystemExit(report(sys.argv[1:]))
    if operation == 'dashboard':
        import uvicorn
        from hermes_cli.plugin_host import PluginHost
        from hermes_cli.web_server import app
        # Preserve the real host protocol and selection; only wrap the Python
        # entry point so the subprocess inherits the same deny-network guard.
        PluginHost._argv = lambda self: host_cmd
        uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', lifespan='off')
    elif operation == 'workload':
        _child(source, sys.argv[1], port, selected_home=home)
    else:
        raise AssertionError(operation)


def test_named_profile_switch_and_rollback(tmp_path):
    import pytest
    from test_dashboard_integration import _free_port, _get

    if not all(os.environ.get(k) for k in ('TOKENSCOPE_HERMES_SOURCE', 'TOKENSCOPE_HERMES_PYTHON')):
        pytest.skip('set installed Hermes source and Python paths')
    root = tmp_path / '.hermes'
    root.mkdir()
    (root / 'config.yaml').write_text('{}\n', encoding='utf-8')
    env = _isolated_env(tmp_path, root)
    env.update(HERMES_DISABLE_LAZY_INSTALLS='1', HERMES_ENABLE_PROJECT_PLUGINS='0',
               HERMES_RUNTIME_DIR=str(tmp_path / 'tools'), UV_OFFLINE='1')
    names = ('pilot-alpha', 'pilot-beta')
    homes = {name: root / 'profiles' / name for name in names}
    for home in homes.values():
        plugin = home / 'plugins' / 'tokenscope'
        (plugin).mkdir(parents=True, exist_ok=True)
        for entry in ('__init__.py', 'plugin.yaml'):  # the repo root is the Hermes plugin
            shutil.copy2(ROOT / entry, (plugin) / entry)
        shutil.copytree(ROOT / 'tokenscope', plugin / 'tokenscope', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(ROOT / 'dashboard', plugin / 'dashboard', ignore=shutil.ignore_patterns('__pycache__'))
        # Fixture identities only; no clone, launcher aliases, or keychain changes.
        (home / 'config.yaml').write_text(
            'plugins:\n  enabled: [tokenscope]\n'
            'model:\n  provider: custom\n  default: fixture-model\n  context_length: 65536\n  streaming: false\n',
            encoding='utf-8',
        )

    def command(op, port, argv):
        return [os.environ['TOKENSCOPE_HERMES_PYTHON'], '-B', '-I', __file__, op,
                os.environ['TOKENSCOPE_HERMES_SOURCE'], str(tmp_path), str(port), *argv]

    def attempt(op, *argv, port=0):
        return subprocess.run(command(op, port, argv), cwd=tmp_path, env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=45)

    def call(op, *argv, port=0, fail=False):
        result = attempt(op, *argv, port=port)
        if fail:
            assert result.returncode in (1, 2) and 'profile' in result.stderr.lower(), result.stderr
            assert not result.stdout.strip(), result.stdout
            return result.stderr
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def workload(profile, variant):
        with _loopback() as (port, wire):
            output = call('workload', '-p', profile, variant, port=port)
        assert [r[:3] for r in wire] == [('POST', '/v1/chat/completions', 'fixture-model')] * 2
        timing, = [line for line in output.splitlines() if line.startswith('FIXTURE_TIMING ')]
        assert json.loads(timing.split(' ', 1)[1])['outputs'] == ['fixture-ok', 'fixture-ok']

    def cli(*argv):
        return json.loads(call('cli', *argv))

    def count_cli(profile, want, *selector):
        assert cli(*selector, 'stats')['requests'] == want
        assert Path(cli(*selector, 'status')['db_path']) == homes[profile] / 'tokenscope' / 'ledger.sqlite3'

    @contextmanager
    def dashboard(label, *selector):
        port = _free_port()
        token = f'tokenscope-fixture-session-{label}'
        base = f'http://127.0.0.1:{port}'
        log_path = tmp_path / f'{label}.log'
        with log_path.open('wb') as log:
            proc = subprocess.Popen(command('dashboard', port, selector), cwd=tmp_path,
                                    env={**env, 'HERMES_DASHBOARD_SESSION_TOKEN': token},
                                    stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(120):
                    assert proc.poll() is None, log_path.read_text(errors='replace')
                    try:
                        if _get(base, '/api/status', None)[0] == 200:
                            break
                    except OSError:
                        pass
                    time.sleep(0.2)
                else:
                    pytest.fail('dashboard did not start: ' + log_path.read_text(errors='replace'))
                yield base, token
            finally:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(5)

    endpoint = '/api/plugins/tokenscope/summary'

    def count_dashboard(handle, want):
        base, token = handle
        assert _get(base, endpoint, None)[0] == 401
        status, body = _get(base, endpoint, token)
        assert status == 200, (status, body)
        assert json.loads(body)['summary']['requests'] == want

    alpha, beta = names
    for name in names:
        workload(name, 'replay-observe')
    workload(beta, 'replay-observe')
    count_cli(alpha, 2, '-p', alpha)
    count_cli(beta, 4, '-p', beta)
    call('hermes', 'profile', 'use', alpha)
    count_cli(alpha, 2)

    with dashboard('alpha-sticky') as a, dashboard('beta-explicit', '-p', beta) as b:
        count_dashboard(a, 2)
        count_dashboard(b, 4)
        # The machine dashboard uses a separate hosted worker for secondary plugins.
        status, body = _get(a[0], endpoint + '?profile=' + beta, a[1])
        assert status == 200, (status, body)
        assert json.loads(body)['summary']['requests'] == 4
        print(f'Secondary-profile dashboard API status: {status}')
        status, body = _get(b[0], endpoint + '?profile=' + alpha, b[1])
        assert status == 200 and json.loads(body)['summary']['requests'] == 2, (status, body)
        assert _get(a[0], endpoint, b[1])[0] == 401
        assert _get(b[0], endpoint, a[1])[0] == 401
        for handle in (a, b):
            for invalid in ('pilot-stale', '..%2Finvalid'):
                assert _get(handle[0], endpoint + '?profile=' + invalid, handle[1])[0] in (400, 404, 422)
        call('hermes', 'profile', 'use', beta)
        count_cli(beta, 4)
        count_cli(alpha, 2, '-p', alpha)
        with dashboard('beta-sticky') as switched:
            count_dashboard(switched, 4)
        count_dashboard(a, 2)  # Sticky switch does not retarget already-running servers.
        count_dashboard(b, 4)
        ledgers = [home / 'tokenscope' / 'ledger.sqlite3' for home in homes.values()]
        before_invalid = [p.read_bytes() for p in ledgers]
        with _loopback() as (port, wire):
            call('workload', '-p', 'pilot-stale', 'replay-observe', port=port, fail=True)
            call('workload', '-p', '../invalid', 'replay-observe', port=port, fail=True)
            (root / 'active_profile').write_text('pilot-stale\n', encoding='utf-8')
            call('cli', 'stats', fail=True)
            call('dashboard', port=port, fail=True)
            call('workload', 'replay-observe', port=port, fail=True)
            assert wire == []
        count_dashboard(a, 2)
        count_dashboard(b, 4)
        assert [p.read_bytes() for p in ledgers] == before_invalid
    assert not (root / 'tokenscope').exists()
    call('hermes', '-p', beta, 'profile', 'use', beta)

    before = cli('-p', alpha, 'stats')
    config = homes[alpha] / 'config.yaml'
    before_disable = config.read_bytes()
    disable = attempt('hermes', '-p', alpha, 'plugins', 'disable', 'tokenscope')
    if disable.returncode:
        assert 'AdmissionRefused' in disable.stderr and any(message in disable.stderr for message in (
            'integration cannot spawn', 'integration only permits its loopback fixture',
            'integration cannot send datagrams or resolve external hosts',
            'integration can only write inside scratch',
        )), disable.stderr
        assert config.read_bytes() == before_disable
        print('Documented disable refused: ' + disable.stderr.strip().splitlines()[-1])
    shutil.rmtree(homes[alpha] / 'plugins' / 'tokenscope')
    # _child asserts the observer and fixture hooks are absent in the restarted process.
    workload(alpha, 'replay-off')
    assert cli('-p', alpha, 'stats') == before
    assert cli('-p', alpha, 'doctor')['integrity'] == 'ok'
    with dashboard('alpha-rolled-back', '-p', alpha) as rolled:
        assert _get(rolled[0], endpoint, rolled[1])[0] == 404
        status, body = _get(rolled[0], '/api/dashboard/plugins', rolled[1])
        assert status == 200 and all(p['name'] != 'tokenscope' for p in json.loads(body))
        assert _get(rolled[0], '/dashboard-plugins/tokenscope/dist/index.js', None)[0] == 404
    assert cli('-p', beta, 'stats')['requests'] == 4


if __name__ == '__main__':
    _worker(*sys.argv[1:4], int(sys.argv[4]), *sys.argv[5:])
