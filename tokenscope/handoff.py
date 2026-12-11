"""Deterministic handoff safety net: machine-derivable facts only. Stdlib, zero model calls, never prompts/replies."""

import datetime
import subprocess
from pathlib import Path

DIR = '.hermes-handoff'


def _git(cwd, *args):
    try:
        out = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _exclude(cwd):
    """Add DIR to this clone's local .git/info/exclude (never a tracked file). Fail soft."""
    path = _git(cwd, 'rev-parse', '--path-format=absolute', '--git-path', 'info/exclude')
    if not path:
        return
    try:
        p = Path(path)
        old = p.read_text(encoding='utf-8') if p.exists() else ''
        if DIR not in old.splitlines():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(old + ('' if not old or old.endswith('\n') else '\n') + DIR + '\n', encoding='utf-8')
    except OSError:
        pass


def write_auto(cwd, now=None, commits=5):
    """Write <cwd>/.hermes-handoff/auto-<timestamp>.md; return its Path, or None when cwd is not a directory."""
    root = Path(cwd)
    if not root.is_dir():
        return None
    now = now or datetime.datetime.now()
    branch = _git(root, 'rev-parse', '--abbrev-ref', 'HEAD')
    lines = [f'# Auto handoff (machine-derived, no model)', '',
             f'- date: {now.isoformat(timespec="seconds")}', f'- cwd: {root.resolve()}']
    if branch is not None:
        lines.append(f'- branch: {branch} @ {_git(root, "rev-parse", "--short", "HEAD") or "?"}')
        dirty = [ln for ln in (_git(root, 'status', '--porcelain') or '').splitlines() if ln]
        lines += ['', f'## Dirty files ({len(dirty)})'] + [f'- {ln}' for ln in dirty[:50]]
        subjects = (_git(root, 'log', f'-{int(commits)}', '--format=%h %s') or '').splitlines()
        lines += ['', f'## Last {len(subjects)} commits'] + [f'- {s}' for s in subjects]
    else:
        lines.append('- git: not a repository')
    lines += ['', 'Resume: read LATEST.md in this folder if present, then continue.', '']
    out = root / DIR
    try:
        out.mkdir(exist_ok=True)
        target = out / f'auto-{now.strftime("%Y%m%d-%H%M%S")}.md'
        target.write_text('\n'.join(lines), encoding='utf-8')
    except OSError:
        return None
    _exclude(root)
    return target
