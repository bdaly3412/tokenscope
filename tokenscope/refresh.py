"""Bring the ledgers of Claude Code, Codex and OpenCode up to date before a report, the dashboard or an MCP tool shows them
(docs/commands.md, "Automatic update").

``update`` looks for files that changed since the last ingest and, when there are any, starts one detached ingest of only
those and waits LIMIT seconds for it at most. It never raises and never fails the report: what it could not do is a
``state`` with the time the agent was last brought up to date. A slow ingest goes on by itself, so the next report has it.

- Only an agent whose ledger notes an ingest from the folder in use now (``read`` in ``sdk.file_meta``). A demo, a ledger
  filled by the SDK, OTLP or Hermes, a copied home and one filled from another folder are left exactly as they are.
- The lock is the one of ``tokenscope hook`` (hookrun.py). ``<agent>.auto`` beside it is JSON: when the last run started, how
  it ended, and when nothing new was last found.
- TOKENSCOPE_AUTO_INGEST=0 or ``--no-ingest`` switches it off.
"""

import json
import os
import sqlite3
import sys
import threading
import time
from collections import Counter
from contextlib import suppress
from pathlib import Path

from . import claudecode, codex, core, hookrun, opencode, sdk, sources

SWITCH = 'TOKENSCOPE_AUTO_INGEST'
LIMIT = 2.0  # seconds a report waits at most; docs/commands.md has the measurements behind it
PAUSE = hookrun.DEBOUNCE_SECONDS
DAY = 86400
AGENTS = {'claude-code': ('Claude Code', claudecode, 'CLAUDE_CONFIG_DIR'), 'codex': ('Codex', codex, 'CODEX_HOME'),
          'opencode': ('OpenCode', opencode, 'OPENCODE_DATA_DIR')}
# What a report says beside the time, by state. 'updated' and 'current' (nothing new, or looked less than PAUSE ago) need no words.
WHY = {
    'off': 'automatic update is off',
    'running': 'still being brought up to date in the background; the newest calls show next time',
    'busy': 'another ingest is running',
    'failed': 'the automatic update failed; `tokenscope ingest {agent}` says why',
    'unreadable': 'some of its files could not be read',
    'read_only': 'the TokenScope folder cannot be written',
    'missing': 'its folder was not found',
    'other_folder': 'its calls came from another folder than the one in use now. Set {variable}, or run `tokenscope ingest {agent}` '
                    'to use this one',
    'unlinked': 'run `tokenscope ingest {agent}` once to have it brought up to date automatically',
}
TROUBLE = ('running', 'busy', 'failed', 'unreadable', 'read_only')  # what went wrong in this run, said even beside JSON

# Commands that report usage and so bring it up to date first. docs/commands.md says why the others do not.
REPORTS = {'today', 'week', 'models', 'sessions', 'trend', 'tools', 'projects', 'waste', 'windows', 'whatif', 'compress-audit',
           'anomalies', 'latency', 'context', 'profile', 'optimise', 'composition', 'history', 'report', 'check', 'outcomes',
           'counterfactual'}
NESTED = {'budgets': {'suggest'}, 'experiment': {'report', 'stop'}, 'route': {'simulate', 'recommend'}, 'task': {'show'}}
EVERY_PROFILE = {'outcomes', 'counterfactual', 'anomalies'}  # --profile does not limit all they read


def enabled():
    return os.environ.get(SWITCH) != '0'


def _changed(home, agent, root):
    """Whether the folder holds a file that is not in the ledger as it is now."""
    done, module = sdk.load_checkpoint(home, agent), AGENTS[agent][1]
    if module is opencode:
        found = opencode.marks(root, opencode.databases(root, Counter()))
    else:
        files = (claudecode.transcripts(root) if module is claudecode else
                 [p for p in codex.session_files(root, Counter()) if codex.readable(p)])
        found = {sdk.file_key(p, root): sdk.file_mark(p) for p in files}
    return any(done.get(key) != mark for key, mark in found.items())


