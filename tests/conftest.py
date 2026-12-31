import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

# The repo root is the Hermes plugin, so it has an __init__.py and pytest collects it as a package.
# Its setup would import that entry file under the name ``tokenscope`` and shadow the real package
# when a single test file runs on its own. Import the real package first so the name is taken.
_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
import tokenscope  # noqa: E402,F401

# What CI skips for a docs-only change, and how it splits the suite, is decided there. docs/ci.md explains both.
_spec = importlib.util.spec_from_file_location('ci_proof', Path(_REPO, '.github', 'ci_proof.py'))
ci_proof = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_proof)


def pytest_addoption(parser):
    parser.addoption('--shard', metavar='KofN', help='run every Nth test, starting at the Kth; the others are reported as skipped')


@pytest.hookimpl(trylast=True)  # after pytest has made its terminal reporter
def pytest_configure(config):
    config.addinivalue_line('markers', 'docs: reads documentation files, so CI runs it for a docs-only change too')
    terminal = config.pluginmanager.get_plugin('terminalreporter')  # xdist workers have none
    if terminal and os.environ.get('GITHUB_ACTIONS') == 'true':
        config.pluginmanager.register(_Annotations(terminal))


def pytest_collection_modifyitems(config, items):
    if shard := config.getoption('--shard'):
        k, n = map(int, shard.split('of'))
        if not 1 <= k <= n:
            raise pytest.UsageError(f'--shard {shard}: K must be from 1 to N')
        for i, item in enumerate(items):
            if i % n != k - 1:  # skipped, not deselected: the CI gate must see that another shard owns it
                item.add_marker(pytest.mark.skip(reason=ci_proof.OTHER_SHARD))


def pytest_report_teststatus(report):
    if report.skipped and isinstance(report.longrepr, tuple) and report.longrepr[2] == f'Skipped: {ci_proof.OTHER_SHARD}':
        return 'in another shard', '', ''  # not in the `-rs` list of real skips


def _annotation(report):
    """A failed test as a GitHub annotation: it can be read without signing in, which the log cannot."""
    def escaped(text, more=''):
        for c in '%\r\n' + more:
            text = text.replace(c, f'%{ord(c):02X}')
        return text
    crash = getattr(report.longrepr, 'reprcrash', None)
    said = crash.message if crash else str(report.longrepr)
    path = report.nodeid.split('::')[0]
    return f"::error file={escaped(path, ':,')},title={escaped(report.nodeid, ':,')}::{escaped(said[:1000])}"


class _Annotations:
    """Names each failure when it happens, not in the summary: a job stopped at its time limit never gets that far."""
    def __init__(self, terminal):
        self.terminal, self.left = terminal, 10  # GitHub shows ten a step

    def pytest_runtest_logreport(self, report):
        if report.failed and self.left:
            self.left -= 1
            self.terminal.write_line('\n' + _annotation(report))  # GitHub reads it only at the start of a line, not after the dots

    pytest_collectreport = pytest_runtest_logreport


_opened_docs = set()


def _note_opened_docs(event, args):
    if event == 'open' and isinstance(args[0], str) and args[0].endswith(('.md', '.png', '.svg')):
        path = os.path.abspath(args[0])
        if path.startswith(_REPO + os.sep) and ci_proof.is_doc(os.path.relpath(path, _REPO).replace(os.sep, '/')):
            _opened_docs.add(path)


sys.addaudithook(_note_opened_docs)


@pytest.fixture(autouse=True)
def _only_docs_tests_read_docs(request):
    """CI runs only the tests marked `docs` for a docs-only change. A test that opens a documentation file without that
    mark would be skipped by the very change that breaks it. Files opened by a subprocess are not seen."""
    yield
    opened = sorted(_opened_docs)
    _opened_docs.clear()
    if opened and not request.node.get_closest_marker('docs'):
        pytest.fail(f'add @pytest.mark.docs to this test (docs/ci.md): it, or the import of its module, opened {opened}')


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch):
    """Tests shell out to git in temp repos; an inherited GIT_DIR/GIT_* (pytest run from a git hook or worktree
    wrapper) would point them at the wrong repo and fail with status 128."""
    for k in [k for k in os.environ if k.upper().startswith('GIT_')]:
        monkeypatch.delenv(k)


@pytest.fixture(autouse=True)
def _no_own_settings(monkeypatch):
    """How long rows are kept, study mode and the like decide what counts as missing. A test sets its own."""
    for k in [k for k in os.environ if k.upper().startswith('TOKENSCOPE_')]:
        monkeypatch.delenv(k)
    monkeypatch.setenv('TOKENSCOPE_AUTO_INGEST', '0')  # no report reads agent files first; tests/test_refresh.py turns it on


@pytest.fixture(autouse=True)
def _no_real_agent_data(monkeypatch, tmp_path_factory):
    """`--home` only moves the Hermes home: reports also read the transcripts of other agents from their own default folders.
    A test must not depend on, or print, what the person running it has there."""
    empty = tmp_path_factory.getbasetemp() / 'no-agent-data'
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR', 'XDG_DATA_HOME'):
        monkeypatch.setenv(name, str(empty))


@pytest.fixture
def after_the_data(monkeypatch):
    """For tests that write their calls around a fixed time, 1.8e9: the clock is past it, whatever the real one says. A call later
    than the clock has no usable start time and is in no report."""
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: max(real(), 1_800_000_000 + 86400))


@pytest.fixture(autouse=True)
def _scan_cache_off():
    """The dashboard routes switch the shared scan cache on for their process; no test may inherit it."""
    yield
    for m in [m for k, m in list(sys.modules.items()) if k.endswith('tokenscope.sources') or k == 'tokenscope.sources']:
        if hasattr(m, 'SCAN_TTL'):
            m.SCAN_TTL = 0
            m.scan_cache_clear()
