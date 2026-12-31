"""Small synthetic homes for tests/test_invariants.py: one scenario, written as the data of every agent TokenScope reads.

A scenario is a list of `Call`s. Hermes gets it through its hook payloads and a state.db, Claude Code, Codex and OpenCode as
their own native files, which are then ingested by the real command. So the adapters are under test too, and what a home
should hold is known from the scenario, never from TokenScope's own answer. Everything follows from the seed and the clock."""
import argparse
import contextlib
import io
import json
import os
import random
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from tokenscope import core, demo, mcpserver, webdash
from tokenscope.cli import build_parser, main

DAY = 86400
NOW = 1_800_000_000.0  # 2027-01-15 08:00 UTC; every home is written and read around this time, whatever the real clock says
LENGTH = 1  # seconds a call takes: one recorded by two agents is close enough in time to be found as a possible duplicate
INGESTED = ('claude-code', 'codex', 'opencode')
AGENTS = ('hermes', *INGESTED)
# what each agent calls the same tool; Codex really reads files through its shell, but then a read could not be compared
TOOLS = {'read': dict(hermes='read_file', codex='read_file', opencode='read', **{'claude-code': 'Read'}),
         'shell': dict(hermes='terminal', codex='exec_command', opencode='bash', **{'claude-code': 'Bash'}),
         'search': dict.fromkeys(AGENTS, 'mcp__docs__search')}


@dataclass(frozen=True)
class Call:
    """One model call. `at` is None for a call without a usable time; `out` is None when the provider did not say.
    `tool`: (what, file, characters of the result) of the one tool it asked for."""
    n: int
    session: str
    at: float
    cwd: str = '/work/app'
    fresh: int = 1000
    read: int = 0
    write: int = 0
    out: int = 100
    model: str = 'model-a'
    tool: tuple = None
    failed: bool = False
    kind: str = 'main'
    parent: str = None  # the session that started this one as a subagent; only Hermes records it here
    named: bool = True  # False: the call does not name its model, only the state.db of its session does (Hermes)


def scenario(seed, *, sessions=3, calls=6, days=5, spacing=600):
    """Ordinary work: sessions in two projects that grow, read files again, get one very large result, sit idle and write
    their cache again. Every call reports its usage and has a time inside the last `days` days."""
    rng, out = random.Random(seed), []
    for s in range(sessions):
        # evenly from `days` days ago to 8 hours ago, so that the last session ends inside the 24 hour window but not in the last hour
        # (whole seconds: not every agent records more)
        at, read = int(NOW - DAY / 3 - (days - 1) * DAY * (sessions - 1 - s) / max(1, sessions - 1)) + rng.randrange(1800), 0
        for i in range(calls):
            fresh, write = rng.randrange(200, 2000), rng.randrange(1000, 5000)
            if i == calls - 2:  # after an idle gap nothing is read from the cache and all of it is written again
                at, write, read = at + 3 * 3600, read + 40_000 + write, 0
            tool = (('read', 'src/main.py', rng.randrange(2000, 9000)) if i % 3 == 0 else ('shell', None, rng.randrange(200, 5000)))
            if i == 1:
                tool = ('search', None, rng.randrange(90_000, 120_000))
            out.append(Call(len(out), f'session-{seed}-{s}', at, f'/work/{"app" if s % 2 else "site"}', fresh, read, write,
                            rng.randrange(50, 900), f'model-{"ab"[s % 2]}', tool if i < calls - 1 else None))
            read += write + fresh
            at += spacing + rng.randrange(60)
    return out


def with_trouble(calls, seed):
    """The same work with what real records have: a call whose output was not reported, one without a time, one that names no
    session (only Hermes can record that), a failed one and an auxiliary one."""
    rng = random.Random(f'trouble {seed}')
    odd = rng.sample(range(len(calls)), 5)
    changes = (dict(out=None), dict(at=None), dict(session=None), dict(failed=True, out=None), dict(kind='auxiliary', tool=None))
    return [replace(c, **changes[odd.index(i)]) if i in odd else c for i, c in enumerate(calls)]


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def by_session(calls):
    out = {}
    for c in calls:
        out.setdefault(c.session, []).append(c)
    return out


