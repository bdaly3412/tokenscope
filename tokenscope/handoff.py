"""Deterministic handoff safety net: machine-derivable facts only. Stdlib, zero model calls, never prompts/replies.
Never executes git (or anything else): the repo state is read straight from files."""

import datetime
import os
import re
import stat
import tempfile
from pathlib import Path

DIR = '.hermes-handoff'
KEEP = 20
MAX_SCAN = 2000
MAXLEN = 120
SKIP = {'node_modules', DIR}
_HEX = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
_REF = re.compile(r'refs/[A-Za-z0-9._/-]+')
_CTRL = re.compile('[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029\\u202a-\\u202e\\u2066-\\u2069]')
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_BIN = getattr(os, 'O_BINARY', 0)


def _clean(v):
    """Model-facing text: control chars (incl newlines) become '?', capped at MAXLEN."""
    return _CTRL.sub('?', str(v))[:MAXLEN]


def _is_junction(e):
    return bool(getattr(e, 'is_junction', lambda: False)())


def _is_link(p):
    p = str(p)
    return os.path.islink(p) or getattr(os.path, 'isjunction', lambda _: False)(p)


def _open_regular(path, flags, mode=0o644):
    """fd for a regular file opened without following a final symlink or blocking on a FIFO; else None."""
    if not _NOFOLLOW and _is_link(path):  # no O_NOFOLLOW (Windows): best-effort pre-check
        return None
    try:
        fd = os.open(str(path), flags | _NOFOLLOW | getattr(os, 'O_NONBLOCK', 0) | _BIN, mode)
    except OSError:
        return None
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _read(path, cap=4096):
    """Text of a regular, non-symlink file of at most cap bytes; '' when unreadable, special or oversize."""
    fd = _open_regular(path, os.O_RDONLY)
    if fd is None:
        return ''
    try:
        with os.fdopen(fd, 'rb') as f:
            data = f.read(cap + 1)
    except OSError:
        return ''
    return '' if len(data) > cap else data.decode('utf-8', errors='replace').strip()


def _git_dir(root):
    """The git dir: a real .git directory, or a `gitdir:` file whose target lies inside root; else None."""
    g = root / '.git'
    if _is_link(g):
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
    if not _REF.fullmatch(ref) or '..' in ref.split('/'):
        return None
    real = os.path.realpath(gd)
    try:
        if os.path.commonpath([real, os.path.realpath(gd / ref)]) != real:
            return None
    except ValueError:
        return None
    loose = _read(gd / ref)
    if _HEX.fullmatch(loose):
        return loose
    for ln in _read(gd / 'packed-refs', 1 << 20).splitlines():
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
        return f'{_clean(ref.removeprefix("refs/heads/"))} @ {sha[:7] if sha else "?"}'
    return f'detached @ {head[:7]}' if _HEX.fullmatch(head) else None


def _recent(root, n=10):
    """Names of the n newest files (by mtime) in root and its top two directory levels; skips hidden, symlinks,
    junctions; scans at most MAX_SCAN entries."""
    found, seen = [], [0]

    def walk(d, depth):
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.startswith('.') or e.name in SKIP or e.is_symlink() or _is_junction(e):
                        continue
                    seen[0] += 1
                    if seen[0] > MAX_SCAN:
                        return
                    if e.is_file():
                        found.append((e.stat().st_mtime, os.path.relpath(e.path, root).replace(os.sep, '/')))
                    elif depth < 2 and e.is_dir():
                        walk(e.path, depth + 1)
        except OSError:
            pass
    walk(root, 0)
    return [_clean(name) for _, name in sorted(found, reverse=True)[:n]]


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
    """Add DIR to this clone's .git/info/exclude (never a tracked file), only when .git is a real directory
    and exclude is a regular, non-symlink file. Appends the single line only if absent."""
    git = root / '.git'
    info = git / 'info'
    if _is_link(git) or not git.is_dir() or _is_link(info):
        return
    try:
        info.mkdir(exist_ok=True)
        fd = _open_regular(info / 'exclude', os.O_RDWR | os.O_APPEND | os.O_CREAT)
        if fd is None:
            return
        with os.fdopen(fd, 'r+b') as f:
            f.seek(0)
            raw = f.read((1 << 20) + 1)
            if len(raw) > 1 << 20:
                return
            if DIR not in raw.decode('utf-8', errors='replace').splitlines():
                f.write((b'' if not raw or raw.endswith(b'\n') else b'\n') + DIR.encode() + b'\n')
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
             f'- date: {now.isoformat(timespec="seconds")}', f'- cwd: {_clean(root)}',
             f'- branch: {head}' if head else '- git: not a readable repository',
             '- git details omitted by design: the helper never executes git', '',
             '## Recently touched (newest first, by mtime)'] + [f'- {f}' for f in _recent(root)]
    lines += ['', 'Resume: read LATEST.md in this folder if present, then continue.', '']
    out = root / DIR
    tmp = None
    try:
        if _is_link(out):
            return None
        out.mkdir(exist_ok=True)
        if _is_link(out) or Path(os.path.realpath(out)) != root / DIR:
            return None
        target = out / f'auto-{now.strftime("%Y%m%d-%H%M%S")}.md'
        if _is_link(target):
            return None
        fd, tmp = tempfile.mkstemp(dir=out, prefix='.auto-', suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        os.replace(tmp, target)
        tmp = None
    except OSError:
        return None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    _exclude(root)
    _prune(out)
    return target
