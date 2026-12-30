"""Removing evidence cannot create a flag (docs/measurement.md): blank usage counters, keep every row, and each high flag
and flagged day of `tokenscope anomalies` must already exist on the complete data. Rows go through the real writer into
SQLite, reports come from the CLI (see test_measurement_integrity)."""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_measurement_integrity import DAY, Ledger, cli, usage

from tokenscope import anomalies
from tokenscope.cli import main

COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
NOON = time.time() // DAY * DAY + DAY / 2


def build(root, sessions):
    """sessions: [(session id, days ago, project, [usage, ...])]"""
    home = root / 'h'
    led = Ledger(home)
    for sid, k, _, calls in sessions:
        for i, use in enumerate(calls):
            led.ok(sid, NOON - k * DAY + i, use)
    led.write()
    with closing(sqlite3.connect(home / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        db.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [(s, None, None, f'/work/{p}', None) for s, _, p, _ in sessions])
    return home


def blank(home, edits):
    """edits: [(session id, call index or None for every call, counters)]. Only usage changes: every row stays."""
    with closing(sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3')) as db, db:
        for sid, call, columns in edits:
            ids = [r[0] for r in db.execute('SELECT event_id FROM requests WHERE session_id=? ORDER BY started_at', (sid,))]
            for event in ids if call is None else [ids[call]]:
                db.execute(f"UPDATE requests SET {', '.join(f'{c}=NULL' for c in columns)} WHERE event_id=?", (event,))


def report(capsys, home, *args):
    return cli(capsys, 'anomalies', '--home', home, '--by-project', '--json', *args)


def flags(d):
    """Every high flag, and every flagged day or project day in either direction."""
    out = {('session', s['session'], n) for s in d['sessions'] for n, m in s['metrics'].items()
           if m['flagged'] and m['direction'] == 'high'}
    out |= {('day', x['day'], n, m['direction']) for x in d['days'] for n, m in x['metrics'].items() if m['flagged']}
    out |= {('project', p['project'], x['day'], m['direction']) for p in d['projects'] for x in p['days']
            for m in x['metrics'].values() if m['flagged']}
    return out


def erased(capsys, tmp_path, sessions, edits, *args):
    home = build(tmp_path, sessions)
    complete = flags(report(capsys, home, *args))
    blank(home, edits)
    return complete, report(capsys, home, *args)


def rebuilding(n):
    """12 calls, the first n of them rebuild the cache."""
    return [usage(50_000, write=40_000, out=10) if i < n else usage(10_000, out=10) for i in range(12)]


def test_hidden_cache_writes_in_the_baseline_do_not_make_a_rebuild_storm(tmp_path, capsys):
    sessions = [(f'b{i}', 1 + i, 'a', rebuilding(4)) for i in range(20)] + [('target', 2, 'a', rebuilding(4))]
    edits = [(f'b{i}', c, ['cache_write_tokens']) for i in range(20) for c in range(4)]
    complete, d = erased(capsys, tmp_path, sessions, edits)
    assert not {f for f in complete if f[-1] == 'cache_rebuild_rate'}
    assert not flags(d) - complete


@pytest.mark.parametrize('column', ['output_tokens', 'input_tokens'])
def test_large_baseline_sessions_with_one_unreported_call_stay_in_the_baseline(tmp_path, capsys, column):
    sessions = [(f's{i}', 1 + i, 'a', [usage(5_000 + 100 * i, out=10)] * 2) for i in range(9)]
    sessions += [(f'big{i}', 10 + i, 'a', [usage(100_000 + 1_000 * i, out=10)] * 2) for i in range(10)]
    sessions += [('target', 2, 'a', [usage(60_000, out=10)] * 2)]
    complete, d = erased(capsys, tmp_path, sessions, [(f'big{i}', 0, [column]) for i in range(10)])
    assert not flags(d) - complete


def test_hidden_cache_reads_do_not_move_the_cache_share(tmp_path, capsys):
    mixed = lambda k: [usage(10_000, read=9_000), usage(10_000, read=2_000 + 100 * (k % 3))]
    sessions = [(f'd{k}', k, 'a', mixed(k)) for k in range(1, 21)]
    complete, d = erased(capsys, tmp_path, sessions, [(f'd{k}', 0, ['cached_input_tokens']) for k in range(2, 21)])
    assert not flags(d) - complete


def test_a_clear_outlier_is_still_flagged_when_a_few_sessions_have_an_unreported_call(tmp_path, capsys):
    sessions = [(f'b{i}', 1 + i, 'a', [usage(10_000 + 137 * i, read=2_000, out=10)] * 11) for i in range(20)]
    sessions.append(('target', 1, 'a', [usage(400_000, write=200_000, out=10)] * 11))
    columns = ['input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens']
    complete, d = erased(capsys, tmp_path, sessions, [(f'b{i}', 0, columns) for i in (2, 7, 11)])
    want = {'weighted_units', 'peak_prompt_tokens', 'cache_rebuild_rate'}
    assert {f[2] for f in complete if f[0] == 'session'} >= want
    assert {f[2] for f in flags(d) if f[0] == 'session'} >= want
    assert [a for a in d['alerts'] if a['scope'] == 'day' and a['metric'] == 'weighted_units']
    assert [a for a in d['alerts'] if a['scope'] == 'project']


def population(rng):
    """A few weeks of sessions: one call size per population, with flat, noisy, bimodal and near-empty shapes."""
    shape = rng.choice(['flat', 'noisy', 'noisy', 'bimodal', 'tiny'])
    size = rng.choice([300, 8_000, 40_000]) if shape != 'tiny' else 60
    cached, rebuild = rng.choice([0.0, 0.3, 0.9]), rng.choice([0.0, 0.0, 0.3])
    calls = rng.choice([1, 2, 11, 12])

    def call(scale):
        n = size * scale
        if shape == 'noisy':
            n *= rng.choice([0.5, 0.8, 1.0, 1.3, 2.0])
        elif shape == 'bimodal':
            n *= rng.choice([1, 6])
        n = max(int(n), 1)
        write = int(n * 0.8) if rng.random() < rebuild * scale else 0
        read = 0 if write else int(n * cached * (1 if shape == 'flat' else rng.choice([0.5, 1.0])))
        return usage(n * (6 if write else 1), read, write * 6, 0 if shape == 'tiny' else 10)

    out, days = [], rng.choice([12, 24])
    for k in range(days, 0, -1):
        for j in range(rng.choice([0, 1, 1, 2])):
            scale = rng.choice([8, 30]) if rng.random() < 0.12 else rng.choice([0.1, 1]) if rng.random() < 0.05 else 1
            extra = rng.choice([0, 0, 0, 1]) if calls > 2 else 0
            out.append((f's{k}-{j}', k, rng.choice(['a', 'a', 'b']), [call(scale) for _ in range(calls + extra)]))
    return out


def erasure(rng, sessions):
    share = rng.choice([0.03, 0.2, 0.6, 1.0])
    columns = rng.choice([['cache_write_tokens'], ['cached_input_tokens'], ['output_tokens'], ['input_tokens'],
                          ['cached_input_tokens', 'cache_write_tokens'], list(COUNTERS), None])
    one_call = rng.random() < 0.5
    edits = []
    for sid, _, _, calls in sessions:
        if rng.random() >= share:
            continue
        for c in ([rng.randrange(len(calls))] if one_call else range(len(calls))):
            edits.append((sid, c, columns or rng.sample(COUNTERS, rng.randint(1, 5))))
    return edits


@pytest.mark.parametrize('seed', range(8))
def test_erasing_usage_never_adds_a_flag(tmp_path, capsys, seed):
    rng = random.Random(seed)
    seen = 0
    for n in range(12):
        sessions = population(rng)
        args = ['--threshold', rng.choice([1, 2, 3.5]), '--min-baseline', rng.choice([1, 4, 7])]
        args += ['--seasonal'] if rng.random() < 0.15 else []
        home = build(tmp_path / str(n), sessions)
        complete = flags(report(capsys, home, *args))
        seen += len(complete)
        for round_ in range(4):  # cumulative: each round hides more than the last
            edits = erasure(rng, sessions)
            blank(home, edits)
            added = flags(report(capsys, home, *args)) - complete
            assert not added, f'seed {seed} population {n} round {round_} {args}: {json.dumps(sorted(added))}'
    assert seen > 20  # the comparison is not vacuous


def test_a_flag_on_intervals_holds_for_every_value_inside_them():
    """The rule itself, on small integers, so that ties, flat and zero-MAD baselines are common."""
    rng, claimed = random.Random(0), 0
    for _ in range(20_000):
        base = [(v, v + rng.choice([0, 0, 0, 1, 5, 40])) for v in (rng.choice([0, 1, 2, 2, 3, 20]) for _ in range(rng.randint(1, 7)))]
        own = rng.choice([0, 3, 9, 60, 400])
        own = (own, own + rng.choice([0, 0, 30]))
        floor, log = rng.choice([None, 5]), rng.random() < 0.3
        m = anomalies._metric(own[0], own, base, 1, 1, floor, log=log)
        if not m['flagged']:
            continue
        claimed += 1
        for _ in range(20):
            fill = [rng.choice([lo, hi, rng.randint(lo, hi)]) for lo, hi in base]
            x = rng.randint(*own)
            t = anomalies._metric(x, (x, x), [(v, v) for v in fill], 1, 1, floor, log=log)
            assert t['flagged'] and t['direction'] == m['direction'], (own, base, floor, log, x, fill, m, t)
    assert claimed > 500


def test_profile_keeps_a_session_with_unknown_usage_in_its_baseline(tmp_path, capsys):
    """`profile` scores sessions too: dropping the silent ones from its baseline made others look anomalous."""
    sizes = [1642, 1463, 2522, 2921, 2009, 2559, 3227, 1417, 23806, 13170, 10859]
    flagged = []
    for erased in (False, True):
        home = tmp_path / str(erased)
        led = Ledger(home)
        for i, size in enumerate(sizes):
            led.ok(f's{i}', time.time() - 3600 + i, None if erased and i == 0 else usage(size))
        led.write()
        main(['profile', '--home', str(home), '--json', '--top', '50'])
        d = json.loads(capsys.readouterr().out)
        flagged.append({s['session'] for s in d['inefficient_sessions'] if 'anomalous vs other sessions' in s['flags']})
    assert flagged[0] and flagged[1] <= flagged[0]


def test_anomaly_time_grows_with_the_sessions_not_their_square(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 3600
    led = Ledger(home)
    for i in range(12_000):
        led.ok(f's{i}', t + i * 0.01, usage(1000 + i % 97))
    led.write()
    began = time.perf_counter()
    main(['anomalies', '--home', str(home), '--json'])
    assert json.loads(capsys.readouterr().out) and time.perf_counter() - began < 8
