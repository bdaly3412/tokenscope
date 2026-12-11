"""Deterministic handoff safety net: machine-derivable facts only. Stdlib, zero model calls, never prompts/replies."""

import datetime
import os
import subprocess
from pathlib import Path

DIR = '.hermes-handoff'
_HARD = ['-c', 'core.fsmonitor=', '-c', f'core.hooksPath={os.devnull}', '-c', 'protocol.ext.allow=never']
_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_OPTIONAL_LOCKS': '0', 'GIT_TERMINAL_PROMPT': '0'}
KEEP = 20


def _env():
    """Scrubbed copy of os.environ: every GIT_* var dropped (GIT_DIR, GIT_CONFIG_COUNT, ...), then our fixed ones."""
    return {**{k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}, **_ENV}


def _run(cwd, *args):
    try:
        return subprocess.run(['git', *_HARD, *args], cwd=cwd, capture_output=True, text=True, timeout=3, check=False,
                              shell=False, env=_env())
    except (OSError, subprocess.SubprocessError):
        return None


def _git(cwd, *args):
    """Hardened git: argv list, no shell, repo config cannot run code (fsmonitor/hooks/ext transport), 3s cap."""
    out = _run(cwd, *args)
    return out.stdout.strip() if out and out.returncode == 0 else None


def _status(cwd):
    """Porcelain status lines with every repo-configured filter driver neutralised; None if that cannot be ensured."""
    out = _run(cwd, 'config', '--local', '--name-only', '--get-regexp', r'^filter\.')
    if out is None or out.returncode not in (0, 1) or (out.returncode == 1 and out.stdout.strip()):
        return None  # 1 with no output = no filter.* keys
    names = {k[len('filter.'):].rsplit('.', 1)[0] for k in out.stdout.split() if k.count('.') >= 2}
    off = [a for n in sorted(names) for s in ('clean', 'smudge', 'process') for a in ('-c', f'filter.{n}.{s}=')]
    off += [a for n in sorted(names) for a in ('-c', f'filter.{n}.required=false')]
    res = _git(cwd, *off, '-c', f'core.attributesFile={os.devnull}', '-c', 'core.untrackedCache=false',
               'status', '--porcelain')
    return None if res is None else [ln for ln in res.splitlines() if ln]


def _prune(out):
    """Keep only the newest KEEP auto-*.md files (names embed the timestamp)."""
    try:
        for old in sorted(p for p in out.glob('auto-*.md') if p.is_file() and not p.is_symlink())[:-KEEP]:
            old.unlink()
    except OSError:
        pass


def _exclude(root):
    """Add DIR to this clone's .git/info/exclude (never a tracked file), only when .git is a real directory."""
    git = root / '.git'
    if git.is_symlink() or not git.is_dir():
        return
    p = git / 'info' / 'exclude'
    try:
        old = p.read_text(encoding='utf-8') if p.exists() else ''
        if DIR not in old.splitlines():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(old + ('' if not old or old.endswith('\n') else '\n') + DIR + '\n', encoding='utf-8')
    except OSError:
        pass


def _unsafe_root(real):
    return real == Path(real.anchor) or real == Path(os.path.realpath(Path.home()))


def write_auto(cwd, now=None, commits=5):
    """Write <cwd>/.hermes-handoff/auto-<timestamp>.md; return its Path, or None when cwd is not a directory,
    is the home dir or a filesystem root, or the output dir is a link leaving cwd."""
    root = Path(cwd)
    if not root.is_dir() or _unsafe_root(Path(os.path.realpath(root))):
        return None
    root = Path(os.path.realpath(root))
    now = now or datetime.datetime.now()
    branch = _git(root, 'rev-parse', '--abbrev-ref', 'HEAD')
    lines = ['# Auto handoff (machine-derived, no model)', '',
             f'- date: {now.isoformat(timespec="seconds")}', f'- cwd: {root}']
    if branch is not None:
        lines.append(f'- branch: {branch} @ {_git(root, "rev-parse", "--short", "HEAD") or "?"}')
        dirty = _status(root)
        if dirty is None:
            lines += ['', '## Dirty files (unavailable)']
        else:
            lines += ['', f'## Dirty files ({len(dirty)})'] + [f'- {ln}' for ln in dirty[:50]]
        subjects = (_git(root, 'log', f'-{int(commits)}', '--format=%h %s') or '').splitlines()
        lines += ['', f'## Last {len(subjects)} commits'] + [f'- {s}' for s in subjects]
    else:
        lines.append('- git: not a repository')
    lines += ['', 'Resume: read LATEST.md in this folder if present, then continue.', '']
    out = root / DIR
    try:
        if out.is_symlink():
            return None
        out.mkdir(exist_ok=True)
        if Path(os.path.realpath(out)) != root / DIR:
            return None
        target = out / f'auto-{now.strftime("%Y%m%d-%H%M%S")}.md'
        target.write_text('\n'.join(lines), encoding='utf-8')
    except OSError:
        return None
    _exclude(root)
    _prune(out)
    return target
