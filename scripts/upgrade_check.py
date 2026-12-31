"""Upgrade a ledger written by a released tokenscope to this checkout, then go back.

    python -m venv old && old/bin/pip install tokenscope-ai==<last release>
    python scripts/upgrade_check.py --old old/bin/tokenscope

The release records synthetic Claude Code and Codex files in a temporary home, and some of its rows are then deleted
as expiry would delete them. The checkout runs every command on that home, `init` and `ingest` included. The check
fails when a call of the last 90 days is lost, doubled or changed, when totals per agent, model and day moved, when a
figure both versions report differs, when a command crashed, or when the release can no longer use the home. After a
schema change the release must still report, refuse to write and say why. The path holds a space and a non-ASCII
character. Standard library only, no real data is read.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ('today', 'week', 'models', 'sessions', 'trend')  # --json of both versions, compared figure by figure
BOTH = ('tools', 'projects', 'waste', 'windows', 'compress-audit', 'whatif', 'anomalies', 'latency', 'profile',
        'optimise', 'context', 'outcomes', 'cache-sim', 'check', 'budgets suggest', 'stats', 'status', 'cachebust',
        'alert status', 'experiment list', 'export --format jsonl', 'report --stdout', 'share', 'counterfactual',
        'route simulate', 'route recommend', 'today --calendar', 'week --calendar')
NEW = ('composition', 'health', 'history', 'history update', 'task show', 'statusline', 'context inspect',
       'task inspect', 'budgets show')
# What a command may answer besides 0 and still be working: a budget breach, nothing recorded to use, or a usage error.
MAY = {'check': (0, 1, 3, 4)}
# These find the home from the environment. `hook` given --home would exit 0 having done nothing.
NO_HOME = ('stats', 'status', 'context inspect', 'cachebust', 'task', 'hook claude-code')
# Differences the changelog accounts for, as (key path, entry). Empty it after each release.
EXPLAINED = ((r'(sessions\[\d+\]\.project|by_project(\[\d+\]\[0\]|: .*))$', 'Claude Code sessions get a project name (#139)'),
             (r'^(tools|waste): 0 entries against \d+$', 'today and week read tool output for every agent (#208)'))


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _write(path, lines, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(line) + '\n' for line in lines), encoding='utf-8', newline='\n')
    os.utime(path, (when, when))  # older than the two minutes in which a response may still be streaming


KEPT_DAYS = 90  # calls read from agent files are kept this long, counted from the call (#193)
DAYS = (0, 1, 2, 3, 4, 30, 120)  # ages of the synthetic calls: the reports' week, older but kept, past keeping


def synthetic(claude, codex, now):
    """Calls in both formats on each of DAYS."""
    for day in DAYS:
        start = now - day * 86400 - 7200
        for n, model in enumerate(('claude-sonnet-5-6', 'claude-opus-5-6')):
            sid = str(uuid.UUID(int=day * 10 + n + 1))
            lines = []
            for i in range(6):
                usage = {'input_tokens': 100 + i, 'output_tokens': 50 + n, 'cache_read_input_tokens': 4000 * i,
                         'cache_creation_input_tokens': 2000,
                         'cache_creation': {'ephemeral_5m_input_tokens': 2000, 'ephemeral_1h_input_tokens': 0}}
                lines += [
                    {'type': 'assistant', 'sessionId': sid, 'requestId': f'req-{day}-{n}-{i}', 'timestamp': _iso(start + i * 60),
                     'cwd': '/work/demo project é', 'message': {
                         'id': f'msg-{day}-{n}-{i}', 'model': model, 'usage': usage,
                         'content': [{'type': 'tool_use', 'id': f't{day}{n}{i}', 'name': 'Read',
                                      'input': {'file_path': '/work/demo project é/a.py'}}]}},
                    {'type': 'user', 'sessionId': sid, 'timestamp': _iso(start + i * 60 + 1), 'message': {'content': [
                        {'type': 'tool_result', 'tool_use_id': f't{day}{n}{i}', 'content': 'x' * 6000}]}}]
            _write(claude / 'demo-project' / f'{sid}.jsonl', lines, now - 3600)
        cid = str(uuid.UUID(int=1000 + day))
        lines = [{'type': 'session_meta', 'timestamp': _iso(start), 'payload': {'id': cid, 'model_provider': 'openai'}},
                 {'type': 'turn_context', 'timestamp': _iso(start), 'payload': {'model': 'gpt-5.2-codex', 'turn_id': 't1'}}]
        for i in range(5):
            use = {'input_tokens': 3000 + i, 'cached_input_tokens': 1000, 'output_tokens': 200,
                   'cache_write_input_tokens': 0, 'reasoning_output_tokens': 40}
            lines.append({'type': 'token_usage_record', 'timestamp': _iso(start + i * 30),
                          'payload': {'usage': use, 'response_id': f'r-{day}-{i}', 'thread_id': cid}})
        stamp = datetime.fromtimestamp(start, timezone.utc)
        _write(codex / 'sessions' / stamp.strftime('%Y/%m/%d') / f'rollout-{stamp:%Y-%m-%dT%H-%M-%S}-{cid}.jsonl',
               lines, now - 3600)


def rows(home):
    """{(agent, event_id): stored call} of every agent ledger, read only."""
    out = {}
    for path in sorted(home.glob('tokenscope/agents/*/tokenscope/ledger.sqlite3')):
        with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute('SELECT * FROM requests'):
                out[path.parts[-3], row['event_id']] = dict(row)
    return out


def kept(stored, now):
    """The calls the checkout must still hold."""
    return {k: v for k, v in stored.items() if now - v['started_at'] < KEPT_DAYS * 86400}


def expire(home, now):
    """Delete one recent day's rows from each ledger, as the release does seven days after it recorded them."""
    for path in sorted(home.glob('tokenscope/agents/*/tokenscope/ledger.sqlite3')):
        with closing(sqlite3.connect(path)) as db, db:
            where = 'SELECT event_id FROM requests WHERE started_at BETWEEN ? AND ?'
            span = (now - 3 * 86400 - 10800, now - 3 * 86400)
            for table in ('request_receipts', 'request_timing', 'requests'):
                db.execute(f'DELETE FROM {table} WHERE event_id IN ({where})', span)


