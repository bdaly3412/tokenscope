"""The `composition` and `health` routes hold what a period needs, not the whole ledger, and answer as if they had held it all."""

import json
import random
import sqlite3
import tracemalloc
from contextlib import closing

import pytest
import synthetic_homes as homes

from tokenscope import composition, core, dashboard_data, measure, optimise, outcomes, source_overlap, sources

DAY = homes.DAY
PER_CALL = 250  # bytes of peak for a call before the period; holding one as a row took over 1,000


def columns(db):
    return [r[1] for r in db.execute('PRAGMA table_info(requests)')]


def copies(db, rng, n, old=0.6):
    """Add n changed copies of a ledger's calls, in no order: older ones, ones at the same time, ones with another session or id,
    and ones that lack a counter, a session or a time."""
    cols = columns(db)
    rows = [dict(zip(cols, r)) for r in db.execute('SELECT * FROM requests ORDER BY rowid')]
    for i, row in enumerate(rng.choices(rows, k=n) if rows else ()):
        row = dict(row, event_id=f"{rng.choice(('', 'cx-', 'oc-', 'cc-', 'otlp-'))}copy-{i}")
        if rng.random() < 0.7:
            row['request_id'] = row['event_id']
        if rng.random() < old and row['started_at'] is not None:
            back = rng.randint(1, 60) * DAY
            row.update(started_at=row['started_at'] - back, ended_at=(row['ended_at'] or row['started_at']) - back)
        if rng.random() < 0.3:
            row['session_id'] = rng.choice(('old-1', 'old-2', None, ''))
        if rng.random() < 0.2:
            row[rng.choice((*measure.COUNTERS, 'started_at', 'ended_at', 'model'))] = None
        if rng.random() < 0.15:
            row.update(rng.choice((dict(outcome='failed'), dict(outcome='handoff'), dict(kind='auxiliary'))))
        db.execute(f"INSERT INTO requests ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])


def random_home(root, seed):
    """Two to four agents with some work in common, trouble, history from before every period, timing and sometimes outcomes."""
    rng, home = random.Random(seed), homes.Home(root)
    work = homes.with_trouble(homes.scenario(seed, sessions=3, calls=6, days=12), seed)
    for agent in rng.sample(homes.AGENTS, rng.randint(2, 4)):
        home.add(agent, work if rng.random() < 0.6 else homes.scenario(seed + 100, sessions=2, calls=5, days=20))
        if agent == 'hermes':
            home.add(agent, work, profile='reviewer')
    home.ingest()
    for path in home.home.rglob('ledger.sqlite3'):
        with closing(sqlite3.connect(path)) as db:
            copies(db, rng, rng.choice((10, 60)))
            tried = [k for k in columns(db) if k not in ('event_id', 'outcome')]  # some calls failed once before they were answered
            db.execute(f"INSERT INTO requests (event_id, outcome, {', '.join(tried)}) SELECT 'failed-' || event_id, 'failed', {', '.join(tried)} "
                       "FROM requests WHERE outcome = 'success' AND rowid % 2")
            db.execute(core.REQUEST_TIMING)
            db.execute("INSERT OR IGNORE INTO request_timing SELECT event_id, started_at + 0.5, 'stop' FROM requests WHERE rowid % 3 <> ?",
                       (rng.randint(0, 2),))
            db.execute(core.CACHE_FINGERPRINTS)
            db.execute('''INSERT OR IGNORE INTO cache_fingerprints (session_id, api_request_id, started_at, key_id, system_hash, tool_count, retain_until)
                SELECT session_id, request_id, started_at, 'key', rowid % 2, 5 + rowid % 7, 9e12 FROM requests WHERE session_id IS NOT NULL''')
            db.commit()
    if seed % 2:
        store = outcomes.store_path(home.home)
        store.write_text(''.join(json.dumps(dict(id=f't{i}', passed=True, session_id=c.session, kind='test', recorded_at=homes.iso(homes.NOW - DAY))) + '\n'
                                 for i, c in enumerate(work[:4]) if c.session), encoding='utf-8')
    return home


class Everything:
    def __contains__(self, key):
        return True


def every_active_call(home, only, since, columns):
    """`sources.load_active_calls` the plain way: read all of the history, then choose."""
    rows = [r for r in sources.load_attempts(home, only, None, columns=columns) if r['kind'] == 'main' and measure.answered(r)]
    active = {measure.session_key(r) for r in rows if r['session_id'] and r['started_at'] >= since}
    return [r for r in rows if r['started_at'] >= since or measure.session_key(r) in active]


@pytest.mark.parametrize('seed', range(6))
def test_the_answers_are_those_of_reading_every_row(tmp_path, monkeypatch, seed):
    home = random_home(tmp_path, seed)
    transcripts, matches, retried = home.dirs['claude-code'], 0, 0
    with home.world():
        for only, days in ((None, 1), (None, 14), (['default'], 7), (['agent:codex', 'agent:claude-code'], 30)):
            def context(only=only, days=days):
                return json.dumps(composition.build(*composition.load(home.home, only, days, claude_dir=transcripts, now=homes.NOW), days=days))

            said = context()
            with monkeypatch.context() as m:
                m.setattr(sources, 'load_active_calls', every_active_call)
                m.setattr(composition, '_fingerprints', lambda home, names, wanted, read=composition._fingerprints: read(home, names, Everything()))
                assert said == context()
            for source in ('all', 'hermes', 'claude-code'):
                asked = home.home, only, days, homes.NOW, source, transcripts
                counted, held = optimise.Reach(*asked), optimise.Snapshot(*asked)
                assert json.dumps(optimise.capabilities(counted)) == json.dumps(optimise.capabilities(held))
                timed = optimise._timed_calls(held)[0]
                assert counted.levels == optimise._count_timing([c[k] for k in ('source', 'status', 'ttfc', 'gen', 'total', 'out')] for c in timed)
                retried += sum(c['status'] == 'retried' for c in timed)

        def overlap(path):
            one, cross = set(), set()
            with core.reader(path) as db:
                return source_overlap.possible_overlap(db, one), source_overlap.cross_ledger_overlap(path, cross), one, cross

        for limits in ({}, dict(ROW_LIMIT=7, CROSS_ROW_LIMIT=60, COMPARISON_LIMIT=20), dict(ROW_LIMIT=40, CROSS_ROW_LIMIT=25, COMPARISON_LIMIT=2)):
            for path in home.home.rglob('ledger.sqlite3'):
                with monkeypatch.context() as m:
                    for name, value in limits.items():
                        m.setattr(source_overlap, name, value)
                    said = overlap(path)
                    m.setattr(source_overlap, '_repeated', lambda marks, within=(): {mark >> 16 for mark in marks})  # hold every row
                    assert said == overlap(path)
                    matches += len(said[2]) + len(said[3])
    assert matches and retried  # the homes do have calls that look recorded twice, and calls that failed before they were answered


def test_the_history_before_the_period_is_not_held(tmp_path, monkeypatch):
    monkeypatch.setattr(outcomes, 'MAX_BYTES', 1 << 20)  # the buffer the store is read into would hide the rest
    added, peaks = 12_000, {}
    for extra in (0, added):
        home = homes.Home(tmp_path / str(extra))
        for profile in ('default', 'reviewer'):  # two ledgers, so that they are compared with each other
            home.add('hermes', homes.scenario(1), profile=profile)
            with closing(sqlite3.connect(home.ledger(profile))) as db:
                db.execute(f"""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < {extra // 2})
                    INSERT INTO requests (event_id, request_id, kind, outcome, session_id, provider, model, started_at, ended_at,
                        input_tokens, output_tokens, cached_input_tokens, cache_write_tokens)
                    SELECT '{profile}-old-' || i, '{profile}-old-' || i, 'main', 'success', '{profile}-' || (i / 30), 'anthropic', 'model-a',
                        {homes.NOW - 90 * DAY} + i, {homes.NOW - 90 * DAY} + i + 1, 1000 + i, 50, 900, 10 FROM n WHERE {extra}""")
                db.commit()
        outcomes.store_path(home.home).write_text(json.dumps(dict(
            id='t', passed=True, session_id='session-1-0', kind='test', recorded_at=homes.iso(homes.NOW - DAY))) + '\n', encoding='utf-8')
        with home.world():
            for route in (dashboard_data.composition, dashboard_data.data_health):
                route(home.home, None, 7, homes.NOW)  # imports and caches are not what is measured
                tracemalloc.start()
                try:
                    route(home.home, None, 7, homes.NOW)
                    peaks[route.__name__, extra] = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
    grew = {name: (peaks[name, added] - peaks[name, 0]) / added for name in ('composition', 'data_health')}
    assert all(per_call < PER_CALL for per_call in grew.values()), grew
