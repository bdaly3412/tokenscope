"""What a daily command must not read or load. Counts of steps, reads and modules, never of seconds."""
import os
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from tokenscope import attrib, claudecode, core, health, outcomes, statusline, summary

NOW = time.time()
OLD = 4000  # calls from before every window here


@pytest.fixture(scope='module')
def home(tmp_path_factory):
    home = tmp_path_factory.mktemp('home')
    with closing(core.connect_writer(home / 'tokenscope' / 'ledger.sqlite3')) as db, core.writer_transaction(db):
        for i in range(OLD + 10):
            start = NOW - 60 - i if i < 10 else NOW - 40 * 86400 - i
            core.insert(db, core.Request((f'e{i}', f'r{i}', 'main', 'success', f's{i % 50}', None, None, 'p', 'm', None, None, start, start + 1,
                                          0, None, None, 100, 10, 50, 20, None)), 400 * 86400)
    return home


def steps(db, sql, args=()):
    """How many instructions SQLite ran for a statement."""
    count = [0]

    def one():
        count[0] += 1
    db.set_progress_handler(one, 1)
    try:
        db.execute(sql, args).fetchall()
    finally:
        db.set_progress_handler(None, 0)
    return count[0]


def test_a_window_is_searched_from_its_own_start(home):
    since = (NOW - 86400,)
    with core.reader(home / 'tokenscope' / 'ledger.sqlite3') as db:
        assert db.execute(statusline.SUM_24H.format(core.dated()), since).fetchone()[0] == 10
        assert steps(db, f'SELECT count(*) FROM requests WHERE {core.dated()}') > OLD  # this one has to
        assert steps(db, statusline.SUM_24H.format(core.dated()), since) < OLD / 4


def test_the_data_line_of_a_window_reads_that_window(home, monkeypatch):
    count, real = [0], core.reader

    def one():
        count[0] += 1

    @contextmanager
    def reader(path):
        with real(path) as db:
            db.set_progress_handler(one, 1)
            yield db
    monkeypatch.setattr(core, 'reader', reader)
    assert health.trust(home, since=NOW - 86400)['calls'] == 10
    assert count[0] < OLD


@pytest.mark.parametrize('days', [1, 7])
def test_a_summary_reads_the_calls_once(home, monkeypatch, days):
    reads, real = [], summary.load_attempts
    monkeypatch.setattr(summary, 'load_attempts', lambda *a, **k: reads.append(k) or real(*a, **k))
    windows = summary.build(home, days=days, now=NOW)['windows']
    assert len(reads) == 1
    assert windows == attrib.windows_report(real(home, since=NOW - 7 * 86400), NOW)['routes']


def test_only_the_named_transcripts_are_looked_at(tmp_path, monkeypatch):
    for name in ('a/one.jsonl', 'a/two.jsonl', 'b/three.jsonl', 'a/one/subagents/one.jsonl', 'a/one/subagents/agent-1.jsonl'):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('{"cwd": "/x"}\n')
    wanted = [p for p in claudecode.transcripts(tmp_path) if p.stem in {'one', 'three'}]
    looked, real = [], Path.is_file
    monkeypatch.setattr(Path, 'is_file', lambda p: looked.append(p) or real(p))
    assert claudecode.transcripts(tmp_path, sessions={'one', 'three'}) == wanted == sorted(looked)
    assert len(wanted) == 3
    assert set(claudecode.session_meta(tmp_path, {'one', 'three', 'gone'})) == {'one', 'three'}


def test_a_tree_of_some_sessions_is_that_of_all(home):
    rows = [dict(profile='default', event_id=f'{s}{i}', session_id=s, model='m', started_at=i, input_tokens=10, output_tokens=1,
                 cached_input_tokens=5, cache_write_tokens=2) for i, s in enumerate(('hub', 'child', 'child', 'other', 'loop'))]
    meta = {s: dict(profile='default', parent=p, calls=1, messages=1) for s, p in (('hub', None), ('child', 'hub'), ('other', None), ('loop', 'loop'))}
    every, missing = outcomes._tree(rows, meta)
    some, same = outcomes._tree(rows, meta, wanted={'hub', 'loop', 'unknown'})
    assert len(every['hub']) == 3 and same == missing
    assert some == {'hub': every['hub'], 'loop': every['loop']}


@pytest.mark.skipif(os.name == 'nt', reason='Path.as_uri writes the address there')
def test_the_address_of_a_ledger_is_that_of_the_path(tmp_path):
    for name in ('plain', "a b?#%25&=~+,;@:!$'()*é", os.fsdecode(b'\xff')):
        path = tmp_path / name / 'x.db'
        assert core.read_only(path) == path.as_uri() + '?mode=ro'


@pytest.mark.skipif(os.name == 'nt', reason='Path.as_uri writes the address there')
def test_a_status_line_loads_no_http_client(home):
    code = ("import sys; from tokenscope import cli; cli.main(['statusline', '--home', sys.argv[1]]); "
            "sys.exit(', '.join({'http.client', 'urllib.request'} & set(sys.modules)) or 0)")
    done = subprocess.run([sys.executable, '-c', code, str(home)], input='{}', capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0, done.stderr
    assert '24h 1.1k tok' in done.stdout
