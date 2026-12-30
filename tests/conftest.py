import os
import sys
from pathlib import Path

import pytest

# The repo root is the Hermes plugin, so it has an __init__.py and pytest collects it as a package.
# Its setup would import that entry file under the name ``tokenscope`` and shadow the real package
# when a single test file runs on its own. Import the real package first so the name is taken.
_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
import tokenscope  # noqa: E402,F401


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


@pytest.fixture(autouse=True)
def _no_real_agent_data(monkeypatch, tmp_path_factory):
    """`--home` only moves the Hermes home: reports also read the transcripts of other agents from their own default folders.
    A test must not depend on, or print, what the person running it has there."""
    empty = tmp_path_factory.getbasetemp() / 'no-agent-data'
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_DATA_HOME'):
        monkeypatch.setenv(name, str(empty))


@pytest.fixture(autouse=True)
def _scan_cache_off():
    """The dashboard routes switch the shared scan cache on for their process; no test may inherit it."""
    yield
    for m in [m for k, m in list(sys.modules.items()) if k.endswith('tokenscope.sources') or k == 'tokenscope.sources']:
        if hasattr(m, 'SCAN_TTL'):
            m.SCAN_TTL = 0
            m.scan_cache_clear()
