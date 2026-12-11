"""Operator harness: self-contained offline Hermes install for the dashboard/rollback gate.

Not collected by pytest. Copies the installed Hermes source, its managed venv, the Python/uv tool-store
entries and the PM runtime into a disposable root, relocates their absolute paths, and runs two synthetic
named profiles with HOME/LOCALAPPDATA/APPDATA/TEMP/XDG/runtime pointing at that root. Nothing is cloned
from production profiles; no credentials, network or provider calls are used (loopback fixture only).

    python tests/offline_install_gate.py build   ROOT        # copy install, create two profiles, seed ledgers
    python tests/offline_install_gate.py hermes  ROOT ARGS.. # run the disposable `hermes` (unguarded, offline)
    python tests/offline_install_gate.py cli     ROOT ARGS.. # TokenScope CLI via the guarded worker
    python tests/offline_install_gate.py rollback ROOT       # disable, read back, remove files, replay, verify

Requires TOKENSCOPE_HERMES_SOURCE (installed hermes-agent) and TOKENSCOPE_HERMES_PYTHON (its managed venv python);
the install id and venv are derived from the latter. Use a pre-provisioned runtime: UV_OFFLINE=1 throughout.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_core_hermes_integration import ROOT, _isolated_env, _loopback  # noqa: E402

BS = chr(92)
NAMES = ('ts-alpha', 'ts-beta')
SKIP = {'apps', 'website', 'tests', 'tests-js', 'docs', 'evals', 'nix', 'docker', 'optional-skills', 'skills',
        'assets', 'contributors', 'ui-tui', 'node_modules', '.git', 'plugin-catalog'}


def _paths(root):
    root = Path(root).resolve()
    return root, root / 'local' / 'hermes', root / '.hermes'


def build(root):
    root, install, hhome = _paths(root)
    src = Path(os.environ['TOKENSCOPE_HERMES_SOURCE']).resolve()
    base = src.parent
    venv_python = Path(os.environ['TOKENSCOPE_HERMES_PYTHON']).resolve()
    env_dir = venv_python.parents[2]          # .../environments/<id>
    install_id = env_dir.parents[1]            # .../installs/<id>
    ign = shutil.ignore_patterns('node_modules', '__pycache__', '.git')
    assert not root.exists() or not any(root.iterdir()), 'ROOT must be empty'
    dst = install / 'hermes-agent'
    dst.mkdir(parents=True)
    for p in src.iterdir():
        if p.name not in SKIP:
            (shutil.copytree(p, dst / p.name, ignore=ign, symlinks=True) if p.is_dir() else shutil.copy2(p, dst / p.name))
    tools = install / 'tools'
    tools.mkdir()
    for p in (base / 'tools').iterdir():
        if p.name.startswith(('python-', 'uv-')):
            shutil.copytree(p, tools / p.name, symlinks=True)
    shutil.copy2(base / 'tools' / 'facts.json', tools)
    rel = Path('installs') / install_id.name
    (install / rel / 'environments').mkdir(parents=True)
    shutil.copy2(install_id / 'facts.json', install / rel / 'facts.json')
    for n in ('pm-runtime', 'inputs', 'bootstrap'):
        shutil.copytree(install_id / n, install / rel / n, symlinks=True)
    shutil.copytree(env_dir, install / rel / 'environments' / env_dir.name, symlinks=True)
    old = str(base)
    pairs = [(old, str(install)), (old.replace(BS, '/'), str(install).replace(BS, '/')),
             (old.replace(BS, BS * 2), str(install).replace(BS, BS * 2))]
    changed = 0
    for f in install.rglob('*'):
        if f.is_file() and f.suffix in ('.json', '.cfg', '.txt', ''):
            try:
                text = f.read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                continue
            new = text
            for a, b in pairs:
                new = new.replace(a, b)
            if new != text:
                f.write_text(new, encoding='utf-8')
                changed += 1
    print(f'relocated {changed} text files')
    hhome.mkdir()
    (hhome / 'config.yaml').write_text('{}\n', encoding='utf-8')
    for name in NAMES:
        home = hhome / 'profiles' / name
        plugin = home / 'plugins' / 'tokenscope'
        (plugin).mkdir(parents=True, exist_ok=True)
        for entry in ('__init__.py', 'plugin.yaml'):  # the repo root is the Hermes plugin
            shutil.copy2(ROOT / entry, (plugin) / entry)
        shutil.copytree(ROOT / 'tokenscope', plugin / 'tokenscope', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(ROOT / 'dashboard', plugin / 'dashboard', ignore=shutil.ignore_patterns('__pycache__'))
        (home / 'config.yaml').write_text(
            'plugins:\n  enabled: [tokenscope]\n'
            'model:\n  provider: custom\n  default: fixture-model\n  context_length: 65536\n  streaming: false\n',
            encoding='utf-8')
    for name, runs in zip(NAMES, (1, 2)):
        for _ in range(runs):
            workload(root, name, 'replay-observe')
    for name, want in zip(NAMES, (2, 4)):
        got = cli(root, '-p', name, 'stats')['requests']
        assert got == want, (name, got, want)
    print('seeded: ts-alpha=2 rows, ts-beta=4 rows')


def _offline_env(root):
    root, install, hhome = _paths(root)
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE') if k in os.environ}
    env.update(PATH=os.environ.get('SYSTEMROOT', 'C:' + BS + 'Windows') + BS + 'System32',
               HOME=str(root), USERPROFILE=str(root), LOCALAPPDATA=str(root / 'local'), APPDATA=str(root / 'roaming'),
               TEMP=str(root / 'tmp'), TMP=str(root / 'tmp'), TMPDIR=str(root / 'tmp'), XDG_CONFIG_HOME=str(root),
               XDG_CACHE_HOME=str(root), XDG_DATA_HOME=str(root), HERMES_HOME=str(hhome),
               HERMES_DISABLE_LAZY_INSTALLS='1', HERMES_ENABLE_PROJECT_PLUGINS='0', UV_OFFLINE='1',
               HERMES_RUNTIME_DIR=str(install / 'tools'))
    (root / 'tmp').mkdir(exist_ok=True)
    return env


def _disposable_python(root):
    _, install, _ = _paths(root)
    return next(install.glob('installs/*/environments/*/venv/Scripts/python.exe'))


def hermes_cmd(root, *argv):
    _, install, _ = _paths(root)
    # `dashboard` needs the documented PYTHONPATH (this checkout) for the dashboard process, so -I is dropped there.
    flags = ['-B', '-s'] if 'dashboard' in argv else ['-B', '-I']
    return [str(_disposable_python(root)), *flags, '-m', 'hermes_cli.main', *argv], install / 'hermes-agent'


def hermes(root, *argv, check=True, timeout=300):
    cmd, cwd = hermes_cmd(root, *argv)
    env = _offline_env(root)
    if 'dashboard' in argv:
        env['PYTHONPATH'] = str(ROOT)
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding='utf-8',
                            errors='replace', timeout=timeout)
    if check and result.returncode:
        raise SystemExit(result.stdout + result.stderr)
    return result


def _guarded(root, op, port, *argv):
    root, install, _ = _paths(root)
    env = _isolated_env(root, root / '.hermes')
    env.update(HERMES_DISABLE_LAZY_INSTALLS='1', HERMES_ENABLE_PROJECT_PLUGINS='0',
               HERMES_RUNTIME_DIR=str(root / 'tools'), UV_OFFLINE='1')
    cmd = [str(_disposable_python(root)), '-B', '-I', str(HERE / 'test_named_profile_pilot.py'), op,
           str(install / 'hermes-agent'), str(root), str(port), *argv]
    return subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, encoding='utf-8',
                          errors='replace', timeout=60)


def workload(root, profile, variant):
    with _loopback() as (port, wire):
        result = _guarded(root, 'workload', port, '-p', profile, variant)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [r[:3] for r in wire] == [('POST', '/v1/chat/completions', 'fixture-model')] * 2, wire
    timing, = [l for l in result.stdout.splitlines() if l.startswith('FIXTURE_TIMING ')]
    assert json.loads(timing.split(' ', 1)[1])['outputs'] == ['fixture-ok', 'fixture-ok']
    return len(wire)


def cli(root, *argv):
    result = _guarded(root, 'cli', 0, *argv)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def rollback(root):
    root, install, hhome = _paths(root)
    alpha, beta = NAMES
    cfg = hhome / 'profiles' / alpha / 'config.yaml'
    before = cli(root, '-p', alpha, 'stats')
    beta_before = cli(root, '-p', beta, 'stats')
    beta_cfg = (hhome / 'profiles' / beta / 'config.yaml').read_bytes()
    out = hermes(root, '-p', alpha, 'plugins', 'disable', 'tokenscope')
    print(out.stdout.strip().splitlines()[-4:])
    text = cfg.read_text(encoding='utf-8')
    print('persisted config after disable:\n' + text)
    assert 'disabled:' in text and 'tokenscope' in text.split('disabled:')[1] and '[tokenscope]' not in text
    assert (hhome / 'profiles' / beta / 'config.yaml').read_bytes() == beta_cfg
    shutil.rmtree(hhome / 'profiles' / alpha / 'plugins' / 'tokenscope')
    assert workload(root, alpha, 'replay-off') == 2
    assert cli(root, '-p', alpha, 'stats') == before, 'new rows written after rollback'
    assert cli(root, '-p', alpha, 'doctor')['integrity'] == 'ok'
    assert cli(root, '-p', beta, 'stats') == beta_before
    print('rollback ok: same 2 requests/outputs, alpha rows', before['requests'], 'unchanged, doctor ok, beta',
          beta_before['requests'], 'unchanged')


if __name__ == '__main__':
    op, root, *rest = sys.argv[1:]
    if op == 'build':
        build(root)
    elif op == 'hermes':
        r = hermes(root, *rest, check=False)
        sys.stdout.write(r.stdout + r.stderr)
        raise SystemExit(r.returncode)
    elif op == 'cli':
        print(json.dumps(cli(root, *rest)))
    elif op == 'rollback':
        rollback(root)
    else:
        raise SystemExit(__doc__)
