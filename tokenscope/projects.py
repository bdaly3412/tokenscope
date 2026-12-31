"""Which project a session belongs to: a name to read and an identifier to compare. Rules and limits: docs/projects.md.

The identifier is a keyed hash of one folder: the main folder of the git repository that holds the session's folder, whichever
worktree or subfolder that is, else the session's own folder. No path is stored or shown. The key stays on this machine
(`project.key`), because an unkeyed hash of a path can be reversed by guessing. Only what writes to a home anyway makes it.

Reads `.git` and `commondir` and never runs git. A folder that is gone is known by its path alone.
"""

import hmac
import os
import posixpath
import re
import stat
import sys
from contextlib import suppress
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from .cachebust import KEY_BYTES, load_key

KEY_FILE = 'project.key'
SCHEME = b'project-1'  # bump when the folder of a project is chosen or written differently: old identifiers then compare with none
NO_PROJECT = 'no project (home folder)'
UNMATCHED = 'unmatched (session not found)'  # in no state.db and in no agent's files
WORKTREES = ('/.claude/worktrees/', '/.worktrees/')  # folders inside a repository that hold its worktrees
TAG = 8
_DRIVE = re.compile(r'[A-Za-z]:(/|$)')
_MAX_READ = 8192


class Project(NamedTuple):
    id: str | None     # None: no project
    name: str
    found: bool        # a repository or the folder itself is on this disk. If not, only its path is known
    gone: bool         # the session's own folder is not on this disk

    @property
    def sort(self):
        return self.name.lower(), self.name, self.id or ''


NONE = Project(None, NO_PROJECT, True, False)
MISSING = Project(None, UNMATCHED, True, False)


def key_dir(home):
    """Where the key of a Hermes home lies: beside the root's ledger, also for one of its profiles, which must agree."""
    home = Path(home)
    root = home.parent.parent
    if home.parent.name == 'profiles' and any((root / n).exists() for n in ('tokenscope', 'state.db', 'config.yaml')):
        home = root
    return home / 'tokenscope'


def make_key(home):
    """Create the key of `home` if it has none. For commands that write there anyway, never for a report. False when it cannot."""
    folder = key_dir(home)
    try:
        return folder.is_dir() and load_key(folder, name=KEY_FILE) is not None
    except OSError:
        return False


def _plain(path):
    """A recorded path with forward slashes and no trailing one, or None. A backslash is a letter in a POSIX path."""
    if not isinstance(path, str) or not path.strip():
        return None
    if os.name == 'nt' or not path.startswith('/'):
        path = path.replace('\\', '/')
        if re.match(r'//\?/[A-Za-z]:', path):  # an extended-length Windows path
            path = path[4:]
    path = posixpath.normpath(path)
    return path + '/' if path.endswith(':') and _DRIVE.match(path) else path  # `C:` alone is the current folder of that drive


def _here(path):
    """Can this machine's disk hold the path? A network path is never touched: opening one a transcript names would sign in to
    whatever server it names."""
    return not path.startswith('//') and bool(_DRIVE.match(path) if os.name == 'nt' else path.startswith('/'))


def _join(folder, path):
    path = _plain(path)
    return path if path.startswith('/') or _DRIVE.match(path) else posixpath.normpath(f'{folder}/{path}')


def _first_line(path):
    """The first line of a small regular file, or None. It says whose worktree this is; nothing else is read."""
    with suppress(OSError, ValueError):
        if stat.S_ISREG(os.stat(path).st_mode):  # never open a pipe
            with open(path, 'rb') as f:
                return f.read(_MAX_READ).decode('utf-8', 'surrogateescape').split('\n', 1)[0].strip() or None
    return None


