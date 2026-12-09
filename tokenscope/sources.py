"""Read-only loaders over every Hermes profile (ledgers + state.db). Fail soft; never emits prompts or replies."""

import hashlib
import json
import os
import re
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
                q = "SELECT * FROM requests WHERE outcome = 'success' AND started_at IS NOT NULL" + (
                    ' AND started_at >= ?' if since is not None else '')
                rows += [dict(r, profile=name) for r in db.execute(q, (since,) if since is not None else ())]
        except (OSError, sqlite3.Error):
            continue
    rows.sort(key=lambda r: r['started_at'] or 0)
    return rows


def latest_main(home, only=None):
    """Most recent successful main-call row across profiles (SQL ORDER BY/LIMIT per profile), or None."""
    best = None
    for name, d in profile_dirs(home, only):
        try:
            with reader(d / 'tokenscope' / 'ledger.sqlite3') as db:
                if db is None:
                    continue
                r = db.execute("SELECT * FROM requests WHERE outcome = 'success' AND kind = 'main' AND session_id IS NOT NULL "
                               'AND started_at IS NOT NULL ORDER BY started_at DESC LIMIT 1').fetchone()
        except (OSError, sqlite3.Error):
            continue
        if r and (best is None or r['started_at'] > best['started_at']):
            best = dict(r, profile=name)
    return best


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


_ENV = re.compile(r'[A-Za-z_]\w*=\S*$')


def command_family(command):
    """First executable word of a shell command (basename, lower-case, no .exe), else 'other'. Skips leading
    `cd X &&`/`;` and VAR=val prefixes so `cd repo && cce search` is 'cce'. Only the family is ever kept."""
    if not isinstance(command, str):
        return 'other'
    toks = re.split(r'(\s+|&&|;)', command.strip())
    toks = [t for t in toks if t and not t.isspace()]
    i = 0
    while i < len(toks):
        if toks[i] == 'cd' :  # skip `cd <dir>` and its separator
            while i < len(toks) and toks[i] not in ('&&', ';'):
                i += 1
            i += 1
        elif toks[i] in ('&&', ';') or _ENV.match(toks[i]):
            i += 1
        else:
            break
    if i >= len(toks):
        return 'other'
    name = toks[i].strip('\'"').replace('\\', '/').rsplit('/', 1)[-1].lower()
    name = name[:-4] if name.endswith('.exe') else name
    return name if re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,30}', name) else 'other'


_PATHISH = re.compile(r'\b[\w-]{1,60}\.[A-Za-z]{1,6}\b')   # file-name-like tokens (basenames only)
_IDISH = re.compile(r'\b(?=[\w-]{0,80}\d)[\w-]{10,80}\b')  # id-like: long, has a digit (bounded: no backtracking blowup)


def distinctive(text, cap=5000):
    """Up to `cap` lower-cased file names / id-like tokens in text (used in-process only, never output)."""
    found = {t.lower() for rx in (_PATHISH, _IDISH) for t in rx.findall(text[:400_000]) if len(t) >= 6}
    return sorted(found, key=len, reverse=True)[:cap]


_WORD = re.compile(r'[\w-]+(?:\.[\w-]+)*')


def _words(text):
    return set(_WORD.findall(text))


def _unreferenced(content, later_words):
    """True/False/None. None = no distinctive identifiers, so no judgement (conservative). Whole-token match:
    'a.py' does not match 'data.py'."""
    ids = distinctive(content or '')
    if len(ids) < 3:
        return None
    return not any(i in later_words for i in ids)


