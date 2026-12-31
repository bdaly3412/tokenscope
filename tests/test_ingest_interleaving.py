"""What a ledger holds after any mix of writes, copies, deletions, clock steps and ingests, against a model that knows only the rules
of docs/sdk.md: a call of the files is stored once, with its newest counts, until it is older than calls are kept.

A failure names the agent and the seed. TOKENSCOPE_INTERLEAVING_SEEDS=200 tries that many."""
import json
import os
import random
import shutil
import sqlite3
import time
from contextlib import closing, suppress

import pytest

from tokenscope import claudecode, codex, opencode, sdk

DAY = 86400
MODULE = {'claude-code': claudecode, 'codex': codex, 'codex, old build': codex, 'opencode': opencode}
SEEDS = range(int(os.environ.get('TOKENSCOPE_INTERLEAVING_SEEDS', 4)))
STEPS = 45
START = (int(time.time()) // DAY) * DAY + 5000.0


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + f'.{round(t % 1 * 1000):03d}Z'


class Files:
    """The sessions of an agent, and what the model says of them. ``held`` {file: [(call, output)]}: its whole lines."""

    def __init__(self, agent, root, rng):
        self.agent, self.root, self.rng, self.now = agent, root, rng, START
        self.calls, self.held, self.session, self.rest, self.parents, self.n = {}, {}, {}, {}, set(), 0
        root.mkdir()

    def path(self, name, folder=None):
        folder = folder or ('projects/a' if self.agent == 'claude-code' else 'sessions/2026')
        return self.root / folder / f'{name}.jsonl'

    # ---- lines

    def line(self, path, call, out):
        c, sid = self.calls[call], self.session[path]
        if self.agent == 'claude-code':
            fork = {} if c['session'] == sid else {'forkedFrom': {'sessionId': c['session'], 'messageUuid': 'u'}}
            return [{'type': 'assistant', 'sessionId': sid, 'timestamp': iso(c['t']), 'requestId': f'r{call}', **fork, 'message': {
                'id': f'm{call}', 'model': 'm', 'content': [], 'usage': {
                    'input_tokens': c['input'] - 10, 'cache_read_input_tokens': 10, 'cache_creation_input_tokens': 0, 'output_tokens': out}}}]
        use = lambda inp, o: {'input_tokens': inp, 'cached_input_tokens': 10, 'output_tokens': o, 'total_tokens': inp + o}  # noqa: E731
        lines = [] if 'old' in self.agent else [{'timestamp': iso(c['t']), 'type': 'token_usage_record', 'payload': {
            'thread_id': c['session'], 'response_id': f'r{call}', 'model': 'm', 'usage': use(c['input'], out)}}]
        return lines + [{'timestamp': iso(c['t']), 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'total_token_usage': use(*c['total']), 'last_token_usage': use(c['input'], out)}}}]

    def header(self, sid, parent=None):
        if self.agent == 'claude-code':
            return []
        return [{'timestamp': iso(self.now), 'type': 'session_meta', 'payload': {
            'id': sid, 'model_provider': 'p', **({'forked_from_id': parent} if parent else {})}}]

    def append(self, path, lines, half=None):
        """Write whole lines, then perhaps only the beginning of one."""
        path.parent.mkdir(parents=True, exist_ok=True)
        text = self.rest.pop(path, '') + ''.join(json.dumps(x) + self.rng.choice(('\n', '\r\n')) for x in lines)
        if half:
            whole = json.dumps(half) + '\n'
            cut = self.rng.randrange(1, len(whole) - 1)
            text, self.rest[path] = text + whole[:cut], whole[cut:]
        with path.open('a', encoding='utf-8', newline='') as fh:
            fh.write(text)
        self.touch(path)

    def touch(self, path):
        self.now += 1  # so that a file is never changed twice at one time
        os.utime(path, (self.now, self.now))

    # ---- what happens to the files

    def new_call(self, sid, t, before=()):
        self.n += 1
        call = {'t': round(t + self.n / 1000, 3), 'input': 100 + self.n, 'session': sid, 'output': 5}
        sums = [sum(self.calls[c][k] for c in dict.fromkeys(before)) for k in ('input', 'output')]
        self.calls[self.n] = {**call, 'total': (sums[0] + call['input'], sums[1] + 5)}
        return self.n

    def start(self):
        sid = f's{len(self.session)}x{self.n}'
        path = self.path(f'rollout-{sid}' if 'codex' in self.agent else sid)
        self.session[path], self.held[path] = sid, []
        self.append(path, self.header(sid))
        first = self.now - self.rng.choice((0, 0, 3600, 5 * DAY, 30 * DAY, 89 * DAY, 91 * DAY, 120 * DAY))
        for i in range(self.rng.randint(1, 4)):
            self.add(path, first + i)

    def add(self, path, t=None, half=False):
        self.finish(path)
        call = self.new_call(self.session[path], self.now if t is None else t, [c for c, _ in self.held[path]])
        lines = self.line(path, call, 5)
        if half:
            self.append(path, lines[:-1], lines[-1])
            self.rest[path] = (self.rest[path], (call, 5))
            if len(lines) > 1:  # its usage record is whole
                self.held[path].append((call, 5))
        else:
            self.append(path, lines)
            self.held[path].append((call, 5))

    def finish(self, path):
        """The rest of a line that was half written."""
        if path in self.rest:
            self.rest[path], entry = self.rest[path]
            self.append(path, [])
            if entry not in self.held[path]:
                self.held[path].append(entry)

    def pick(self):
        plain = sorted(p for p in self.held if p.suffix == '.jsonl')  # Codex writes no more to one it compressed
        return self.rng.choice(plain) if plain else None

    def write(self):
        if path := self.pick():
            self.add(path, half=self.rng.random() < 0.3)

    def grow(self):
        """Another block of the newest response: Claude Code repeats the line with a larger output."""
        path = self.pick()
        if path and self.agent == 'claude-code' and self.held[path] and path not in self.rest:
            call, out = self.held[path][-1]
            self.append(path, self.line(path, call, out + 7))
            self.held[path].append((call, out + 7))

    def copy(self):
        """The same session in a second folder."""
        path = self.pick()
        if path and path not in self.rest:
            other = self.path(path.stem, 'projects/b' if self.agent == 'claude-code' else 'archived_sessions')
            if other not in self.held:
                other.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, other)
                self.touch(other)
                self.held[other], self.session[other] = list(self.held[path]), self.session[path]

    def fork(self):
        path = self.pick()
        if not path or path in self.rest or not self.held[path]:
            return
        parent, sid = self.session[path], f'f{self.n}x{len(self.session)}'
        fork = self.path(f'rollout-{sid}' if 'codex' in self.agent else sid)
        self.session[fork], self.held[fork] = sid, list(self.held[path])
        self.parents.add(parent)
        if self.agent == 'claude-code':
            self.append(fork, [x for c, out in self.held[path] for x in self.line(fork, c, out)])
        else:
            self.append(fork, self.header(sid, parent))
            with fork.open('a', encoding='utf-8', newline='') as fh:
                fh.write(path.read_text(encoding='utf-8'))
            self.touch(fork)
        self.add(fork)

    def rewrite(self):
        """The file without its last lines, as after a rewind."""
        path = self.pick()
        if path and path not in self.rest and not self.needed(path):
            keep = self.held[path][:self.rng.randint(0, len(self.held[path]))]
            path.unlink()
            self.held[path] = keep
            self.append(path, self.header(self.session[path]) + [x for c, out in keep for x in self.line(path, c, out)])

    def needed(self, path):
        """An old build's fork is told from its parent by the parent's file (docs/codex.md); a rewritten fork would lose its copied header."""
        return self.agent != 'claude-code' and (self.session[path] in self.parents or self.session[path].startswith('f'))

    def delete(self):
        path = self.rng.choice(sorted(self.held)) if self.held else None
        if path and not self.needed(path):
            path.unlink()
            self.rest.pop(path, None)
            del self.held[path]

    def compress(self):
        path = self.pick()
        if path and 'codex' in self.agent and codex.zstd and path not in self.rest:
            small = path.with_name(path.name + '.zst')
            small.write_bytes(codex.zstd.compress(path.read_bytes()))
            path.unlink()
            self.touch(small)
            self.held[small], self.session[small] = self.held.pop(path), self.session[path]

    # ---- what a reader finds

    def visible(self):
        """{call: output} of the whole lines, without the responses that may still be written."""
        out, open_ = {}, set()
        for path, held in self.held.items():
            for call, n in held:
                out[call] = max(n, out.get(call, 0))
            if held and self.agent == 'claude-code' and abs(self.now - path.stat().st_mtime) < 120:
                open_.add(held[-1][0])
        return {c: n for c, n in out.items() if c not in open_}


