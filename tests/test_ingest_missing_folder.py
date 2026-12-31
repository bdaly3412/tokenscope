import pytest

from tokenscope.cli import main

FLAGS = {'claude-code': '--claude-dir', 'codex': '--codex-dir', 'opencode': '--opencode-dir'}


@pytest.mark.parametrize('agent', sorted(FLAGS))
def test_a_named_folder_that_is_not_there_fails(tmp_path, capsys, agent):
    home = tmp_path / 'h'
    for extra in ([], ['--json'], ['--dry-run']):
        assert main(['ingest', agent, FLAGS[agent], str(tmp_path / 'absent'), '--home', str(home), *extra]) == 2
        out, err = capsys.readouterr()
        assert out == '' and f'{FLAGS[agent]}: no such folder' in err
    assert not home.exists()


@pytest.mark.parametrize('agent', sorted(FLAGS))
def test_an_empty_folder_and_a_missing_default_one_are_no_error(tmp_path, monkeypatch, agent):
    (tmp_path / 'empty').mkdir()
    assert main(['ingest', agent, FLAGS[agent], str(tmp_path / 'empty'), '--home', str(tmp_path / 'h')]) == 0
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / 'absent'))
    assert main(['ingest', agent, '--home', str(tmp_path / 'h')]) == 0  # an agent that was never used
