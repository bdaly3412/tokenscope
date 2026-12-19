"""Review fixes in the CLI: diagnose --ttl-split end to end, the shim probe, --db scoping."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tokenscope import cli, sdk
from tokenscope.cli import main
from tokenscope.core import record

NOW = time.time()


def event(event_id, **kw):
    return {'agent': 'tester', 'event_id': event_id, 'outcome': 'success', 'started_at': NOW - 60, 'model': 'm',
            'input_tokens': 1000, 'output_tokens': 0, 'cached_input_tokens': 0, 'cache_write_tokens': 200, **kw}


def units(capsys, *argv):
    assert main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)['weighted_units']


# --- diagnose --ttl-split ----------------------------------------------------------------------------------------------

def test_diagnose_ttl_split_end_to_end(tmp_path, capsys):
    home = tmp_path / 'h'
    sdk.record_many([event('known', cache_write_5m_tokens=0, cache_write_1h_tokens=200),  # 200 one-hour writes
                     event('flat', cache_write_tokens=100)], home)  # split unknown (NULL)
    db = str(sdk.ledger_path(home, 'tester'))
    flat = units(capsys, '--db', db, 'diagnose')
    assert flat['by_model']['m']['cache_write'] == round((200 + 100) * 1.25) and 'cache_write_ttl_split' not in flat
    split = units(capsys, '--db', db, 'diagnose', '--ttl-split')
    assert split['by_model']['m']['cache_write'] == round(200 * 2.0 + 100 * 1.25)  # only the known row changed
    assert split['by_model']['m']['cache_write'] != flat['by_model']['m']['cache_write']
    assert split['cache_write_ttl_split'] == {'1h_weight': 2.0, 'rows_with_cache_writes': 2, 'rows_split_known': 1,
                                              'rows_flat': 1}
    over = units(capsys, '--db', db, 'diagnose', '--ttl-split', '--weights', '{"cache_write_1h": 3}')
    assert over['by_model']['m']['cache_write'] == round(200 * 3 + 100 * 1.25)
    assert over['weights']['cache_write_1h'] == 3 and over['cache_write_ttl_split']['1h_weight'] == 3


def test_cache_write_1h_weight_is_accepted_by_diagnose_only(tmp_path):
    with pytest.raises(SystemExit):
        main(['--db', str(tmp_path / 'x.sqlite3'), 'whatif', '--weights', '{"cache_write_1h": 3}'])


# --- shim probe ----------------------------------------------------------------------------------------------------------

HANG = ('import subprocess, sys, time\n'
        'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'  # a grandchild
        'time.sleep(60)\n')


def test_probe_that_hangs_times_out_and_returns(tmp_path):
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        cli._run_probe([sys.executable, '-c', HANG], 1)
    assert time.monotonic() - began < 20  # not held open by the grandchild


def test_probe_reports_exit_code_and_first_line():
    assert cli._run_probe([sys.executable, '-c', 'import sys; print("ok")'], 20) == (0, 'ok')
    code, line = cli._run_probe([sys.executable, '-c', 'import sys; sys.stderr.write("bad\\nmore"); sys.exit(3)'], 20)
    assert (code, line) == (3, 'bad')


def test_shim_that_times_out_is_a_problem_not_a_hang(monkeypatch):
    def hang(cmd, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)
    monkeypatch.setattr(cli, '_on_path', lambda name: 'tokenscope-shim')
    monkeypatch.setattr(cli, '_run_probe', hang)
    assert cli._shim_problem() == ('tokenscope-shim', 'TimeoutExpired')


def test_launcher_in_the_current_directory_is_never_the_one_probed(tmp_path, monkeypatch):
    here, bin_ = tmp_path / 'here', tmp_path / 'bin'
    for d in (here, bin_):
        d.mkdir()
        shim = d / ('tokenscope.exe' if sys.platform == 'win32' else 'tokenscope')
        shim.write_bytes(b'x')
        shim.chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv('PATH', str(here))
    assert cli._on_path('tokenscope') is None  # only the cwd has it
    monkeypatch.setenv('PATH', f'{here}{os.pathsep}{bin_}')
    found = cli._on_path('tokenscope')
    assert found and Path(found).parent.resolve() == bin_.resolve()
    monkeypatch.delenv('PATH')
    assert cli._on_path('tokenscope') is None


# --- --db scoping ----------------------------------------------------------------------------------------------------------

def scoped_home(tmp_path):
    home = tmp_path / 'hermes'
    record(home / 'tokenscope' / 'ledger.sqlite3', 'post_api_request',
           {'api_request_id': 'a', 'started_at': NOW - 60, 'ended_at': NOW - 59, 'model': 'model-x',
            'usage': {'input_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0, 'output_tokens': 5,
                      'prompt_tokens': 5}})
    return home


def test_relative_db_counts_only_when_it_resolves_to_a_ledger_dir(tmp_path, monkeypatch, capsys):
    home = scoped_home(tmp_path)
    monkeypatch.chdir(home / 'tokenscope')
    assert main(['--db', 'ledger.sqlite3', 'models', '--json']) == 0
    cap = capsys.readouterr()
    assert 'model-x' in cap.out and 'scopes `models`' in cap.err
    monkeypatch.chdir(tmp_path)
    assert main(['--db', 'ledger.sqlite3', 'models', '--json']) == 2  # cwd is not <dir>/tokenscope
    assert '--db is not supported here' in capsys.readouterr().err


def test_scope_compares_names_the_way_the_filesystem_does(tmp_path):
    args = argparse.Namespace(db=tmp_path / 'p' / 'TokenScope' / 'LEDGER.sqlite3', home=None, profile=None,
                              command='models')
    if os.name != 'nt':  # POSIX: `LEDGER.sqlite3` is a different file from `ledger.sqlite3`
        assert cli._scope_to_db(args) is False
        return
    assert cli._scope_to_db(args) is True
    assert Path(args.home).resolve() == (tmp_path / 'p').resolve() and args.profile == ['default']


@pytest.mark.parametrize('extra', [['--home', 'elsewhere'], ['--profile', 'other']])
def test_db_with_an_explicit_home_or_profile_is_refused(tmp_path, capsys, extra):
    home = scoped_home(tmp_path)
    assert main(['--db', str(home / 'tokenscope' / 'ledger.sqlite3'), 'models', *extra]) == 2
    assert 'drop --home/--profile' in capsys.readouterr().err


def test_commands_without_db_are_not_scoped(tmp_path, monkeypatch, capsys):
    home = scoped_home(tmp_path)
    monkeypatch.setenv('TOKENSCOPE_HOME', str(home))
    monkeypatch.setattr(cli, '_scope_to_db', lambda args: pytest.fail('scoped without --db'))
    assert main(['models', '--json']) == 0 and 'model-x' in capsys.readouterr().out


def test_relative_path_entry_is_never_searched(tmp_path, monkeypatch):
    here = tmp_path / 'here'
    (here / 'bin').mkdir(parents=True)
    shim = here / 'bin' / ('tokenscope.exe' if sys.platform == 'win32' else 'tokenscope')
    shim.write_bytes(b'x')
    shim.chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv('PATH', 'bin')  # resolves against the cwd, where a repository can plant a file
    assert cli._on_path('tokenscope') is None