def result_text(c):
    """The result of a call's tool, with names in it that nothing says again: a large one counts as never referenced."""
    line = f'unmentioned_{c.n}_a.log unmentioned_{c.n}_b.log unmentioned_{c.n}_c.log and some filler text\n'
    return (line * (c.tool[2] // len(line) + 1))[:c.tool[2]]


def arguments(c, agent):
    what, path, _ = c.tool
    if what == 'read':
        return {{'claude-code': 'file_path', 'opencode': 'filePath'}.get(agent, 'path'): f'{c.cwd}/{path}'}
    if what == 'search':
        return {'query': 'rules'}
    return {'cmd' if agent == 'codex' else 'command': 'git status'}


def possible(calls, agent):
    """The calls of a scenario that `agent` can record at all. Transcripts and rollouts hold answered calls of a session only."""
    return [c for c in calls if agent == 'hermes' or c.session and (agent == 'opencode' or not c.failed and c.kind == 'main')]


class Home:
    """A Hermes home with the agents' own folders beside it. Write calls, `ingest`, then ask. `now` is the time every module of
    the package reads: tests move it past the 7 and 35 day limits. Nothing outside `root` is read."""

    def __init__(self, root, now=NOW):
        self.root, self.home, self.now = Path(root), Path(root, 'home'), now
        self.dirs = {'claude-code': self.root / 'claude' / 'projects', 'codex': self.root / 'codex', 'opencode': self.root / 'opencode'}
        self.answers = {}
        self.home.mkdir(parents=True)

    @contextlib.contextmanager
    def world(self):
        env = dict(HOME=self.root, USERPROFILE=self.root, HERMES_HOME=self.home, CLAUDE_CONFIG_DIR=self.root / 'claude',
                   CODEX_HOME=self.dirs['codex'], OPENCODE_DATA_DIR=self.dirs['opencode'], XDG_DATA_HOME=self.root / 'none',
                   PATH='')  # `doctor` would run the tokenscope it finds there
        with mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()}), mock.patch('time.time', lambda: self.now):
            yield

    def forward(self, days):
        self.now += days * DAY

    # ---- writing -----------------------------------------------------------------------------------------------------

    def add(self, agent, calls, **kw):
        """The calls as `agent` records them: Hermes directly, the others as native files that `ingest` still has to read."""
        with self.world():
            getattr(self, '_' + agent.replace('-', '_'))(possible(calls, agent), **kw)
        return self

    def folder(self, profile='default'):
        return self.home if profile == 'default' else self.home / 'profiles' / profile

    def ledger(self, name='default'):
        agent = name.removeprefix('agent:')
        folder = self.folder(name) if agent == name else self.home / 'tokenscope' / 'agents' / agent
        return folder / 'tokenscope' / 'ledger.sqlite3'

    def _hermes(self, calls, profile='default'):
        folder = self.folder(profile)
        with closing(core.connect_writer(self.ledger(profile))) as db, core.writer_transaction(db):
            for c in calls:
                usage = dict(input_tokens=c.fresh, cache_read_tokens=c.read, cache_write_tokens=c.write, reasoning_tokens=0,
                             **({} if c.out is None else {'output_tokens': c.out}))
                hook = 'api_request_error' if c.failed else 'post_auxiliary_call' if c.kind == 'auxiliary' else 'post_api_request'
                core.insert(db, core.project(hook, dict(
                    api_request_id=f'request-{c.n}', session_id=c.session, provider='anthropic', model=c.model if c.named else None,
                    started_at=c.at, ended_at=c.at and c.at + LENGTH, usage=None if c.failed else usage,
                    **(dict(error_type='Timeout') if c.failed else {}))), core.retention_window())
        with closing(sqlite3.connect(folder / 'state.db')) as db:
            if not db.execute('SELECT 1 FROM sqlite_master').fetchone():
                db.executescript(demo.STATE + ';' + ';'.join(demo.STATE_INDEXES))
            for sid, mine in by_session(c for c in calls if c.session and c.at and c.kind == 'main' and not c.failed).items():
                db.execute('INSERT OR REPLACE INTO sessions VALUES (?, ?, ?, ?, ?)', (sid, mine[0].model, mine[0].cwd, mine[0].cwd, mine[0].parent))
                if mine[0].parent:
                    db.execute('INSERT OR IGNORE INTO sessions VALUES (?, ?, ?, ?, NULL)', (mine[0].parent, mine[0].model, mine[0].cwd, mine[0].cwd))
                for c in mine:
                    asked = c.tool and json.dumps([dict(id=f'call_{c.n}', function=dict(
                        name=TOOLS[c.tool[0]]['hermes'], arguments=json.dumps(arguments(c, 'hermes'))))])
                    db.execute('INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?, ?, ?, ?, ?)',
                               (sid, 'assistant', 'on it', asked, c.at + LENGTH))
                    if c.tool:
                        db.execute('INSERT INTO messages (session_id, role, content, tool_call_id, tool_name, timestamp) '
                                   "VALUES (?, 'tool', ?, ?, ?, ?)", (sid, result_text(c), f'call_{c.n}', TOOLS[c.tool[0]]['hermes'], c.at + LENGTH))
            db.commit()

    def _lines(self, path, lines, calls):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
        at = max((c.at for c in calls if c.at), default=NOW - DAY) + 60
        os.utime(path, (at, at))  # last written to when its last call ended: long enough ago that none counts as still streaming

    def _claude_code(self, calls, copy=''):
        """`copy`: a second file with the same responses, as resuming a session leaves one."""
        for sid, mine in by_session(calls).items():
            lines = []
            for c in mine:
                when = {} if c.at is None else {'timestamp': iso(c.at)}
                usage = dict(input_tokens=c.fresh, cache_read_input_tokens=c.read, cache_creation_input_tokens=c.write,
                             **({} if c.out is None else {'output_tokens': c.out}))
                asked = [dict(type='tool_use', id=f'tool_{c.n}', name=TOOLS[c.tool[0]]['claude-code'], input=arguments(c, 'claude-code'))] if c.tool else []
                lines.append(dict(type='assistant', sessionId=sid, cwd=c.cwd, requestId=f'request-{c.n}', **when,
                                  message=dict(id=f'message-{c.n}', model=c.model, usage=usage, content=[dict(type='text', text='on it'), *asked])))
                if c.tool:
                    lines.append(dict(type='user', sessionId=sid, cwd=c.cwd, **({} if c.at is None else {'timestamp': iso(c.at + LENGTH)}),
                                      message=dict(content=[dict(type='tool_result', tool_use_id=f'tool_{c.n}', content=result_text(c))])))
            self._lines(self.dirs['claude-code'] / f'-work-folder{copy}' / f'{sid}.jsonl', lines, mine)

    def _codex(self, calls, copy=''):
        for sid, mine in by_session(calls).items():
            at = next((c.at for c in mine if c.at), NOW)
            lines = [dict(timestamp=iso(at), type='session_meta', payload=dict(id=sid, cwd=mine[0].cwd, source='exec', model_provider='anthropic'))]
            for c in mine:
                when = {} if c.at is None else {'timestamp': iso(c.at)}
                usage = dict(input_tokens=c.fresh + c.read + c.write, cached_input_tokens=c.read, cache_write_input_tokens=c.write,
                             reasoning_output_tokens=0, **({} if c.out is None else {'output_tokens': c.out}))
                asked = [dict(when, type='response_item', payload=dict(type='function_call', name=TOOLS[c.tool[0]]['codex'], call_id=f'call_{c.n}',
                                                                       arguments=json.dumps(arguments(c, 'codex'))))] if c.tool else []
                lines += [*asked, dict(when, type='token_usage_record', payload=dict(
                    thread_id=sid, session_id=sid, turn_id=f'turn-{c.n}', response_id=f'response-{c.n}', model=c.model, usage=usage))]
                if c.tool:
                    lines.append(dict({} if c.at is None else {'timestamp': iso(c.at + LENGTH)}, type='response_item', payload=dict(
                        type='function_call_output', call_id=f'call_{c.n}', output=result_text(c))))
            where = 'archived_sessions' if copy else 'sessions/2027/01/10'
            self._lines(self.dirs['codex'] / where / f'rollout-{sid}.jsonl', lines, mine)

    def _opencode(self, calls, copy=''):
        self.dirs['opencode'].mkdir(parents=True, exist_ok=True)
        ms = lambda t: int(t * 1000)  # noqa: E731
        with closing(sqlite3.connect(self.dirs['opencode'] / f'opencode{copy}.db')) as db:
            db.executescript('CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT);'
                             'CREATE TABLE IF NOT EXISTS session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, '
                             'time_created INTEGER, data TEXT)')
            for c in calls:
                db.execute('INSERT OR REPLACE INTO session_v2 VALUES (?, ?, NULL)', (c.session, c.cwd))
                content = [dict(type='text', text='on it')]
                if c.tool:
                    content.append(dict(type='tool', id=f'call_{c.n}', name=TOOLS[c.tool[0]]['opencode'], state=dict(
                        status='completed', input=arguments(c, 'opencode'), output=result_text(c),
                        **({} if c.at is None else {'time': dict(completed=ms(c.at + LENGTH))}))))
                data = dict(time={} if c.at is None else dict(created=ms(c.at), completed=ms(c.at + LENGTH)),
                            model=dict(providerID='anthropic', id=c.model), content=content)
                if c.failed:
                    data['error'] = dict(type='Timeout')
                else:
                    data['tokens'] = dict(input=c.fresh, reasoning=0, cache=dict(read=c.read, write=c.write),
                                          **({} if c.out is None else {'output': c.out}))
                db.execute('INSERT OR REPLACE INTO session_message VALUES (?, ?, ?, ?, ?, ?)',
                           (f'message-{c.n}', c.session, 'compaction' if c.kind == 'auxiliary' else 'assistant', c.n, ms(c.at or 0),
                            json.dumps(dict(data, status='completed') if c.kind == 'auxiliary' else data)))
            db.commit()

    # ---- reading -----------------------------------------------------------------------------------------------------

    def cli(self, *args, ok=(0,)):
        """Standard output of one command, run in this process so that it sees the test's clock."""
        out, err = io.StringIO(), io.StringIO()
        with self.world(), mock.patch('tokenscope.cli.build_parser', lambda: PARSER), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main([str(a) for a in args])
        assert code in ok, (args, code, err.getvalue())
        self.stderr = err.getvalue()
        return out.getvalue()

    def json(self, *args, **kw):
        return json.loads(self.cli(*args, **kw))

    def ingest(self, *agents):
        """The counts each `tokenscope ingest` printed. Hermes needs none: its plugin records as it runs, and what it does between
        calls is done here: keep the daily history, then delete a batch of expired rows."""
        self.cli('history', 'update', '--home', self.home)
        with self.world():
            for name in self.ledgers():
                if not name.startswith('agent:'):
                    with closing(core.connect_writer(self.ledger(name))) as db:
                        core.maintain(db, self.ledger(name), 64 * 1024**2)
        said = {a: self.json('ingest', a, '--json', '--home', self.home) for a in agents or INGESTED if self.dirs[a].exists()}
        self.cli('history', 'update', '--home', self.home)
        return said

    def rows(self, name='default'):
        """How many calls a ledger holds, read without the package."""
        path = self.ledger(name)
        if not path.is_file():
            return 0
        with closing(sqlite3.connect(path)) as db:
            return db.execute('SELECT count(*) FROM requests').fetchone()[0]

    def ledgers(self):
        profiles = [p.name for p in sorted((self.home / 'profiles').glob('*'))]
        return {n: self.rows(n) for n in ('default', *profiles, *(f'agent:{a}' for a in INGESTED)) if self.ledger(n).is_file()}

    def ask(self, surface, agent=None, days=7, source=None, session=None):
        """What `surface` answers about one agent (None: every ledger), as data: JSON as printed, the HTML report as `Page`, and
        in `said` what it says beside that: a command on standard error, an MCP tool in its text.
        Commands with a `--source` are told to read the agent's own data, or all of it; source='' leaves them their default."""
        kind, name = surface.split(' ', 1)
        if surface == 'mcp explain_session' and session is None:  # as `cli session` below
            listed = self.ask('mcp expensive_sessions', agent, days)['sessions']
            docs = [self.ask(surface, s['agent'], session=s['session']) for s in listed]
            updates = [d.pop('updates') for d in docs if 'updates' in d][:1]  # the same for every session
            return dict(sessions=dict(enumerate(docs)), said='\n'.join(d.pop('said') for d in docs), **({'updates': updates[0]} if updates else {}))
        if kind == 'mcp':
            args = {k: v for k, v in dict(agent=agent or 'all', days=days, limit=50, session=session).items() if k in mcpserver.BY_NAME[name]['inputSchema']['properties']}
            mcpserver._memo.clear()
            with self.world():
                answer = mcpserver.call_tool(self.home, name, args, self.now)
            return dict(answer.get('structuredContent', {}), said=answer['content'][0]['text'])
        ledger = None if agent is None else 'default' if agent == 'hermes' else f'agent:{agent}'
        if kind == 'dashboard':
            with self.world():
                service = webdash.Service(self.home, lambda: self.now)
                try:
                    answer = service.handle(name, dict(days=[str(days)], **({'source': [ledger]} if ledger else {})))[1]
                    return json.loads(json.dumps(answer))  # as the browser gets it
                finally:
                    service.close()
        if name == 'session':  # it explains one: ask it about every session that `sessions` lists
            listed = self.ask('cli sessions', agent, days)['sessions']
            docs = [(self.json(name, f"{s['profile']}/{s['session']}", '--json', '--home', self.home, '--claude-dir', self.dirs['claude-code']),
                     self.stderr) for s in listed]
            return dict(sessions={i: d for i, (d, _) in enumerate(docs)}, said='\n'.join(e for _, e in docs))
        words, known = name.split(), {o for a in COMMANDS[name]._actions for o in a.option_strings}
        if name in ONE_LEDGER:
            words = ['--db', self.ledger(ledger or 'default'), *words]
        else:
            words += ['--home', self.home]
        if source is None and '--source' in known:
            choices = next(a.choices for a in COMMANDS[name]._actions if '--source' in a.option_strings)
            source = agent if agent in choices else 'all'
        wanted = {'--json': True, '--days': days, '--profile': ledger, '--source': source, '--claude-dir': self.dirs['claude-code'],
                  '--store': self.root / 'none.json', '--stdout': True}
        for option, value in wanted.items():
            if option in known and value:
                words += [option] if value is True else [option, value]
        out = self.cli(*words, *ARGUMENTS.get(name, ()), ok=(0, 1, 3))
        if name == 'export':
            doc = dict(rows=[json.loads(x) for x in out.splitlines()])
        else:
            doc = Page(out).data if name == 'report' else json.loads(out or '{}')  # nothing: it refused, `said` has the reason
        return dict(doc, said=self.stderr)

    def once(self, surface, agent=None):
        """`ask`, remembered: for homes that no longer change."""
        if (surface, agent) not in self.answers:
            self.answers[surface, agent] = self.ask(surface, agent)
        return self.answers[surface, agent]