class Database(Files):
    """OpenCode: a database that OpenCode keeps open, and perhaps a copy of it for another release channel."""

    def __init__(self, *args):
        super().__init__(*args)
        self.db = sqlite3.connect(self.root / 'opencode.db', isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, '
                        'time_updated INTEGER, data TEXT)')
        self.held, self.copied, self.done = {}, set(), set()

    def message(self, call):
        self.now += 1
        c = self.calls[call]
        data = {'time': {'created': c['t'] * 1000, **({'completed': c['t'] * 1000 + 9} if call in self.done else {})}, 'model': {'id': 'm'},
                'tokens': {'input': c['input'] - 10, 'output': 5, 'reasoning': 0, 'cache': {'read': 10, 'write': 0}}}
        self.db.execute("INSERT OR REPLACE INTO session_message VALUES (?, ?, 'assistant', ?, ?, ?, ?)", (
            f'm{call}', c['session'], call, int(c['t'] * 1000), int(self.now * 1000), json.dumps(data)))

    def add(self, sid, t=None, half=False):
        call = self.new_call(sid, self.now if t is None else t)
        self.held.setdefault(sid, []).append(call)
        self.done |= set() if half else {call}
        self.message(call)

    def start(self):
        first = self.now - self.rng.choice((0, 3600, 5 * DAY, 89 * DAY, 91 * DAY))
        for i in range(self.rng.randint(1, 4)):
            self.add(f's{self.n - i}', first + i)

    def grow(self):
        for call in {c for held in self.held.values() for c in held} - self.done:
            self.done.add(call)
            self.message(call)

    def delete(self):
        if sid := self.pick():
            self.db.execute('DELETE FROM session_message WHERE session_id = ?', (sid,))
            del self.held[sid]

    def copy(self):
        self.now += 1
        path = self.root / 'opencode-beta.db'
        path.unlink(missing_ok=True)
        self.db.execute('VACUUM INTO ?', (str(path),))
        os.utime(path, (self.now, self.now))
        self.copied = {c for held in self.held.values() for c in held} & self.done

    fork = rewrite = compress = lambda self: None

    def visible(self):
        return dict.fromkeys(self.copied | {c for held in self.held.values() for c in held} & self.done, 5)

    def pick(self):
        return self.rng.choice(sorted(self.held)) if self.held else None


