"""Bring the ledgers of Claude Code, Codex and OpenCode up to date before a report, the dashboard or an MCP tool shows them
(docs/commands.md, "Automatic update").

``update`` looks for files that changed since the last ingest and, when there are any, starts one detached ingest of only
those and waits LIMIT seconds for it at most. It never raises and never fails the report: what it could not do is a
``state`` with the time the agent was last brought up to date. A slow ingest goes on by itself, so the next report has it.

- Only an agent whose ledger notes an ingest from the folder in use now (``read`` in ``sdk.file_meta``). One of a version that
  noted nothing is taken for one only when each of its sessions is in that folder and the home is the one in use. A demo, a ledger
  filled by the SDK, OTLP or Hermes, a copied home and one filled from another folder are left exactly as they are.
- The lock is the one of ``tokenscope hook`` (hookrun.py). ``<agent>.auto`` beside it is JSON: when the last run started, how
  it ended, and when nothing new was last found.
- TOKENSCOPE_AUTO_INGEST=0 or ``--no-ingest`` switches it off.
"""

import json
import os
import sqlite3
import stat
import sys
import threading
import time
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path

from . import claudecode, codex, core, hookrun, opencode, sdk, sources

SWITCH = 'TOKENSCOPE_AUTO_INGEST'
LIMIT = 2.0  # seconds a report waits at most; docs/commands.md has the measurements behind it
WAIT = 60.0  # the same for a command whose exit code or kept result is the answer (`decides`)
PAUSE = hookrun.DEBOUNCE_SECONDS
DAY = 86400
AGENTS = {'claude-code': ('Claude Code', claudecode, 'CLAUDE_CONFIG_DIR'), 'codex': ('Codex', codex, 'CODEX_HOME'),
          'opencode': ('OpenCode', opencode, 'OPENCODE_DATA_DIR')}
# What a report says beside the time, by state. 'updated' and 'current' (nothing new, or looked less than PAUSE ago) need no words.
WHY = {
    'off': 'automatic update is off',
    'running': 'still being brought up to date in the background; its newest calls are missing until that ends. Look again in a moment, '
               'or run `tokenscope ingest {agent}`, which returns when all is read',
    'busy': 'another ingest is running; look again when it has ended',
    'failed': 'the automatic update failed; `tokenscope ingest {agent}` says why',
    'unreadable': 'some of its files could not be read; `tokenscope ingest {agent}` counts them',
    'read_only': 'the TokenScope folder cannot be written',
    'ledger_unreadable': 'its ledger could not be read; `tokenscope health` checks it',
    'missing': 'its folder was not found',
    'other_folder': 'its calls came from another folder than the one in use now. Set {variable}, or run `tokenscope ingest {agent}` '
                    'to use this one',
    'unlinked': 'run `tokenscope ingest {agent}` once: it is not known which folder its calls came from',
}
TROUBLE = ('running', 'busy', 'failed', 'unreadable', 'read_only', 'ledger_unreadable')  # what went wrong in this run, said even beside JSON

# Commands that report usage and so bring it up to date first. docs/commands.md says why the others do not.
REPORTS = {'today', 'week', 'models', 'sessions', 'session', 'trend', 'tools', 'projects', 'waste', 'windows', 'whatif', 'compress-audit',
           'anomalies', 'latency', 'context', 'profile', 'optimise', 'composition', 'history', 'report', 'check', 'outcomes',
           'counterfactual'}
NESTED = {'budgets': {'suggest'}, 'experiment': {'report', 'stop', 'link'}, 'route': {'simulate', 'recommend'}, 'task': {'show'}}
WAITS = {'check', 'anomalies', 'budgets', 'experiment', 'route'}  # they take --wait, and wait by themselves when `decides`
EVERY_PROFILE = {'outcomes', 'counterfactual', 'anomalies', 'optimise', 'optimize'}  # --profile does not limit all they read


def enabled():
    return os.environ.get(SWITCH) != '0'


def _files(agent, root):
    return claudecode.transcripts(root) if agent == 'claude-code' else codex.session_files(root, Counter())


def _sessions(agent, root, wanted):
    """Whether the folder holds every one of these sessions: agents name them at random, so no other folder does."""
    if agent == 'opencode':
        found = set()
        for path in opencode.databases(root, Counter()):
            with closing(opencode._ro(path)) as db:
                found.update(r[0] for r in db.execute('SELECT DISTINCT session_id FROM session_message'))
    elif agent == 'codex':  # a rollout's name ends with its thread id
        found = {s for p in _files(agent, root) for s in codex.endings(p)}
    else:
        found = {p.stem for p in _files(agent, root)}
    return bool(wanted) and wanted <= found