class _Agent:
    def __init__(self, home, name, ledger):
        self.home, self.name, self.ledger = home, name, ledger
        self.root, self.state, self.updated_at = AGENTS[name][1].default_dir().absolute(), None, None
        self.folder = sdk.folder_id(home, name, self.root)
        self.hooks = home / 'tokenscope' / 'hooks'
        self.lock, self.note = self.hooks / f'{name}.lock', self.hooks / f'{name}.auto'
        self.proc, self.waited, self.changed = None, False, True

    def noted(self):
        try:
            data = json.loads(self.note.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if type(data) is dict and data.get('folder') == self.folder else {}

    def write(self, **more):
        hookrun._write(self.note, json.dumps({'folder': self.folder, 'ok': self.noted().get('ok'), **more}))

    def look(self):
        """Whether this ledger was filled from an agent's files. Sets the time it was last brought up to date, and the state
        when that rules out an update."""
        with core.reader(self.ledger) as db:
            read = sdk.file_meta(db).get('read')
            prefix = sdk.FILE_IDS[self.name]
            if type(read) is not dict or not read:
                self.state = 'unlinked'  # by a version that did not note the folder
                return db.execute('SELECT 1 FROM requests WHERE event_id >= ? AND event_id < ? LIMIT 1',
                                  (prefix, prefix[:-1] + '.')).fetchone() is not None
        if self.folder in read:
            times = [read[self.folder], self.noted().get('ok')]
        else:
            self.state, times = 'other_folder', read.values()
        self.updated_at = max((t for t in times if type(t) in (int, float)), default=None)
        if self.state is None and not self.root.exists():
            self.state = 'missing'
        return True

    def rest(self, now):
        """Settle the state without looking at the files when that was done less than PAUSE ago."""
        noted, recent = self.noted(), lambda t: type(t) in (int, float) and 0 <= now - t < PAUSE
        if recent(self.updated_at):
            self.state = 'current'
        elif recent(noted.get('tried')):
            self.state = noted.get('result') or ('running' if hookrun._lock_is_live(self.lock, now) else 'failed')

    def check(self):
        with suppress(Exception):  # it stays "changed", and the ingest finds out what is wrong
            self.changed = _changed(self.home, self.name, self.root)

    def nothing_new(self, now):
        self.state, self.updated_at = 'current', now
        with suppress(OSError):  # a home that cannot be written: this report knows it, the next one looks again
            hookrun._state_dir(self.home)
            self.write(ok=now)

    def step(self):
        """Start the ingest once the lock is free, then see whether it has ended."""
        if self.proc is not None:
            if self.proc.poll() is not None:
                self.look()
                self.state = self.noted().get('result') or 'failed'
            return
        hookrun._state_dir(self.home)
        now = time.time()
        if not hookrun._acquire(self.lock, now):
            self.waited = True
            return
        try:
            if self.waited:  # whoever held the lock may have taken everything in
                self.look()
                self.check()
                if not self.changed:
                    self.nothing_new(now)
                    return
            self.write(tried=now)
            command = hookrun._python(hookrun._LOAD + 'from tokenscope.refresh import child; sys.exit(child(sys.argv[1:]))',
                                      'tokenscope.refresh')
            self.proc = hookrun._popen([*command, self.name, str(self.home), str(self.root)], self.hooks)
            with suppress(OSError):
                hookrun._hand_over(self.lock, self.proc.pid)
        finally:
            if self.proc is None:
                self.lock.unlink(missing_ok=True)


def _agents(home, only):
    """The agents of the home whose ledgers were filled from files, looked at."""
    for name, directory in sources.profile_dirs(home, only):
        ledger, agent = directory / 'tokenscope' / 'ledger.sqlite3', name.removeprefix('agent:')
        if name == agent or agent not in AGENTS or not ledger.is_file():
            continue
        with suppress(OSError, sqlite3.Error):  # the report says itself that a ledger cannot be read
            found = _Agent(home, agent, ledger)
            if found.look():
                yield found


def update(home, only=None, *, on=None, force=False, limit=None):
    """Bring the agents of ``home`` up to date and return [{agent, label, state, updated_at, note}], one for each agent whose
    ledger was filled from its files. ``force``: also when that was done less than PAUSE ago. ``on`` False only looks."""
    began, now = time.monotonic(), time.time()
    deadline, half = (began + (LIMIT if limit is None else limit) / d for d in (1, 2))
    home = Path(home).absolute()
    try:
        agents = list(_agents(home, only))
    except Exception:  # noqa: BLE001 - never the reason a report fails
        return []
    todo = []
    for a in agents:
        if a.state is None and not (enabled() if on is None else on):
            a.state = 'off'
        if a.state is None and not force:
            a.rest(now)
        if a.state is None:
            todo.append((a, threading.Thread(target=a.check, daemon=True)))
            todo[-1][1].start()
    waiting = []
    for a, thread in todo:  # listing a very large or slow folder must not hold the report: the ingest then does it
        thread.join(max(0, half - time.monotonic()))
        due = a.updated_at is None or now - a.updated_at >= DAY  # once a day in any case: calls past their time are deleted
        if thread.is_alive() or a.changed or due:
            waiting.append(a)
        else:
            a.nothing_new(now)
    while waiting:
        for a in waiting:
            try:
                a.step()
            except OSError:
                a.state = 'read_only'
            except Exception:  # noqa: BLE001
                a.state = 'failed'
        waiting = [a for a in waiting if a.state is None]
        if not waiting or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    for a in waiting:
        a.state = 'running' if a.proc else 'busy'
    return [entry(a) for a in agents]


def entry(a):
    label, _, variable = AGENTS[a.name]
    why = WHY.get(a.state)
    return dict(agent=f'agent:{a.name}', label=label, state=a.state, updated_at=a.updated_at,
                note=why.format(agent=a.name, variable=variable) if why else None)


def child(argv):
    """The detached ingest: ``<agent> <home> <folder>``. Reads the files that changed, notes how it ended, frees the lock."""
    name, home, root = argv[0], Path(argv[1]), Path(argv[2])
    started, result, a = time.time(), 'failed', None
    core.WRITER_TIMEOUT = LIMIT  # a person's ingest or a hook may hold the ledger for a moment
    try:
        a = _Agent(home, name, sdk.ledger_path(home, name))
        a.root, a.folder = root, sdk.folder_id(home, name, root)
        from . import history

        with suppress(Exception):  # before an ingest deletes calls past their time; it never stops one
            history.update(home, [f'agent:{name}'], max_age=history.MAX_AGE)
        more = {} if name == 'codex' else {'changed': True}  # codex always goes by its checkpoint
        out = AGENTS[name][1].ingest(root, home, **more)
        result = 'unreadable' if any(out['skipped'].get(k) for k in sdk.UNREAD) else 'failed' if out.get('issues') else 'updated'
    except BaseException as exc:  # noqa: BLE001
        hookrun._log(home / 'tokenscope' / 'hooks', name, 'auto', type(exc).__name__)
    finally:
        if a is not None:
            with suppress(OSError):
                a.write(tried=started, result=result)
            hookrun._release(a.lock)
    return 0


# ---- saying it ---------------------------------------------------------------------------------------------------------

def _when(t, now):
    if t is None:
        return 'at an unknown time'
    age = max(0, now - t)
    ago = ('just now' if age < 60 else f'{int(age // 60)} min ago' if age < 5400 else f'{round(age / 3600)} h ago' if age < 2 * DAY
           else f'{round(age / DAY)} days ago')
    return f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(t))} ({ago})"