def schema(home):
    """The ledger schema versions of the agent ledgers."""
    out = set()
    for path in home.glob('tokenscope/agents/*/tokenscope/ledger.sqlite3'):
        with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)) as db:
            out.add(db.execute('PRAGMA user_version').fetchone()[0])
    return out


def totals(stored):
    """Calls and tokens per agent, model and UTC day, unknown counts kept apart from zero."""
    out = {}
    for (agent, _id), row in stored.items():
        day = datetime.fromtimestamp(row['started_at'], timezone.utc).date().isoformat()
        cell = out.setdefault((agent, row['model'], day), {'calls': 0})
        cell['calls'] += 1
        for key in ('input_tokens', 'cached_input_tokens', 'cache_write_tokens', 'output_tokens'):
            name = key if row[key] is not None else key + ' unknown'
            cell[name] = cell.get(name, 0) + (row[key] if row[key] is not None else 1)
    return out


def differs(old, new, at=''):
    """Key paths that both reports have and answer differently. Added keys are not differences."""
    if isinstance(old, dict) and isinstance(new, dict):
        return [d for k in old if k in new and k not in ('generated_at', 'since', 'until', 'now', 'age_s')
                for d in differs(old[k], new[k], f'{at}.{k}' if at else str(k))]
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return [f'{at}: {len(old)} entries against {len(new)}']
        return [d for i, (a, b) in enumerate(zip(old, new)) for d in differs(a, b, f'{at}[{i}]')]
    if isinstance(old, float) and isinstance(new, (int, float)):
        return [] if abs(old - new) <= 1e-6 * max(1, abs(old)) else [at]
    return [] if old == new else [at]


