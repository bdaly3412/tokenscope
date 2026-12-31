"""#272: calls of a task that TokenScope deleted, because they expired or the ledger was full, make no task look cheaper.

SDK and transcript sessions have no recorded start. An uncached prompt token costs one unit, calls go through the writer and
are deleted by it.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_json_schemas import SCHEMAS, check
from test_reingest import DAY, START, clock, files, ingest  # noqa: F401 - clock is a fixture

from tokenscope import core, optimise, outcomes, sdk, sources
from tokenscope.cli import main

N, HOUR = 12, 3600


def record(clock, home, calls, agent='bot', **more):  # noqa: F811
    """calls: [(time, session id, prompt tokens)], each recorded when it was made, so it expires as long after that as rows are kept."""
    for i, (at, sid, size) in enumerate(sorted(calls, key=lambda c: (c[0], str(c[1])))):
        clock[0] = at
        sdk.record(dict(agent=agent, event_id=f'{agent}-{sid}-{at}-{i}', session_id=sid, model='m', outcome='success', started_at=at,
                        ended_at=at + 1, input_tokens=size, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0, **more), home)
    clock[0] = START


def keep(monkeypatch, days):
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(int(days * DAY)))


def results(tmp_path, side, n=N, **more):
    path = tmp_path / f'{side}.jsonl'
    path.write_text(''.join(json.dumps(dict(id=f't{i}', passed=True, session_id=f'{side}{i}', **more)) + '\n' for i in range(n)), encoding='utf-8')
    return path


def compare(capsys, tmp_path, home, *args):
    args = ['outcomes', '--home', str(home), '--results', str(results(tmp_path, 'c')), '--baseline', str(results(tmp_path, 'b')), *args]
    assert main([*args, '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert check(SCHEMAS / 'outcomes.json', d) == []
    assert main(args) == 0
    return d, capsys.readouterr().out


# Each baseline task is one call of 2,000 units, each current task one of 3,000 and, days later, one of 1,000. Work from before both.
EARLY = [(START - 13 * DAY, 'first', 10), *((START - 12 * DAY + i * HOUR, f'c{i}', 3000) for i in range(N))]
LEFT = [(START - 9 * DAY, 'other', 10), *((START - 5 * DAY + i * HOUR, f'b{i}', 2000) for i in range(N)),
        *((START - 4 * DAY + i * HOUR, f'c{i}', 1000) for i in range(N))]


def test_expired_early_calls_do_not_make_the_dearer_side_cheaper(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'all', [*EARLY, *LEFT])
    d, text = compare(capsys, tmp_path, tmp_path / 'all')
    assert (d['weighted_per_success_bounds'], d['baseline']['direction'], d['baseline']['difference']) == ([4000, 4000], 'higher', 2000)
    assert d['tasks_with_deleted_calls'] == d['baseline']['tasks_with_deleted_calls'] == 0 and 'study' not in text
    keep(monkeypatch, 7)
    record(clock, tmp_path / 'cut', [*EARLY, *LEFT])
    d, text = compare(capsys, tmp_path, tmp_path / 'cut')
    assert d['weighted_per_success'] == 1000 and d['weighted_per_success_bounds'] == [1000, None] and d['lower_bound'] is True
    assert d['baseline']['direction'] is None and d['baseline']['difference'] is None
    assert d['tasks_with_deleted_calls'] == d['partly_recorded_tasks'] == d['baseline']['tasks_with_deleted_calls'] == N
    assert f'{N} tasks: calls of their sessions were, or may have been, deleted' in text and 'TOKENSCOPE_STUDY=1' in text
    assert 'at least 1,000.0' in text and 'direction: not established' in text


def test_a_study_keeps_the_calls(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 7)
    monkeypatch.setenv('TOKENSCOPE_STUDY', '1')
    record(clock, tmp_path / 'h', [*EARLY, *LEFT])
    assert compare(capsys, tmp_path, tmp_path / 'h')[0]['baseline']['direction'] == 'higher'


def test_a_full_ledger_does_not_make_the_dearer_side_cheaper(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    times = {f's{d}-{i}': [START - d * DAY - 60 * i] for d in range(1, 40) for i in range(40)}
    times |= {f'b{i}': [START - 2 * DAY - 7 * i - k for k in (1, 0)] for i in range(N)}
    times |= {f'c{i}': [*(START - 39 * DAY - 7 * i - k for k in (3, 2, 1)), START - DAY - 7 * i] for i in range(N)}
    root = files('codex', tmp_path / 'files', times)
    ingest(capsys, 'codex', root, tmp_path / 'all')
    whole = compare(capsys, tmp_path, tmp_path / 'all')[0]
    assert whole['baseline']['direction'] == 'higher' and whole['tasks_with_deleted_calls'] == 0
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', '700000')
    assert ingest(capsys, 'codex', root, tmp_path / 'cut')['ledger_full']
    d = compare(capsys, tmp_path, tmp_path / 'cut')[0]
    assert d['joined'] == N and d['tasks_with_deleted_calls'] == N and d['weighted_per_success_bounds'][1] is None
    assert d['baseline']['direction'] is None
    # a higher limit brings the calls back from the files, and the answer with them
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', str(64 * 1024**2))
    ingest(capsys, 'codex', root, tmp_path / 'cut')
    again = compare(capsys, tmp_path, tmp_path / 'cut')[0]
    assert (again['baseline'], again['weighted_per_success_bounds']) == (whole['baseline'], whole['weighted_per_success_bounds'])


@pytest.mark.parametrize('agent', ['claude-code', 'codex', 'opencode'])
def test_calls_that_were_too_old_to_be_stored_count_as_deleted(tmp_path, capsys, clock, agent):  # noqa: F811
    """A session that began before the 90 days that calls of files are kept, and went on in them."""
    times = {'other': [START - 80 * DAY], 'gone': [START - 200 * DAY]}
    times |= {f'b{i}': [START - 5 * DAY - 7 * i - k for k in (1, 0)] for i in range(N)}
    times |= {f'c{i}': [*(START - 95 * DAY - 7 * i - k for k in (3, 2, 1)), START - 4 * DAY - 7 * i] for i in range(N)}
    root = files(agent, tmp_path / 'files', times)
    for _ in range(2):  # reading the files again changes nothing
        ingest(capsys, agent, root, tmp_path / 'h')
        d = compare(capsys, tmp_path, tmp_path / 'h')[0]
        assert (d['baseline']['direction'], d['tasks_with_deleted_calls'], d['weighted_per_success_bounds'][1]) == (None, N, None)


def test_only_calls_of_the_task_itself_withhold_an_answer(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    """What expired is of other sessions, from before the first task could have begun."""
    older = [(START - 30 * DAY + i * HOUR, f'x{i}', 500) for i in range(60)]
    same = ('weighted_per_success', 'weighted_per_success_bounds', 'weighted_per_success_ci95', 'baseline', 'unjoined_tasks', 'lower_bound')
    said = []
    for sub, calls in (('none', LEFT), ('older', [*older, *LEFT])):
        keep(monkeypatch, 7)
        record(clock, tmp_path / sub, calls)
        d, text = compare(capsys, tmp_path, tmp_path / sub)
        said.append({k: d[k] for k in same})
        assert d['tasks_with_deleted_calls'] == 0 and 'TOKENSCOPE_STUDY' not in text
    assert said[0] == said[1] and said[0]['baseline']['direction'] == 'lower'
    with closing(sqlite3.connect(sdk.ledger_path(tmp_path / 'older', 'bot'))) as db:
        assert db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone()[0] > 40


def test_a_task_whose_calls_are_all_deleted_says_so(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 7)
    record(clock, tmp_path / 'h', [*EARLY, *(c for c in LEFT if c[1] != 'c3')])
    d, _ = compare(capsys, tmp_path, tmp_path / 'h')
    assert d['unjoined_tasks'] == [dict(id='t3', reason='the calls of its session were deleted')] and d['tasks_with_deleted_calls'] == N


def without_notes(home):
    """The ledger as a version that did not note the sessions left it."""
    with closing(sqlite3.connect(sdk.ledger_path(home, 'bot'))) as db, db:
        db.execute('DROP TABLE deleted_sessions')
        assert db.execute('DELETE FROM ledger_meta WHERE name = ?', (core.NOTED,)).rowcount == 1


def test_calls_deleted_by_an_earlier_version_count_against_sessions_near_them(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 7)
    record(clock, tmp_path / 'h', [*EARLY, *LEFT])
    without_notes(tmp_path / 'h')
    d, text = compare(capsys, tmp_path, tmp_path / 'h')  # which sessions they were of is not known
    assert d['baseline']['direction'] is None and d['weighted_per_success_bounds'][1] is None and d['tasks_with_deleted_calls'] == N
    assert d['maybe_started_before_record_tasks'] == N and d['baseline']['tasks_with_deleted_calls'] == 2 * N and 'may have been, deleted' in text
    later = START + 40 * DAY  # tasks of long after are not doubted for ever
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'h', [*((later + i * HOUR, f'd{i}', 2000) for i in range(N)), *((later + DAY + i * HOUR, f'e{i}', 1000) for i in range(N))])
    clock[0] = later + 3 * DAY
    args = ['--results', str(results(tmp_path, 'e')), '--baseline', str(results(tmp_path, 'd'))]
    assert main(['outcomes', '--home', str(tmp_path / 'h'), '--json', *args]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['baseline']['direction'] == 'lower' and d['tasks_with_deleted_calls'] == 0


def test_the_note_of_what_went_without_one_survives_later_deletions(tmp_path, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 7)
    home = tmp_path / 'h'
    record(clock, home, [*EARLY, *LEFT])
    without_notes(home)
    path, first = sdk.ledger_path(home, 'bot'), START - 12 * DAY + (N - 1) * HOUR
    with core.reader(path) as db:
        assert core.deleted_sessions(db) == ({}, first)
    record(clock, home, [(START + 2.4 * DAY + i, 'y', 1) for i in range(3)])  # some of LEFT expire
    with core.reader(path) as db:
        noted, until = core.deleted_sessions(db)
    assert until == first and noted[core.digest('b0')][:2] == (START - 5 * DAY, START - 5 * DAY) and core.digest('c0') not in noted
    with closing(sqlite3.connect(path)) as db, db:  # an earlier version deletes again
        core.add_health(db, {'pruned': 1})
    with core.reader(path) as db:
        assert core.deleted_sessions(db)[1] >= first


def test_the_notes_are_bounded(tmp_path, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(core, 'MAX_DELETED_SESSIONS', 5)
    keep(monkeypatch, 1)
    record(clock, tmp_path, [*((START - 30 * DAY + i * HOUR, f's{i}', 1) for i in range(9)), *((START - DAY / 2 + i, 'now', 1) for i in range(3))])
    with core.reader(sdk.ledger_path(tmp_path, 'bot')) as db:
        noted, until = core.deleted_sessions(db)
        kept = {r[0] for r in db.execute('SELECT session FROM deleted_sessions')}
    assert set(noted) == kept == {core.digest(f's{i}') for i in range(4, 9)} and until == START - 30 * DAY + 3 * HOUR
    assert 's4' not in kept  # a hash, not the id


def test_the_notes_leave_room_for_calls_in_a_small_ledger(tmp_path, clock, monkeypatch):  # noqa: F811
    """One session a call: the notes of the deleted ones once filled the ledger, and then nothing was recorded any more."""
    monkeypatch.setenv(core.MAX_BYTES, str(core.MIN_LEDGER_BYTES))
    keep(monkeypatch, 7)
    record(clock, tmp_path, [(START + i * HOUR, f's{i}', 1) for i in range(1500)])  # raises LedgerFull when there is no room
    with core.reader(sdk.ledger_path(tmp_path, 'bot')) as db:
        noted, until = core.deleted_sessions(db)
    assert 100 < len(noted) < 1000 and until > START  # what went without a note is still known


def test_an_ingest_of_many_short_sessions_fits_a_small_ledger(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    monkeypatch.setenv('TOKENSCOPE_HISTORY', '0')
    monkeypatch.setenv(core.MAX_BYTES, str(core.MIN_LEDGER_BYTES))
    root = files('codex', tmp_path / 'files', {f's{i}': [START - 1000 - i * 1200] for i in range(4000)})
    assert ingest(capsys, 'codex', root, tmp_path / 'h')['ledger_full']
    with core.reader(sdk.ledger_path(tmp_path / 'h', 'codex')) as db:
        n, newest = db.execute('SELECT count(*), max(started_at) FROM requests').fetchone()
    assert n > 100 and newest == START - 1000


def test_a_deleted_call_without_a_session_may_have_been_any_tasks(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'h', LEFT)
    assert compare(capsys, tmp_path, tmp_path / 'h')[0]['baseline']['direction'] == 'lower'
    keep(monkeypatch, 1)
    record(clock, tmp_path / 'h', [(START - 3.7 * DAY, None, 5000)], agent='loose')
    keep(monkeypatch, 60)
    before = compare(capsys, tmp_path, tmp_path / 'h')[0]
    record(clock, tmp_path / 'h', [(START - i, 'z', 1) for i in range(3)], agent='loose')
    with core.reader(sdk.ledger_path(tmp_path / 'h', 'loose')) as db:
        assert db.execute('SELECT count(*) FROM requests WHERE session_id IS NULL').fetchone()[0] == 0
    after = compare(capsys, tmp_path, tmp_path / 'h')[0]
    assert (before['baseline']['direction'], after['baseline']['direction']) == (None, None)
    assert before['tasks_beside_sessionless_calls'] == after['tasks_beside_sessionless_calls'] == N


def test_an_id_whose_other_owner_lost_its_calls_is_still_shared(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path / 'h', LEFT)
    keep(monkeypatch, 1)
    record(clock, tmp_path / 'h', [(START - 6 * DAY, 'c0', 7), *((START - DAY / 2 + i, 'z', 1) for i in range(3))], agent='second')
    keep(monkeypatch, 60)
    d, _ = compare(capsys, tmp_path, tmp_path / 'h')
    assert [(u['id'], u['reason'], u['profiles']) for u in d['unjoined_tasks']] == [('t0', outcomes.SHARED_ID, ['agent:bot', 'agent:second'])]


def test_how_the_deleted_calls_were_recorded_still_counts(tmp_path, clock, monkeypatch):  # noqa: F811
    """A transcript shows no failed call, so tasks read from one are not compared with others, also when that part of them is gone."""
    keep(monkeypatch, 60)
    calls = [(f'{prefix}{side}{i}', side + str(i), START - days * DAY + i, size)
             for prefix, side, days, size in (('cx-', 'b', 5, 500), ('e', 'b', 4, 5000), ('e', 'c', 3, 1000)) for i in range(N)]
    sdk.record_many([dict(agent='bot', event_id=e, session_id=sid, outcome='success', started_at=at, input_tokens=size, output_tokens=0,
                          cached_input_tokens=0, cache_write_tokens=0) for e, sid, at, size in calls], tmp_path)
    sides = [[outcomes._task(f't{i}', True, f'{side}{i}') for i in range(N)] for side in 'bc']
    assert directions(tmp_path, sides) == [None, False, False]
    with closing(core.connect_writer(sdk.ledger_path(tmp_path, 'bot'))) as db, core.writer_transaction(db):
        core.prune(db, db.execute("SELECT event_id FROM requests WHERE event_id LIKE 'cx-%'").fetchall())
    assert directions(tmp_path, sides) == [None, False, False]


def test_groups_do_not_place_a_task_by_the_calls_that_are_left(tmp_path, capsys, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 7)
    record(clock, tmp_path / 'h', [*EARLY, *LEFT])
    g = {x['group']: x for x in compare(capsys, tmp_path, tmp_path / 'h', '--group-by', 'model')[0]['group_by']['groups']}
    assert list(g) == [outcomes.UNDECIDED] and g[outcomes.UNDECIDED]['tasks_with_deleted_calls'] == N


@pytest.mark.parametrize('rule', ['R10', 'R16'])
def test_optimise_gives_no_direction_from_the_calls_that_are_left(tmp_path, clock, monkeypatch, rule):  # noqa: F811
    """R10 compares two profiles, R16 the earlier and later tasks of one: 40 tasks of 2,000 against 40 of 3,000 + 1,000."""
    old = 'dear' if rule == 'R10' else 'bot'
    said, spread = {}, lambda i: 10 * (i % 5)
    for days in (60, 7):
        keep(monkeypatch, days)
        home = tmp_path / str(days)
        record(clock, home, [(START - 14 * DAY, 'first', 1), (START - 6 * DAY, 'first', 1)], old)
        record(clock, home, [(START - 14 * DAY, 'first', 1), (START - 6 * DAY, 'first', 1), *((START - 3 * DAY + i * 600, f'b{i}', 2000 + spread(i)) for i in range(40))], project='p')
        record(clock, home, [(START - 12 * DAY + i * 600, f'c{i}', 3000) for i in range(40)], old, project='p')
        record(clock, home, [(START - 2 * DAY + i * 600, f'c{i}', 1000 + spread(i)) for i in range(40)], old, project='p')
        outcomes.store_path(home).write_text(''.join(json.dumps(dict(id=f'{side}{i}', passed=True, session_id=f'{side}{i}', recorded_at=START - 60))
                                                     + '\n' for side in 'bc' for i in range(40)), encoding='utf-8')
        got = [f for f in optimise.build(home, days=7, now=START)['findings'] if f['rule'] == rule]
        said[days] = [f['title'] for f in got if f['observation'].get('direction') or 'more per verified success' in f['title']]
    assert said[7] == []
    # R16 orders tasks by their first call, so with all calls the dear ones come first
    assert len(said[60]) == 1 and ('agent:dear uses more' in said[60][0] if rule == 'R10' else 'are lower in the later half' in said[60][0])


def directions(home, sides):
    rows, meta = sources.load_attempts(home), sources.load_sessions(home)
    base, cur = (outcomes.join(ts, rows, meta, deleted=outcomes.Deleted.load(home)) for ts in sides)
    out = [outcomes.paired(base, cur, resamples=0)['direction']]
    return out + [outcomes.cheaper(base, cur), outcomes.cheaper(cur, base)]


def test_deleting_any_early_calls_never_creates_or_reverses_a_direction(tmp_path, clock, monkeypatch):  # noqa: F811
    """Random ledgers. Everything from before a random time goes, or a random part of it, in one or several steps."""
    keep(monkeypatch, 400)
    established = lost = 0
    for seed in range(30):
        rng, home = random.Random(seed), tmp_path / str(seed)
        cost, events = [(rng.choice((0, 1000, 6000)), rng.choice((1000, 4000))) for _ in 'bc'], []  # of the early calls, of the later one
        for (early, late), side in zip(cost, 'bc'):
            for i in range(8):
                calls = [(rng.uniform(8, 12), early)] * rng.choice((1, 1, 2)) if early else []
                events += [(START - days * DAY + k, f'{side}{i}', size * rng.uniform(0.9, 1.1)) for k, (days, size) in enumerate([*calls, (rng.uniform(1, 6), late)])]
        events.append((START - rng.uniform(6.2, 7.8) * DAY, 'between', 1))
        events.append((START - 20 * DAY, 'other', 1))
        if rng.random() < 0.2:
            events.append((START - rng.uniform(1, 12) * DAY, None, 100))
        odd = [e for e in events if seed % 3 == 0 and rng.random() < 0.05]
        for agent in ('bot', 'cli'):  # recorded as they are made, or read from a transcript
            mine = [e for e in events if (e in odd) == (agent == 'cli')]
            rows = [dict(agent=agent, event_id=f"{'cx-' if agent == 'cli' else 'e'}{n}", session_id=sid, model='m', outcome='success', started_at=at,
                         input_tokens=int(size), output_tokens=0, cached_input_tokens=0, cache_write_tokens=0) for n, (at, sid, size) in enumerate(mine)]
            assert sdk.record_many(rows, home)[1] == []
        sides = [[outcomes._task(f't{i}', rng.random() < 0.9, f'{side}{i}') for i in range(8)] for side in 'bc']
        first = directions(home, sides)
        established += first[1] or first[2]
        for _ in range(3):
            cut, part = START - rng.choice((rng.uniform(0, 13), 7.9)) * DAY, rng.choice((1, 1, 0.5))
            for agent in ('bot', 'cli'):
                path = sdk.ledger_path(home, agent)
                if path.is_file():
                    with closing(core.connect_writer(path)) as db, core.writer_transaction(db):
                        ids = db.execute('SELECT event_id FROM requests WHERE started_at < ?', (cut,)).fetchall()
                        core.prune(db, [i for i in ids if rng.random() < part])
            now = directions(home, sides)
            assert now[0] in (None, first[0]) and now[1] <= first[1] and now[2] <= first[2], (seed, first, now)
            lost += now != first
    assert established > 5 and lost > 5  # the test has something to say


def test_an_older_ledger_is_read_as_it_was(tmp_path, clock, monkeypatch):  # noqa: F811
    keep(monkeypatch, 60)
    record(clock, tmp_path, LEFT)
    path = sdk.ledger_path(tmp_path, 'bot')
    with core.reader(path) as db:
        assert core.deleted_sessions(db) == ({}, 0) and not core._has_table(db, 'deleted_sessions')
    assert outcomes.Deleted.load(tmp_path).ledgers == {} and time.time() == START