def line(entries, now=None):
    """One line on how old the data is, None for a home without such agents."""
    now = time.time() if now is None else now
    return 'Last brought up to date: ' + '; '.join(
        f"{e['label']} {_when(e['updated_at'], now)}" + (f", {e['note']}" if e['note'] else '') for e in entries) if entries else None


# ---- the command line ---------------------------------------------------------------------------------------------------

def add_flags(commands):
    """``--no-ingest`` on every command that brings the data up to date."""
    for name in {*REPORTS, *NESTED, 'dashboard', 'mcp'}:
        parser = commands.choices[name]
        for sub in ([p for a in parser._actions if type(a.choices) is dict for n, p in a.choices.items() if n in NESTED[name]]
                    if name in NESTED and name != 'budgets' else [parser]):
            sub.add_argument('--no-ingest', action='store_true',
                             help=f'show what is stored, without reading new agent files first ({SWITCH}=0 does it for every command)')


def applies(args):
    name = 'optimise' if args.command == 'optimize' else args.command
    action = getattr(args, 'action', None) or getattr(args, 'route', None)
    if name == 'history':
        return action is None
    return name in REPORTS and action != 'inspect' or action in NESTED.get(name, ())


def around(args, run):
    """Bring the data up to date, run the report, then say how old it is: in the text, or beside JSON and HTML on stderr when
    the update did not work."""
    only = None if args.command in EVERY_PROFILE | set(NESTED) else getattr(args, 'profile', None)
    told = update(sources.hermes_home(getattr(args, 'home', None)), only, on=enabled() and not args.no_ingest)
    code = run()
    if getattr(args, 'json', False) or getattr(args, 'stdout', False):
        if bad := line([e for e in told if e['state'] in TROUBLE]):
            print(f'tokenscope: {bad}', file=sys.stderr)
    elif text := line(told):
        print(text)
    return code


if __name__ == '__main__':
    raise SystemExit(child(sys.argv[1:]))