class Run:
    def __init__(self, tmp):
        self.cwd, self.home = tmp, tmp / 'home é dir'
        self.claude, self.codex = tmp / 'claude é dir' / 'projects', tmp / 'codex é dir'
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(('PYTHON', 'TOKENSCOPE', 'HERMES', 'XDG_'))
                    and k not in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR')}
        self.env.update(HOME=str(tmp), USERPROFILE=str(tmp), LOCALAPPDATA=str(tmp), PYTHONUTF8='1',
                        TOKENSCOPE_HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude.parent),
                        CODEX_HOME=str(self.codex))
        self.failures, self.explained = [], set()

    def __call__(self, exe, command, *extra, ok=(0,), home=True):
        argv = command.split() + list(extra)
        if home and argv[0] not in NO_HOME and command not in NO_HOME and command != 'alert status':
            at = 1 if argv[0] in ('experiment', 'budgets', 'route') else len(argv)
            argv[at:at] = ['--home', str(self.home)]
        env = dict(self.env)
        if exe[0] == sys.executable:
            env['PYTHONPATH'] = str(ROOT)
        proc = subprocess.run([*exe, *argv], cwd=self.cwd, env=env, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', input='{}', timeout=120)
        if 'Traceback (most recent call last)' in proc.stderr or ok is not None and proc.returncode not in ok:
            said = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ['']
            self.failures.append(f"{'release' if exe[0] != sys.executable else 'checkout'} `{command}` "
                                 f'exit {proc.returncode}: {said[0][:200]}')
        return proc

    def reports(self, exe):
        out = {}
        for name in REPORTS:
            proc = self(exe, name, '--json')
            out[name] = json.loads(proc.stdout) if proc.returncode == 0 else None
        return out

    def compare(self, what, old, new):
        unexplained = []
        for path in differs(old, new):
            reason = next((why for pattern, why in EXPLAINED if re.search(pattern, path)), None)
            self.explained.add(reason) if reason else unexplained.append(path)
        self.check(not unexplained, f'{what} differs from the release at {", ".join(unexplained[:5])}')

    def doctor(self, exe, ok=(0,)):
        """Each ledger by itself: without Hermes, plain `doctor` has no ledger to check."""
        for path in sorted(self.home.glob('tokenscope/agents/*/tokenscope/ledger.sqlite3')):
            self(exe, '--db', str(path), 'doctor', ok=ok, home=False)

    def check(self, fine, text):
        if not fine:
            self.failures.append(text)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--old', type=Path, required=True, help='the released tokenscope command')
    args = parser.parse_args(argv)
    old, new = [str(args.old.absolute())], [sys.executable, '-m', 'tokenscope']
    with tempfile.TemporaryDirectory(prefix='ts upgrade é ', ignore_cleanup_errors=True) as tmp:
        run = Run(Path(tmp))
        now = time.time()
        synthetic(run.claude, run.codex, now)

        # The release: record, look around, leave an experiment running.
        run(old, 'init')
        run(old, 'experiment start upgrade', '--lever', 'tool_output_limit', '--from', 'now')
        stored, said = rows(run.home), run.reports(old)
        want, calls, version = kept(stored, now), len(DAYS) * 17, schema(run.home)
        run.check(len(stored) == calls, f'the release recorded {len(stored)} calls of {calls}')
        for command in BOTH:
            run(old, command, ok=None)
        run.doctor(old)
        expire(run.home, now)
        here = rows(run.home)
        run.check(len(here) == calls - 17, f'{calls - len(here)} rows expired instead of 17')

        # The checkout, on the home as the release left it. A report may read the agents' new files (#200), so it may
        # bring an expired call back, but must not lose or change a kept one, or show one the release never saw.
        for command in (*REPORTS, *BOTH, *NEW):
            # A home without Hermes has no state for some reports: they may refuse, but never with a traceback.
            run(new, command, ok=None)
        run.doctor(new)
        seen = rows(run.home)
        run.check(all(k in seen and row.items() <= seen[k].items() for k, row in kept(here, now).items())
                  and seen.keys() <= stored.keys(),
                  'a report lost, changed or added a call')

        # Then it reads the files, twice over: every kept call is there once. An older one may stay as long as the release
        # said it would (#232), but one that had expired does not come back.
        for command in ('init', 'ingest claude-code', 'ingest codex', 'hook claude-code'):
            run(new, command)
        state = run.home / 'tokenscope' / 'hooks'
        for _ in range(300):  # the hook's ingest runs in the background and leaves claude-code.ok
            if (state / 'claude-code.ok').exists():
                break
            time.sleep(0.1)
        run.check((state / 'claude-code.ok').exists(), 'the hook\'s ingest did not succeed')
        after = rows(run.home)
        lost, more = len(want.keys() - after.keys()), len(after.keys() - want.keys() - here.keys())
        run.check(not lost, f'after ingest: {lost} calls are gone')
        run.check(not more, f'after ingest: {more} calls that should not be there')
        # a row that expired and was read again now holds a hash of the request id (#136), which the release did not
        changed = sorted({c for k, row in want.items() if k in after for c, v in row.items()
                          if after[k][c] != v and not (c == 'request_id' and k not in here)})
        run.check(not changed, f'after ingest: stored values changed in {", ".join(changed)}')
        run.check(totals(kept(after, now)) == totals(want), 'after ingest: totals per agent, model and day moved')
        reported = run.reports(new)
        for name in REPORTS:
            if said[name] is not None and reported[name] is not None:
                run.compare(f'`{name}`', said[name], reported[name])
        run.doctor(new)
        for command in ('health', 'history'):
            run(new, command)
        run(new, 'experiment stop upgrade')

        # And back.
        back = run.reports(old)
        for name in REPORTS:
            run.compare(f'back on the release: `{name}`', said[name], back[name])
        if schema(run.home) == version:
            run.doctor(old)
            for command in ('init', 'ingest claude-code', 'ingest codex'):
                run(old, command)
        else:  # the checkout raised the schema: the release must refuse to write, and say why
            print(f'note the ledger schema went from {min(version)} to {min(schema(run.home))}: the release only reads')
            held = rows(run.home)
            run.doctor(old, ok=(1,))
            for command in ('ingest claude-code', 'ingest codex'):
                proc = run(old, command, ok=(2,))
                run.check('newer tokenscope' in proc.stderr, f'back on the release: `{command}` does not say why')
            run.check('LedgerTooNew' in run(old, 'init').stdout, 'back on the release: `init` hides the refusal')
            run.check(rows(run.home) == held, 'back on the release: a refused write changed the ledger')
        for command in ('experiment list', 'experiment report upgrade'):
            run(old, command)
        last = rows(run.home)
        run.check(want.keys() <= last.keys() <= stored.keys(), 'back on the release: the stored calls differ')
        for reason in sorted(run.explained):
            print(f'note explained difference: {reason}')
        for line in run.failures:
            print(f'FAIL {line}')
        print(f'{len(stored)} synthetic calls, {len(want)} of them kept, {len(run.failures)} problems')
        return 1 if run.failures else 0


if __name__ == '__main__':
    sys.exit(main())