class Killed(BaseException):
    pass


@pytest.mark.parametrize('seed', SEEDS)
@pytest.mark.parametrize('agent', MODULE)
def test_a_ledger_holds_what_the_files_and_the_clock_say(tmp_path, monkeypatch, agent, seed):
    rng, module, home = random.Random(f'{agent} {seed}'), MODULE[agent], tmp_path / 'home'
    files = (Database if agent == 'opencode' else Files)(agent, tmp_path / 'files', rng)
    root = files.root / 'projects' if agent == 'claude-code' else files.root
    name, stored, kept, log = agent.split(',')[0], {}, None, []
    monkeypatch.setattr(time, 'time', lambda: files.now)
    monkeypatch.setenv('TOKENSCOPE_HISTORY', rng.choice('01'))

    def rows():
        if not sdk.ledger_path(home, name).is_file():
            return []
        with closing(sqlite3.connect(sdk.ledger_path(home, name))) as db:
            return db.execute('SELECT started_at, input_tokens, output_tokens, session_id FROM requests ORDER BY started_at').fetchall()

    def told(calls):
        return sorted((files.calls[c]['t'], files.calls[c]['input'], out, files.calls[c]['session']) for c, out in calls.items())

    def expect(since=None):
        low = files.now - kept if kept else (files.now - 90 * DAY) // DAY * DAY
        new = {c: n for c, n in files.visible().items() if since is None or files.calls[c]['t'] >= files.now - since * DAY}
        return {c: max(new.get(c, 0), stored.get(c, 0)) for c in {*new, *stored} if files.calls[c]['t'] >= low}

    def ingest(how, **kw):
        if how == 'short':
            return module.ingest(root, home, since_days=2, now=files.now, **kw)
        if name == 'codex':
            return module.ingest(root, home, full=how == 'full', now=files.now, **kw)
        return module.ingest(root, home, changed=how == 'changed', now=files.now, **kw)

    def killed(how):
        """An ingest that ends at one of its steps. What it leaves is a part of the whole, and the next one makes it whole."""
        owner, step = rng.choice(((sdk, 'save_checkpoint'), (sdk._Files, 'save'), (sdk._Files, 'add'), (sdk._Files, 'forget')))
        real, after = getattr(owner, step), rng.random() < 0.5

        def die(*args, **kw):
            if after:
                real(*args, **kw)
            raise Killed
        with monkeypatch.context() as m, suppress(Killed):
            m.setattr(owner, step, die)
            ingest(how)
        assert {r[0] for r in rows()} <= {files.calls[c]['t'] for c in {*files.visible(), *stored}}, log

    def overtaken(how):
        """Something is written after the files were read and before the checkpoint is."""
        want, real = expect(), sdk.ingest_files

        def late(*args, **kw):
            files.write()
            return real(*args, **kw)
        with monkeypatch.context() as m:
            m.setattr(sdk, 'ingest_files', late)
            ingest(how)
        return want

    def moving(how):
        """Files are written, cut, copied and deleted, and the clock goes on, between two files of one ingest. It may hold any
        moment of each file, but no call that was in none, and the next ingest makes it whole."""
        owner, step = {'opencode': (opencode, '_event'), 'codex': (codex, '_file_events')}.get(name, (claudecode, '_file_events'))
        real, before = getattr(owner, step), expect()

        def between(*args, **kw):
            out = real(*args, **kw)
            for _ in range(rng.randint(0, 2)):
                files.now += rng.choice((0, 0, 1, 130, 3600))
                getattr(files, rng.choice(('start', 'write', 'grow', 'copy', 'fork', 'rewrite', 'delete', 'compress')))()
            return out
        with monkeypatch.context() as m:
            m.setattr(owner, step, between)
            ingest(how)
        call = {files.calls[c]['t']: c for c in files.calls}
        got = {call[t]: out for t, _, out, _ in rows()}
        assert all(got.get(c, -1) >= n for c, n in stored.items() if c in before and c in expect()), log
        return got

    try:
        for _ in range(STEPS):
            step = rng.choice(('start', 'write', 'write', 'grow', 'copy', 'fork', 'rewrite', 'delete', 'compress', 'wait', 'wait', 'back', 'keep',
                               'full', 'changed', 'changed', 'changed', 'short', 'killed', 'overtaken', 'moving', 'dry'))
            log.append(step)
            if step == 'wait':
                files.now += rng.choice((1, 119, 121, 3600, DAY, 3 * DAY, 30 * DAY))
            elif step == 'back':
                files.now -= rng.choice((2 * 3600, DAY, 20 * DAY))
            elif step == 'keep':
                kept = rng.choice((None, 10 * DAY))
                monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(kept or 'default'))
            elif step in ('full', 'changed', 'short', 'killed', 'overtaken', 'moving', 'dry'):
                if not root.is_dir():
                    continue
                how = step if step in ('full', 'changed', 'short') else rng.choice(('full', 'changed'))
                if step == 'dry':
                    before = rows()
                    ingest(how, dry_run=True)
                    assert rows() == before, log
                    continue
                if step == 'killed':
                    killed(how)
                    how = 'changed'
                if step == 'moving':
                    stored = moving(how)
                    how = 'changed'
                if step == 'overtaken':
                    stored = overtaken(how)
                else:
                    stored = expect(2 if how == 'short' else None)
                    ingest(how)
                assert rows() == told(stored), log
                if step != 'overtaken':
                    assert ingest(how)['written'] == 0 and rows() == told(stored), log
            else:
                getattr(files, step)()
    finally:
        if agent == 'opencode':
            files.db.close()
