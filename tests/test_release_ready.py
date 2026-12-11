"""Install-by-anyone guarantees: repo root is a valid Hermes plugin, home resolution, alert switch, no sys.path leak."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

from tokenscope import alert, cli, sources

ROOT = Path(__file__).resolve().parents[1]


def test_repo_root_is_a_hermes_plugin():
    manifest = (ROOT / 'plugin.yaml').read_text(encoding='utf-8')
    assert re.search(r'^name: tokenscope\s*$', manifest, re.M)
    hooks = set(re.findall(r'^  - (\w+)\s*$', manifest, re.M))
    assert {'post_api_request', 'api_request_error', 'post_auxiliary_call', 'pre_llm_call'} <= hooks
    assert 'def register(ctx)' in (ROOT / '__init__.py').read_text(encoding='utf-8')
    assert (ROOT / 'dashboard' / 'manifest.json').is_file() and (ROOT / 'desktop' / 'plugin.js').is_file()


def test_versions_agree():
    py = re.search(r'^version = "([^"]+)"', (ROOT / 'pyproject.toml').read_text(encoding='utf-8'), re.M)[1]
    plug = re.search(r'^version: "([^"]+)"', (ROOT / 'plugin.yaml').read_text(encoding='utf-8'), re.M)[1]
    dash = json.loads((ROOT / 'dashboard' / 'manifest.json').read_text(encoding='utf-8'))['version']
    assert py == plug == dash


def test_no_top_level_lab_package():
    assert not (ROOT / 'lab').exists() and (ROOT / 'tokenscope' / 'lab' / '__init__.py').is_file()


def test_hermes_home_resolution(tmp_path, monkeypatch):
    for k in ('TOKENSCOPE_HOME', 'HERMES_HOME', 'LOCALAPPDATA'):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'user')
    assert sources.hermes_home() == tmp_path / 'user' / '.hermes'  # Linux/macOS default
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    assert sources.hermes_home() == tmp_path / 'user' / '.hermes'  # no Windows install there
    (tmp_path / 'local' / 'hermes').mkdir(parents=True)
    assert sources.hermes_home() == tmp_path / 'local' / 'hermes'
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'h' / 'profiles' / 'coder'))
    assert sources.hermes_home() == tmp_path / 'h'  # a profile home maps back to its root
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'h'))
    assert sources.hermes_home() == tmp_path / 'h'
    monkeypatch.setenv('TOKENSCOPE_HOME', str(tmp_path / 'x'))
    assert sources.hermes_home() == tmp_path / 'x'
    assert sources.hermes_home(tmp_path / 'arg') == tmp_path / 'arg'


def test_alert_switch(tmp_path, capsys):
    home = tmp_path / 'hermes'
    assert cli.main(['alert', '--home', str(home)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['enabled'] is True and out['auto_file'] is True and not (home / 'tokenscope').exists()
    assert cli.main(['alert', 'off', '--home', str(home)]) == 0
    capsys.readouterr()
    assert alert.settings(home / 'tokenscope')['enabled'] is False
    assert cli.main(['alert', 'on', '--no-file', '--home', str(home)]) == 0
    capsys.readouterr()
    cfg = alert.settings(home / 'tokenscope')
    assert cfg['enabled'] is True and cfg['auto_file'] is False
    saved = json.loads((home / 'tokenscope' / alert.SETTINGS).read_text(encoding='utf-8'))
    saved['soon'] = 90_000
    (home / 'tokenscope' / alert.SETTINGS).write_text(json.dumps(saved), encoding='utf-8')
    cli.main(['alert', 'on', '--home', str(home)])
    cfg = alert.settings(home / 'tokenscope')
    assert cfg['soon'] == 90_000 and cfg['auto_file'] is True  # other keys survive a switch


def test_alert_without_auto_file_writes_nothing(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    data.mkdir()
    (data / alert.SETTINGS).write_text(json.dumps({'auto_file': False}), encoding='utf-8')
    monkeypatch.setattr(alert, 'last_main', lambda db, sid: (155_000, 0))
    monkeypatch.setattr(alert, '_cwd', lambda: str(tmp_path / 'work'))
    started = []
    monkeypatch.setattr(alert, '_background', lambda fn, *a: started.append(fn))
    hook = alert.make_hook(tmp_path / 'root', data, tmp_path / 'ledger', clock=lambda: 10)
    out = hook(session_id='s1', platform='cli')
    assert out and 'very expensive' in out['context'] and 'Auto facts' not in out['context'] and started == []


def test_alert_message_is_generic():
    text = alert.message('now', 150_000, '/w', True)
    assert 'skill' not in text and 'LATEST.md' in text and 'Ben' not in text


def test_plugin_api_does_not_put_plugin_root_on_sys_path(tmp_path):
    """Load plugin_api in a clean interpreter with a stub host: tokenscope resolves, the plugin root is not importable."""
    stub = tmp_path / 'stub'
    stub.mkdir()
    (stub / 'hermes_constants.py').write_text(f'from pathlib import Path\ndef get_hermes_home():\n    return Path({str(tmp_path)!r})\n')
    code = ('import importlib.util, sys\n'
            f'spec = importlib.util.spec_from_file_location("plugin_api", {str(ROOT / "dashboard" / "plugin_api.py")!r})\n'
            'm = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n'
            'import tokenscope.sources\n'
            f'assert {str(ROOT)!r} not in sys.path\n'
            'assert importlib.util.find_spec("benchmarks") is None and importlib.util.find_spec("scripts") is None\n'
            'print("ok", tokenscope.__file__)\n')
    if importlib.util.find_spec('fastapi') is None:
        import pytest
        pytest.skip('fastapi not installed')
    env = {'PYTHONPATH': str(stub)}
    import os
    for k in ('SYSTEMROOT', 'SystemRoot', 'PATH', 'TEMP', 'TMP'):
        if k in os.environ:
            env[k] = os.environ[k]
    run = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith('ok') and str(ROOT / 'tokenscope') in run.stdout