class Folders:
    """The projects of one report's sessions. Each folder is looked at once; `home` says whose key is used."""

    def __init__(self, home=None):
        self.home = home
        self._projects, self._main, self._spelt, self._reals = {}, {}, {}, {}

    @cached_property
    def _key(self):
        key = None
        if self.home is not None:
            with suppress(OSError):
                key = load_key(key_dir(self.home), create=False, name=KEY_FILE)
        return key, key or os.urandom(KEY_BYTES)

    @property
    def stable(self):
        """False when the home has no key yet: the identifiers then hold for this report only, and match no stored one."""
        return self._key[0] is not None

    @cached_property
    def key_id(self):
        return hmac.digest(self._key[1], b'key-id:' + SCHEME, 'sha256')[:4].hex()

    def public(self, project):
        """The identifier as reports give it: null while it holds for this report only."""
        return project.id if self.stable else None

    def stamp(self, project):
        """The identifier as it is stored: with the key it was made with, so that two of different keys are never compared."""
        return project.id and f'{self.key_id}:{project.id}'

    def current(self, stamp):
        return bool(stamp) and stamp.startswith(self.key_id + ':')

    def project(self, m, home_dir=None):
        """The Project of one session, from its metadata (sources.load_sessions)."""
        if m is None:
            return MISSING
        if m.get('project') and not (m['root'] or m['cwd']):
            return self.named(m['project'])
        at = m['root'], m['cwd'], str(home_dir or Path.home())
        if at not in self._projects:
            self._projects[at] = self._of(*at)
        return self._projects[at]

    def named(self, name):
        """The Project of a session whose source names it and gives no folder, as SDK events may. Of a name with slashes the last part
        is shown, as of a folder; the identifier is that of the whole name."""
        return Project(self._hash(f'name\0{name}'), name.rstrip('/').rpartition('/')[2] or name, True, False)

    def _hash(self, text):
        return hmac.digest(self._key[1], f'{SCHEME.decode()}\0{text}'.encode('utf-8', 'surrogatepass'), 'sha256')[:6].hex()

    def _of(self, root, cwd, home):
        home = self._spell(self._real(_plain(home)))
        at_home = lambda p: self._spell(self._real(p)) == home  # noqa: E731
        path = next((p for p in (_plain(root), _plain(cwd)) if p and not at_home(p)), None)
        if path is None:
            return NONE
        path = self._real(path)
        gone = not (_here(path) and self._exists(path))
        folder = self._repository(path, home)
        found = folder is not None or not gone
        if folder is None:  # no repository on disk: the path itself may say that it is a worktree
            mark = min((m for m in WORKTREES if m in path), key=path.index, default=None)
            head = mark and path[:path.index(mark)]
            if head and not at_home(head):
                folder, path = self._repository(head, home), head
        folder = folder or path
        return Project(self._hash(self._spell(folder)), posixpath.basename(folder) or folder, found, gone)

    @staticmethod
    def _exists(path):
        try:
            return os.path.exists(path)
        except ValueError:
            return False

    def _real(self, path):
        """`path` without links, as far as it exists."""
        if path not in self._reals:
            real = path
            if _here(path):
                with suppress(OSError, ValueError):
                    real = _plain(os.path.realpath(path))
            self._reals[path] = real
        return self._reals[path]

    def _repository(self, path, home):
        """The main folder of the repository that holds `path`, or None. One in the home folder itself (dotfiles) is not a
        project, or every folder below it would be the same one."""
        if not _here(path):
            return None
        while self._spell(path) != home:
            if path not in self._main:
                self._main[path] = self._main_folder(path)
            if self._main[path]:
                return self._main[path] if self._spell(self._main[path]) != home else None
            up = posixpath.dirname(path)
            if up in ('', path):
                return None
            path = up
        return None

    def _main_folder(self, folder):
        """The main folder of the repository whose top this is, or None when it is not one."""
        git = f'{folder}/.git'
        try:
            if stat.S_ISDIR(os.stat(git).st_mode):
                return folder
        except (OSError, ValueError):
            return None
        said = re.fullmatch(r'gitdir:\s*(.+)', _first_line(git) or '')
        if not said:
            return None
        own = _join(folder, said[1])
        common = _here(own) and _first_line(f'{own}/commondir')
        if common:
            common = _join(own, common)
        elif tail := re.fullmatch(r'(.+)/worktrees/[^/]+', own):  # the repository is gone or elsewhere, but its place is named
            common = tail[1]
        else:
            return folder  # a submodule, or a repository kept outside its folder
        # /repo/.git, or a bare /repo/.bare, is kept in the main folder; a bare /srv/repo.git is the main folder
        return self._real(posixpath.dirname(common) if posixpath.basename(common).startswith('.') else common)

    def _spell(self, path):
        """`path` with capitals folded where the filesystem does not tell them apart, and only there."""
        if _DRIVE.match(path) or path.startswith('//'):  # Windows, whichever machine reads it
            return path.lower()
        return self._folded(path)[0]

    def _folded(self, path):
        """(the spelling, whether capitals are folded here). What cannot be tried, as in a folder that is gone, goes by its
        parent."""
        if path not in self._spelt:
            up, name = posixpath.split(path)
            if up == path or not name:
                self._spelt[path] = path, sys.platform == 'darwin'
            else:
                above, folds = self._folded(up) if up else ('', False)
                folds = self._folds(up, name, folds)
                self._spelt[path] = f"{above.rstrip('/')}/{name.lower() if folds else name}" if up else name, folds
        return self._spelt[path]

    @staticmethod
    def _folds(up, name, otherwise):
        other = ''.join(c.swapcase() if c.isascii() else c for c in name)
        if other == name or not _here(up):
            return otherwise
        try:
            here = os.lstat(f'{up}/{name}')
        except (OSError, ValueError):
            return otherwise
        try:
            return os.path.samestat(here, os.lstat(f'{up}/{other}'))
        except (OSError, ValueError):
            return False


class Sessions(dict):
    """What sources.load_sessions returns: {session id: metadata}, and the Folders that tell the sessions' projects."""

    def __init__(self, home):
        super().__init__()
        self.folders = Folders(home)


_LOOSE = Folders()


def of(meta):
    """The Folders of a sources.load_sessions result. Metadata from anywhere else has none, and no key."""
    return getattr(meta, 'folders', None) or _LOOSE


def labels(found):
    """{identifier: what to show} for the projects of one report: the name, with the start of its identifier when another
    project has that name too."""
    found, names = {p.id: p for p in sorted(found, key=lambda p: p.sort, reverse=True) if p.id}, {}
    for p in found.values():
        names[p.name.lower()] = names.get(p.name.lower(), 0) + 1
    return {p.id: p.name if names[p.name.lower()] == 1 else f'{p.name}~{p.id[:TAG]}' for p in found.values()}


def match(name, found):
    """The projects that `name` stands for: `app~3f9a1c2b` is one of them, `app` is every one of that name, in this spelling
    if there is one."""
    found = {p.id: p for p in found if p.id}.values()
    base, _, tag = name.rpartition('~')
    return ([p for p in found if p.name == name]
            or [p for p in found if base and len(tag) == TAG and p.id.startswith(tag.lower()) and p.name.lower() == base.lower()]
            or [p for p in found if p.name.lower() == name.lower()])


def notes(d):
    """What a projects_report could not know, as lines of text."""
    out = []
    if n := d['path_only_sessions']:
        out.append(f'{n} sessions ran in folders that are not on this disk (any more): they are known by path alone, so a removed '
                   'worktree can be listed as a project of its own')
    if any('~' in p['project'] and p['project_id'] is None for p in d['projects']):
        out.append('the letters after ~ hold for this report only: this home has no project key yet (`tokenscope history update` makes one)')
    return out