def load_tool_results(home, only=None, since=None, big_tokens=20_000):
    """One dict per tool result: session, tool, chars, ts, later_calls (assistant turns after it, stopping at a
    detected compression summary), bounded (such a boundary exists), path (read_file basename), unreferenced
    (heuristic, results >= big_tokens only: no later assistant text/tool args shares a distinctive identifier).
    Content is measured/compared in-process, never returned."""
    out = []
    for _, db in _each_state(home, only):
        try:
            args, fams = {}, {}  # tool_call id -> path argument (read_file) / command family (terminal)
            for tc, in db.execute("SELECT tool_calls FROM messages WHERE role='assistant' AND tool_calls IS NOT NULL"):
                try:
                    for call in json.loads(tc):
                        fn = call.get('function') or {}
                        if fn.get('name') == 'terminal':
                            a = fn.get('arguments')
                            a = json.loads(a or '{}') if isinstance(a, str) else a
                            fam = command_family((a or {}).get('command') if isinstance(a, dict) else None)
                            for key in (call.get('id'), call.get('call_id')):
                                fams[key] = fam
                        if fn.get('name') == 'read_file':
                            path = (json.loads(fn.get('arguments') or '{}') or {}).get('path')
                            if isinstance(path, str):
                                for key in (call.get('id'), call.get('call_id')):
                                    args[key] = path.replace('\\', '/')
                except (ValueError, TypeError, AttributeError):
                    continue
            cols = {r[1] for r in db.execute('PRAGMA table_info(messages)')}
            flag = '_compressed_summary' if '_compressed_summary' in cols else '0'
            act = 'active = 1' if 'active' in cols else '1 = 1'  # older schemas have no active column
            seq = {}
            for sid, role, name, cid, n, ts, mid, summ in db.execute(
                    f"SELECT session_id, role, tool_name, tool_call_id, length(content), timestamp, id, {flag} FROM messages "
                    f"WHERE {act} AND (role IN ('tool','assistant') OR {flag} = 1) ORDER BY session_id, timestamp, id"):
                seq.setdefault(sid, []).append(('boundary' if summ else role, name, cid, n or 0, ts, mid))
            big = {sid for sid, items in seq.items() if any(r == 'tool' and n // 4 >= big_tokens for r, _, _, n, *_ in items)}
            atext = {}
            for sid in big:
                for mid, c, tc in db.execute(f"SELECT id, content, tool_calls FROM messages WHERE session_id=? AND role='assistant' "
                                             f"AND {act}", (sid,)):
                    atext[mid] = _words(((c or '') + ' ' + (tc or '')).replace('\\\\', '/').replace('\\', '/').lower())
            unref = {}  # (sid, index) -> bool|None; later words accumulate once per session, newest first
            for sid in big:
                later, seen = set(), False
                for k in range(len(seq[sid]) - 1, -1, -1):
                    role, _, _, n, _, mid = seq[sid][k]
                    if role == 'assistant':
                        later |= atext.get(mid, set())
                        seen = True
                    elif role == 'tool' and n // 4 >= big_tokens:
                        content = db.execute('SELECT content FROM messages WHERE id=?', (mid,)).fetchone()[0]
                        unref[sid, k] = _unreferenced(content, later) if seen else None
            for sid, items in seq.items():
                for k, (role, name, cid, n, ts, mid) in enumerate(items):
                    if role != 'tool' or not name or (since is not None and (ts or 0) < since):
                        continue
                    rest = items[k + 1:]
                    cut = next((j for j, it in enumerate(rest) if it[0] == 'boundary'), None)
                    later = sum(it[0] == 'assistant' for it in (rest if cut is None else rest[:cut]))
                    row = dict(session=sid, tool=name, chars=n, ts=ts, later_calls=later, bounded=cut is not None,
                               path=args.get(cid))
                    if name == 'terminal':
                        row['family'] = fams.get(cid, 'other')
                    if n // 4 >= big_tokens:
                        row['unreferenced'] = unref.get((sid, k))
                    out.append(row)
        except sqlite3.Error:
            continue
    return out


def load_config(home):
    """Optional read-only <home>/tokenscope/limits.json: {"routes": {route: {"5h": n, "week": n}},
    "multipliers": {model-substring: x}}. Missing/invalid => {} (limits stay 'unknown', never guessed)."""
    try:
        cfg = json.loads((Path(home) / 'tokenscope' / 'limits.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(cfg, dict):
        return {}
    # wrongly typed entries are dropped, so their limit stays 'unknown'
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
    mult, routes = cfg.get('multipliers'), cfg.get('routes')
    return {'multipliers': {k: v for k, v in mult.items() if num(v)} if isinstance(mult, dict) else {},
            'routes': ({r: {k: v for k, v in lim.items() if num(v)} for r, lim in routes.items() if isinstance(lim, dict)}
                       if isinstance(routes, dict) else {})}
