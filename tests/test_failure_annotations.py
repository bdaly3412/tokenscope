"""tests/conftest.py names failed tests in GitHub annotations: they can be read without signing in, unlike the log."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def conftest(request):
    return request.config.pluginmanager.get_plugin(str(Path(__file__).with_name('conftest.py')))


def report(nodeid, message):
    return SimpleNamespace(nodeid=nodeid, longrepr=SimpleNamespace(reprcrash=SimpleNamespace(message=message)))


@pytest.mark.parametrize('workers', ['0', '2'])
@pytest.mark.parametrize('ci, named', [('true', 10), ('', 0)])
def test_only_ci_names_failures_as_they_happen_and_no_more_than_github_shows(tmp_path, ci, named, workers):
    (tmp_path / 'test_x.py').write_text('import pytest\n@pytest.mark.parametrize("i", range(12))\ndef test_a(i): assert i < 0\n', encoding='utf-8')
    run = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-n', workers, '-p', 'conftest', '-p', 'no:cacheprovider', 'test_x.py'],
                         cwd=tmp_path, env={**os.environ, 'GITHUB_ACTIONS': ci, 'PYTHONPATH': str(Path(__file__).parent)},
                         capture_output=True, text=True, encoding='utf-8', timeout=120)
    assert '12 failed' in run.stdout, run.stdout + run.stderr
    before, summary = run.stdout.split('= FAILURES =')  # a job stopped at its time limit never gets to the summary
    assert [line.startswith('::error file=test_x.py,') for line in before.splitlines() if '::error' in line] == [True] * named
    assert '::error' not in summary


def test_an_annotation_is_one_line_that_no_message_can_break_out_of(conftest):
    line = conftest._annotation(report('tests/test_x.py::test_a[1,2]', '100% wrong\r\n::set-output name=x::y'))
    assert line == ('::error file=tests/test_x.py,title=tests/test_x.py%3A%3Atest_a[1%2C2]::'
                    '100%25 wrong%0D%0A::set-output name=x::y')
