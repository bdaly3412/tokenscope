"""tests/conftest.py names failed tests in GitHub annotations: they can be read without signing in, unlike the log."""
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def conftest(request):
    return request.config.pluginmanager.get_plugin(str(Path(__file__).with_name('conftest.py')))


def report(nodeid, message):
    return SimpleNamespace(nodeid=nodeid, longrepr=SimpleNamespace(reprcrash=SimpleNamespace(message=message)))


@pytest.mark.parametrize('on, said', [('true', 10), (None, 0)])
def test_only_ci_gets_annotations_and_no_more_than_it_shows(conftest, monkeypatch, on, said):
    monkeypatch.setenv('GITHUB_ACTIONS', on) if on else monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    failed, lines = [report(f'tests/test_x.py::test_{i}', 'no') for i in range(12)], []
    conftest.pytest_terminal_summary(SimpleNamespace(getreports=lambda kind: failed if kind == 'failed' else [], write_line=lines.append))
    assert len(lines) == said


def test_an_annotation_is_one_line_that_no_message_can_break_out_of(conftest):
    line = conftest._annotation(report('tests/test_x.py::test_a[1,2]', '100% wrong\r\n::set-output name=x::y'))
    assert line == ('::error file=tests/test_x.py,title=tests/test_x.py%3A%3Atest_a[1%2C2]::'
                    '100%25 wrong%0D%0A::set-output name=x::y')