def leaves(parser, name=''):
    """{'route simulate': its parser} for every command that does something by itself."""
    nested = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not nested or parser.prog.endswith(' context'):
        yield name, parser
    for action in nested:
        for word, sub in action.choices.items():
            yield from leaves(sub, f'{name} {word}'.strip())


PARSER = build_parser()  # made once: a test run asks thousands of questions
COMMANDS = dict(leaves(PARSER))
ONE_LEDGER = {'stats', 'status', 'doctor', 'diagnose', 'cachebust'}  # they take the ledger itself (--db)
ARGUMENTS = {'check': ['--max-week', '1'], 'export': ['--format', 'jsonl', '--all-outcomes'], 'sessions': ['--top', '999'], 'history': ['--daily'],
             'budgets': ['suggest']}
# every place an answer can be read; tests/test_invariants.py says which of them are no report, and why
SURFACES = [*(f'cli {c}' for c in COMMANDS), *(f'mcp {t}' for t in mcpserver.BY_NAME), *(f'dashboard {r}' for r in webdash.ROUTES)]


class Page(HTMLParser):
    """The HTML report as data: its headline numbers by label, its tables by caption and its text."""

    def __init__(self, text):
        super().__init__()
        self.data, self.label, self.cell, self.row = dict(headline={}, tables={}, text=[]), None, None, None
        self.skip = False
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.skip = self.skip or tag in ('style', 'script', 'svg')
        if tag == 'tr':
            self.row = []
        if tag in ('dt', 'dd', 'th', 'td', 'caption'):
            self.cell = ''

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.data['text'].append(data.strip())
            if self.cell is not None:
                self.cell += data

    def handle_endtag(self, tag):
        if tag in ('style', 'script', 'svg'):
            self.skip = False
        cell = number(self.cell) if tag in ('dt', 'dd', 'th', 'td', 'caption') else None
        if tag == 'dt':
            self.label = cell
        elif tag == 'dd':
            self.data['headline'][self.label] = cell
        elif tag == 'caption':
            self.rows = self.data['tables'][cell] = []
        elif tag in ('th', 'td'):
            self.row.append(cell)
        elif tag == 'tr' and self.row:
            self.rows.append(self.row)


def number(text):
    text = text.strip()
    return int(text.replace(',', '')) if re.fullmatch(r'\d[\d,]*', text) else text