def _changed(home, agent, root):
    """Whether the folder holds a file that is not in the ledger as it is now."""
    done = sdk.load_checkpoint(home, agent)
    if agent == 'opencode':
        found = opencode.marks(root, opencode.databases(root, Counter()))
    else:
        mark = codex.mark if agent == 'codex' else sdk.file_mark
        found = {sdk.file_key(p, root): mark(p) for p in _files(agent, root) if agent != 'codex' or codex.readable(p)}
    return any(done.get(key) != mark for key, mark in found.items())


class _Agent:
    CALLS = 'FROM requests WHERE event_id >= ? AND event_id < ?'

    def __init__(self, home, name, ledger):
        self.home, self.name, self.ledger = home, name, ledger
        self.root, self.state, self.updated_at = AGENTS[name][1].default_dir().absolute(), None, None
        self.folder = sdk.folder_id(home, name, self.root)
        self.range = (sdk.FILE_IDS[name], sdk.FILE_IDS[name][:-1] + '.')  # '.' follows '-'
        self.hooks = home / 'tokenscope' / 'hooks'
        self.lock, self.note = self.hooks / f'{name}.lock', self.hooks / f'{name}.auto'
        self.proc, self.waited, self.changed, self.ours = None, False, True, None
        self.blind = False  # the ledger could not be read just now
        self.ran = False  # an update that an earlier report started was still running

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
            if db is None:
                raise FileNotFoundError(self.ledger)
            read = sdk.file_meta(db).get('read')
            if type(read) is not dict or not read or not self.folder:
                self.state = 'unlinked'  # by a version that did not note the folder, or the key of the note is gone
                return db.execute(f'SELECT 1 {self.CALLS} LIMIT 1', self.range).fetchone() is not None
        if self.folder in read:
            times = [read[self.folder], self.noted().get('ok')]
        else:
            self.state, times = 'other_folder', read.values()
        now = time.time()
        self.updated_at = max((t for t in times if sdk.read_then(t, now) is not None), default=None)
        if self.state is None and not self.root.exists():
            self.state = 'missing'
        return True

    def seen(self):
        """look(), or `blind` when the ledger cannot be read. That may be over in a moment: on Windows an ingest that just ended or was
        killed can still have it open. The caller tries again; a ledger that is damaged or not ours to read has its state at once."""
        self.blind = False
        try:
            return self.look()
        except Exception as exc:  # noqa: BLE001
            self.blind = True
            if (not isinstance(exc, (OSError, sqlite3.Error)) or self.ledger.exists() and not os.access(self.ledger, os.R_OK)
                    or (getattr(exc, 'sqlite_errorcode', None) or 0) & 0xff in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)):
                self.state = 'ledger_unreadable'
            return True

    def link(self):
        """Whether every session of the calls read from files is in the folder in use now, so that they came from there."""
        with suppress(Exception):  # it stays unlinked
            with core.reader(self.ledger) as db:
                wanted = {r[0] for r in db.execute(f'SELECT DISTINCT session_id {self.CALLS} AND session_id IS NOT NULL', self.range)}
            self.ours = _sessions(self.name, self.root, wanted)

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
                self.seen()
                if not self.blind:
                    self.state = self.noted().get('result') or 'failed'
            return
        hookrun._state_dir(self.home)
        now = time.time()
        if not hookrun._acquire(self.lock, now):
            self.waited = True
            return
        try:
            if self.waited:  # whoever held the lock may have taken everything in
                self.seen()
                if self.blind:
                    return
                self.check()
                if not self.changed:
                    self.nothing_new(now)
                    return
            self.folder = self.folder or sdk.folder_id(self.home, self.name, self.root, create=True)
            self.write(tried=now)
            command = hookrun._python(hookrun._LOAD + 'from tokenscope.refresh import child; sys.exit(child(sys.argv[1:]))',
                                      'tokenscope.refresh')
            self.proc = hookrun._popen([*command, self.name, str(self.home), str(self.root), str(os.getpid())], self.hooks)
            with suppress(OSError):
                hookrun._hand_over(self.lock, self.proc.pid)
        finally:
            if self.proc is None:
                hookrun._release(self.lock)


