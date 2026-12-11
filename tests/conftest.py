import os

import pytest


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch):
    """Tests shell out to git in temp repos; an inherited GIT_DIR/GIT_* (pytest run from a git hook or worktree
    wrapper) would point them at the wrong repo and fail with status 128."""
    for k in [k for k in os.environ if k.upper().startswith('GIT_')]:
        monkeypatch.delenv(k)
