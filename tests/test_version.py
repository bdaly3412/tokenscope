"""Tests for `tokenscope --version`."""

from importlib import metadata
from pathlib import Path

import pytest

from tokenscope import cli


def _run_version(capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli.main(['--version'])
    assert excinfo.value.code == 0
    return capsys.readouterr().out


def test_version_uses_installed_metadata(monkeypatch, capsys):
    monkeypatch.setattr(cli.metadata, 'version', lambda name: '9.9.9')
    assert _run_version(capsys) == 'tokenscope 9.9.9\n'


def test_version_falls_back_to_plugin_yaml(monkeypatch, capsys):
    def _missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(cli.metadata, 'version', _missing)
    plugin = Path(cli.__file__).resolve().parent.parent / 'plugin.yaml'
    expected = next(
        line.split(':', 1)[1].strip().strip("'").strip('"')
        for line in plugin.read_text(encoding='utf-8').splitlines()
        if line.startswith('version:')
    )
    assert _run_version(capsys) == f'tokenscope {expected}\n'