def _agents(home, only, until):
    """The agents of the home whose ledgers were filled from files, looked at. One whose ledger cannot be read, tried again until
    then, is among them and says so: left out, it would pass for up to date."""
    for name, directory in sources.profile_dirs(home, only):
        ledger, agent = directory / 'tokenscope' / 'ledger.sqlite3', name.removeprefix('agent:')
        if name == agent or agent not in AGENTS or not ledger.is_file():
            continue
        found = _Agent(home, agent, ledger)
        while filled := found.seen():
            if not found.blind or found.state == 'ledger_unreadable':
                break
            if time.monotonic() >= until:
                found.state = 'ledger_unreadable'
                break
            found.state = None
            time.sleep(0.02)
        if filled:
            yield found


def update(home, only=None, *, on=None, force=False, limit=None, longer=None):
    """Bring the agents of ``home`` up to date and return [{agent, label, state, updated_at, note}], one for each agent whose
    ledger was filled from its files. ``force``: also when that was done less than PAUSE ago. ``on`` False only looks. ``longer``:
    asked once, with the labels of the agents that are not done when the limit is over; returns the seconds to wait in all."""
    began, now = time.monotonic(), time.time()
    deadline, half = (began + (LIMIT if limit is None else limit) / d for d in (1, 2))
    home = Path(home).absolute()
    try:
        agents = list(_agents(home, only, half))
    except Exception:  # noqa: BLE001 - never the reason a report fails
        return []
    todo, on = [], enabled() if on is None else on
    own = on and os.path.realpath(home) == os.path.realpath(sources.hermes_home())  # another one may be a copy
    for a in agents:
        linking = a.state == 'unlinked' and own
        if linking:
            a.state = None
        if a.state is None and not on:
            a.state = 'off'
        if a.state is None and not force:
            a.rest(now)
            if longer and a.state in TROUBLE:  # what a report was content with is no answer: see it through
                a.ran, a.state = a.state == 'running', None
        if a.state is None:
            todo.append((a, linking, threading.Thread(target=a.link if linking else a.check, daemon=True)))
            todo[-1][2].start()
    waiting = []
    for a, linking, thread in todo:  # listing a very large or slow folder must not hold the report: the ingest then does it
        thread.join(max(0, half - time.monotonic()))
        due = a.updated_at is None or now - a.updated_at >= DAY  # once a day in any case: calls past their time are deleted
        if linking and not a.ours:
            a.state = 'unlinked'
        elif thread.is_alive() or a.changed or due:
            waiting.append(a)
        else:
            a.nothing_new(now)
    pause = 0.01
    while waiting:
        for a in waiting:
            try:
                a.step()
            except OSError:
                a.state = 'read_only'
            except Exception:  # noqa: BLE001
                a.state = 'failed'
        waiting = [a for a in waiting if a.state is None]
        if not waiting:
            break
        if longer and time.monotonic() >= deadline:
            deadline, longer, pause = began + longer([AGENTS[a.name][0] for a in waiting]), None, 0.1
        if time.monotonic() >= deadline:
            break
        time.sleep(pause)
    for a in waiting:
        a.state = 'ledger_unreadable' if a.blind else 'running' if a.proc or a.ran else 'busy'
        if a.proc:  # the dashboard and the MCP server live on: a killed child nobody waits for looks alive, and so does its lock
            threading.Thread(target=a.proc.wait, daemon=True).start()
    return [entry(a) for a in agents]


def entry(a):
    label, _, variable = AGENTS[a.name]
    why = WHY.get(a.state)
    return dict(agent=f'agent:{a.name}', label=label, state=a.state, updated_at=a.updated_at,
                note=why.format(agent=a.name, variable=variable) if why else None)


def child(argv):
    """The detached ingest: ``<agent> <home> <folder> <pid of who started it>``. Reads the files that changed, notes how it
    ended, frees the lock."""
    name, home, root = argv[0], Path(argv[1]), Path(argv[2])
    started, result, a = time.time(), 'failed', None
    core.WRITER_TIMEOUT = LIMIT  # a person's ingest or a hook may hold the ledger for a moment
    try:
        a = _Agent(home, name, sdk.ledger_path(home, name))
        a.root, a.folder = root, sdk.folder_id(home, name, root, create=True)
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
            hookrun._release(a.lock, *argv[3:], wait=hookrun.RELEASE_WAIT_SECONDS)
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
    """``--no-ingest`` on every command that brings the data up to date, ``--wait`` on those whose exit code or result is kept."""
    def seconds(text):
        value = float(text)
        if not 0 <= value < 1e6:  # nor nan
            raise ValueError
        return value
    for name in {*REPORTS, *NESTED, 'dashboard', 'mcp'}:
        parser = commands.choices[name]
        for sub in ([p for a in parser._actions if type(a.choices) is dict for n, p in a.choices.items() if n in NESTED[name]]
                    if name in NESTED and name != 'budgets' else [parser]):
            sub.add_argument('--no-ingest', action='store_true',
                             help=f'show what is stored, without reading new agent files first ({SWITCH}=0 does it for every command)')
            if name in WAITS and not sub.prog.endswith((' report', ' simulate')):
                sub.add_argument('--wait', type=seconds, metavar='SECONDS',
                                 help=f'wait at most this long for new agent files to be read (default {WAIT:g} where the exit code or a kept '
                                      f'result depends on it, else {LIMIT:g}, which is also the least)')


