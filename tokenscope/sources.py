"""Read-only loaders over every Hermes profile (ledgers + state.db). Fail soft; never emits prompts or replies."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .core import reader

SKIP_PROFILES = {'ts-pilot'}  # disposable pilot fixture, not real usage


def sid8(session_id):
    return hashlib.sha256(str(session_id).encode()).hexdigest()[:8]


def hermes_home(arg=None):
    if arg:
        return Path(arg)
    if os.environ.get('TOKENSCOPE_HOME'):
        return Path(os.environ['TOKENSCOPE_HOME'])
    base = os.environ.get('LOCALAPPDATA')
    return Path(base) / 'hermes' if base else Path.home() / '.hermes'


def profile_dirs(home, only=None):
    """[(profile name, dir)]: 'default' is the home itself; others live in home/profiles/<name>."""
    out = [('default', home)] + [(p.name, p) for p in sorted((home / 'profiles').glob('*')) if p.is_dir()]
    return [(n, d) for n, d in out if n not in SKIP_PROFILES and (not only or n in only)]


def _ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def load_requests(home, only=None, since=None):
    """Successful ledger rows from all profiles, each tagged with 'profile'."""
    rows = []
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                q = "SELECT * FROM requests WHERE outcome = 'success'" + (' AND started_at >= ?' if since else '')
                rows += [dict(r, profile=name) for r in db.execute(q, (since,) if since else ())]
        except (OSError, sqlite3.Error):
            continue
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def _each_state(home, only=None):
    for name, d in profile_dirs(home, only):
        p = d / 'state.db'
        if p.exists():
            try:
                with closing(_ro(p)) as db:
                    yield name, db
            except (OSError, sqlite3.Error):
                continue


def load_sessions(home):
    """session_id -> dict(model, cwd, root, parent) merged over all state.db files (all profiles, unfiltered:
    delegation trees cross profiles)."""
    meta = {}
    for _, db in _each_state(home):
        try:
            for sid, model, cwd, root, parent in db.execute(
                    'SELECT id, model, cwd, git_repo_root, parent_session_id FROM sessions'):
                meta.setdefault(sid, dict(model=model, cwd=cwd, root=root, parent=parent))
        except sqlite3.Error:
            continue
    return meta


def load_tool_results(home, only=None, since=None):
    """One dict per tool result: session, tool, chars, ts, later_calls (assistant turns after it in the
    session), path (file argument for read_file, basename only). Content is measured, never returned."""
    out = []
    for _, db in _each_state(home, only):
        try:
            args = {}  # tool_call id -> basename of 'path' argument (read-type tools only)
            for tc, in db.execute("SELECT tool_calls FROM messages WHERE role='assistant' AND tool_calls IS NOT NULL"):
                try:
                    for call in json.loads(tc):
                        fn = call.get('function') or {}
                        if fn.get('name') == 'read_file':
                            path = (json.loads(fn.get('arguments') or '{}') or {}).get('path')
                            if isinstance(path, str):
                                for key in (call.get('id'), call.get('call_id')):
                                    args[key] = path.replace('\\', '/')
                except (ValueError, TypeError, AttributeError):
                    continue
            seq = {}
            for sid, role, name, cid, n, ts in db.execute(
                    "SELECT session_id, role, tool_name, tool_call_id, length(content), timestamp FROM messages "
                    "WHERE role IN ('tool','assistant') AND active = 1 ORDER BY session_id, timestamp, id"):
                seq.setdefault(sid, []).append((role, name, cid, n or 0, ts))
        except sqlite3.Error:
            continue
        for sid, items in seq.items():
            later = sum(r == 'assistant' for r, *_ in items)
            for role, name, cid, n, ts in items:
                if role == 'assistant':
                    later -= 1
                elif name and (since is None or (ts or 0) >= since):
                    out.append(dict(session=sid, tool=name, chars=n, ts=ts, later_calls=later, path=args.get(cid)))
    return out
