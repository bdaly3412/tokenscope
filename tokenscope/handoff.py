"""Deterministic handoff safety net: machine-derivable facts only. Stdlib, zero model calls, never prompts/replies.
Never executes git (or anything else): the repo state is read straight from files."""

import datetime
import os
import re
from pathlib import Path

DIR = '.hermes-handoff'
KEEP = 20
SKIP = {'node_modules', DIR}
_HEX = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')


def _read(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''


def _git_dir(root):
    """The git dir: a real .git directory, or a `gitdir:` file whose target lies inside root; else None."""
    g = root / '.git'
    if g.is_symlink():
        return None
    if g.is_dir():
        return g
    m = re.match(r'gitdir:\s*(.+)', _read(g)) if g.is_file() else None
    if not m:
        return None
    t = Path(os.path.realpath(root / m.group(1).strip()))
    return t if t.is_dir() and t.is_relative_to(root) else None


def _resolve(gd, ref):
    """Full hex sha of ref via loose ref file, else packed-refs; None if absent. Never leaves the git dir."""
    if not ref.startswith('refs/') or '..' in ref.split('/'):
        return None
    loose = _read(gd / ref)
    if _HEX.fullmatch(loose):
        return loose
    for ln in _read(gd / 'packed-refs').splitlines():
        sha, _, name = ln.partition(' ')
        if name == ref and _HEX.fullmatch(sha):
            return sha
    return None


def _head(root):
    """'branch @ sha7' or 'detached @ sha7' from file reads; None when not a readable repository."""
    gd = _git_dir(root)
    if gd is None:
        return None
    head = _read(gd / 'HEAD')
    if head.startswith('ref:'):
        ref = head[4:].strip()
        sha = _resolve(gd, ref)
        return f'{ref.removeprefix("refs/heads/")} @ {sha[:7] if sha else "?"}'
    return f'detached @ {head[:7]}' if _HEX.fullmatch(head) else None


def _recent(root, n=10):
    """Names of the n newest files (by mtime) in root and its top two directory levels; skips hidden, symlinks."""
    found = []

    def walk(d, depth):
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.startswith('.') or e.name in SKIP or e.is_symlink():
                        continue
                    if e.is_file():
                        found.append((e.stat().st_mtime, os.path.relpath(e.path, root).replace(os.sep, '/')))
                    elif depth < 2 and e.is_dir():
                        walk(e.path, depth + 1)
        except OSError:
            pass
    walk(root, 0)
    return [name for _, name in sorted(found, reverse=True)[:n]]


def _prune(out):
    """Keep only the KEEP most recently modified auto-*.md files; symlinks are never touched."""
    try:
        files = sorted((p for p in out.glob('auto-*.md') if p.is_file() and not p.is_symlink()),
                       key=lambda p: (p.stat().st_mtime, p.name))
        for old in files[:-KEEP]:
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


def write_auto(cwd, now=None):
    """Write <cwd>/.hermes-handoff/auto-<timestamp>.md; return its Path, or None when cwd is not a directory,
    is the home dir or a filesystem root, or the output dir is a link leaving cwd."""
    root = Path(cwd)
    if not root.is_dir() or _unsafe_root(Path(os.path.realpath(root))):
        return None
    root = Path(os.path.realpath(root))
    now = now or datetime.datetime.now()
    head = _head(root)
    lines = ['# Auto handoff (machine-derived, no model)', '',
             f'- date: {now.isoformat(timespec="seconds")}', f'- cwd: {root}',
             f'- branch: {head}' if head else '- git: not a readable repository',
             '- git details omitted by design: the helper never executes git', '',
             '## Recently touched (newest first, by mtime)'] + [f'- {f}' for f in _recent(root)]
    lines += ['', 'Resume: read LATEST.md in this folder if present, then continue.', '']
    out = root / DIR
    try:
        if out.is_symlink():
            return None
        out.mkdir(exist_ok=True)
        if Path(os.path.realpath(out)) != root / DIR:
            return None
        target = out / f'auto-{now.strftime("%Y%m%d-%H%M%S")}.md'
        tmp = out / f'.{target.name}.{os.getpid()}.tmp'
        tmp.write_text('\n'.join(lines), encoding='utf-8')
        os.replace(tmp, target)
    except OSError:
        return None
    _exclude(root)
    _prune(out)
    return target