def applies(args):
    name = 'optimise' if args.command == 'optimize' else args.command
    action = getattr(args, 'action', None) or getattr(args, 'route', None)
    if name == 'history':
        return action is None
    return name in REPORTS and action != 'inspect' or action in NESTED.get(name, ())


def decides(args):
    """Whether something goes by the exit code of this command, or it keeps what it finds: it then waits for the answer. A plain
    `check` does not: it passes on unknown, and is what fits a hook."""
    if args.command == 'anomalies':
        return args.fail_on_anomaly or bool(getattr(args, 'strict', False))
    return bool(args.command == 'check' and args.strict or args.command in ('budgets', 'route') and getattr(args, 'write', None)
                or args.command == 'experiment' and args.action in ('stop', 'link'))


def in_a_hook():
    """Whether an agent runs this as its hook or status line, which must not take long. Agents write JSON to the stdin of those,
    and no command here that updates first reads stdin, so it is still there. Claude Code also names the project in the environment."""
    if os.environ.get('CLAUDE_PROJECT_DIR'):
        return True
    with suppress(Exception):  # no stdin, or one that cannot be asked
        fd = sys.stdin.fileno()
        if not (stat.S_ISFIFO(mode := os.fstat(fd).st_mode) or stat.S_ISSOCK(mode)):
            return False
        if os.name == 'nt':
            import ctypes
            import msvcrt
            left = ctypes.c_ulong()
            return bool(ctypes.windll.kernel32.PeekNamedPipe(ctypes.c_void_p(msvcrt.get_osfhandle(fd)), None, 0, None, ctypes.byref(left), None)
                        and left.value)
        import fcntl
        import struct
        import termios
        return struct.unpack('i', fcntl.ioctl(fd, termios.FIONREAD, b'\0' * 4))[0] > 0
    return False


def patience(args):
    """``longer`` of update() for this command: None when it answers with what it has after LIMIT."""
    asked = getattr(args, 'wait', None)
    if asked is None and (not decides(args) or in_a_hook()) or asked is not None and asked <= LIMIT:
        return None

    def longer(labels):
        if asked is None and in_a_hook():  # its input may have come only now
            return 0
        most = WAIT if asked is None else asked
        print(f"tokenscope: waiting for the new files of {', '.join(labels)} to be read, {most:g} seconds at most (--wait)", file=sys.stderr, flush=True)
        return most
    return longer


def behind(args, until=None):
    """The entries of the agents whose newest usage this run could not read. A verdict, an exit code or a result that is kept
    must not be given without it; a figure is shown, and the line says how old it is. ``until``: the verdict is about calls before
    that time, so an agent read since then is not missing."""
    return [e for e in getattr(args, 'updates', ()) if e['state'] in TROUBLE and (until is None or e['updated_at'] is None or e['updated_at'] < until)]


def missing(entries):
    """Why there is no verdict without these agents and what to do about it. None when there are none."""
    return '; '.join(f"the newest usage of {e['label']} is missing ({e['note']})" for e in entries) or None


def around(args, run):
    """Bring the data up to date, run the report (which finds how that went in ``behind``), then say how old it is: in the text,
    or beside JSON and HTML on stderr when the update did not work."""
    only = None if args.command in EVERY_PROFILE | set(NESTED) else getattr(args, 'profile', None)
    try:
        told = update(sources.hermes_home(getattr(args, 'home', None)), only, on=enabled() and not args.no_ingest, longer=patience(args))
    except KeyboardInterrupt:
        print('tokenscope: stopped before an answer; the files are still read in the background', file=sys.stderr)
        return 130
    args.updates = told
    code = run()
    if getattr(args, 'json', False) or getattr(args, 'stdout', False):
        if bad := line([e for e in told if e['state'] in TROUBLE]):
            print(f'tokenscope: {bad}', file=sys.stderr)
    elif text := line(told):
        print(text)
    return code


if __name__ == '__main__':
    raise SystemExit(child(sys.argv[1:]))
