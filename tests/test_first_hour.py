"""What you meet in the first hour: a mistyped --home or argument, a writer that said nothing, and a new history."""

import json
import sys
import time

import pytest

from tokenscope import cli, dashboard_data, health, sdk


def record(home, start):
    sdk.record({'agent': 'a', 'event_id': 'e1', 'outcome': 'success', 'started_at': start, 'input_tokens': 9,
                'output_tokens': 9, 'cached_input_tokens': 0, 'cache_write_tokens': 0}, home)


def refused(capsys, argv):
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize('command', [['today'], ['week', '--json'], ['doctor'], ['health'], ['sessions'], ['export', '--format', 'csv'],
                                     ['optimise'], ['check'], ['dashboard', '--no-open'], ['alert']])  # mcp: tests/test_mcp.py
def test_a_home_that_is_not_there_is_refused_and_not_made(tmp_path, capsys, command):
    home = tmp_path / 'typo'
    assert cli.main([*command, '--home', str(home)]) == 3
    out, err = capsys.readouterr()
    assert f'--home {home} is not there' in err and out == '' and not home.exists()


def test_an_empty_home_that_exists_is_not_an_error(tmp_path, capsys):
    assert cli.main(['today', '--home', str(tmp_path)]) == 0
    assert 'is not there' not in capsys.readouterr().err


def test_writers_still_make_a_new_home_and_hooks_never_fail(tmp_path, capsys):
    ev = tmp_path / 'ev.ndjson'
    ev.write_text(json.dumps({'agent': 'a', 'event_id': 'e1', 'outcome': 'success', 'started_at': time.time()}), encoding='utf-8')
    assert cli.main(['record', str(ev), '--home', str(tmp_path / 'r')]) == 0 and (tmp_path / 'r').is_dir()
    assert cli.main(['outcome', 'record', '--id', 'x', '--passed', '--session', 's', '--home', str(tmp_path / 'o')]) == 0
    assert cli.main(['hook', 'claude-code', '--home', str(tmp_path / 'h')]) == 0


def test_outcome_run_says_what_it_recorded_and_leaves_stdout_to_the_command(tmp_path, capfd):
    code = "import sys; print('child'); sys.exit(3)"
    assert cli.main(['outcome', 'run', '--home', str(tmp_path), '--id', 't1', '--', sys.executable, '-c', code]) == 3
    out, err = capfd.readouterr()
    assert out.strip() == 'child' and 'tokenscope outcome: recorded t1: failed (exit 3)' in err


def test_an_argument_error_comes_first_with_that_commands_usage(capsys):
    err = refused(capsys, ['week', '--profil'])
    lines = err.splitlines()
    assert lines[0].startswith('tokenscope week: error: ') and lines[1].startswith('usage: tokenscope week ')
    assert 'pilot-check' not in err
    err = refused(capsys, ['experiment', 'start', 'x', '--lever', 'a', '--from', 'yesterday'])
    assert err.startswith('tokenscope experiment start: error: --from') and 'usage: tokenscope experiment start ' in err


def test_an_unknown_command_is_one_line_with_the_nearest_names(capsys):
    err = refused(capsys, ['optimize-me'])
    assert err.splitlines() == ["tokenscope: error: argument command: unknown command 'optimize-me'. Did you mean optimize, optimise?",
                                'Run `tokenscope --help` for the commands.']
    assert "unknown command 'claude'. Did you mean claude-code?" in refused(capsys, ['ingest', 'claude'])
    assert 'usage:' not in refused(capsys, [])


def test_a_new_history_is_dated_not_called_partial(tmp_path, capsys):
    record(tmp_path, time.time() - 3600)
    assert cli.main(['week', '--home', str(tmp_path)]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith('Data is stored from ') and 'the window starts ' in first and 'PARTIAL' not in first
    assert cli.main(['week', '--home', str(tmp_path), '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['data_trust']['state'] == 'partial' and d['data_trust']['stored_from']
    page = dashboard_data.data_trust(tmp_path, days=7)
    assert page['headline'] == 'Data is stored for only part of this period' and page['warn'] is False


def test_a_real_gap_in_a_new_history_keeps_the_strong_word(tmp_path, capsys):
    record(tmp_path, time.time() - 3600)
    sdk.record({'agent': 'a', 'event_id': 'e2', 'outcome': 'success', 'started_at': time.time()}, tmp_path)  # no counts
    found = health.trust(tmp_path, since=time.time() - 7 * 86400)
    assert health.line(found).startswith('DATA PARTIAL: ') and 'calls are stored only from' in health.line(found)
    assert health.headline(found) == 'This data is partial'
    assert dashboard_data.data_trust(tmp_path, days=7)['warn'] is True
