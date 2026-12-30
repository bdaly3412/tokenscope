"""The ledger's accounting contract (docs/core.md) checked against a plain-Python model, on every case of a small domain.

Cases are listed, not random: all pairs of near-identical events, all combinations of small counts, all short operation sequences."""
import itertools
import multiprocessing
import os
import sqlite3
import time
import types
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

from tokenscope import core

FIELDS = core.TOKEN_FIELDS
SECRET = 'zq prompt text zq'
WINDOW = 1000


@pytest.fixture(autouse=True)
def _no_ledger_settings(monkeypatch):
    for name in [n for n in os.environ if n.startswith('TOKENSCOPE_')]:
        monkeypatch.delenv(name)


def identity(hook, p):
    """What makes two completions the same one, restated from docs/core.md rather than taken from the code."""
    stamp = None if p['started_at'] is None else float(p['started_at'])
    key = (hook, p['session_id'], p['api_request_id'], stamp)
    if hook == 'post_auxiliary_call':
        return (*key, p['retry_count'])
    if hook == 'api_request_error':
        return (*key, None if p['ended_at'] is None else float(p['ended_at']), p['retry_count'])
    return key


def expected_usage(usage):
    if usage is None:
        return dict.fromkeys(FIELDS)
    parts = [usage.get(k) for k in ('input_tokens', 'cache_read_tokens', 'cache_write_tokens')]
    total = usage.get('prompt_tokens')
    if None not in parts:
        if total is not None and total != sum(parts):
            return dict.fromkeys(FIELDS)  # contradictory: unknown, not a guess
        total = sum(parts)
    return dict(zip(FIELDS, (total, usage.get('output_tokens'), parts[1], parts[2], usage.get('reasoning_tokens'))))


def expected_error(hook, p):
    if hook == 'api_request_error':
        return p['error']['type'] if p['error'] else p['error_type']
    return p['error_type'] if hook == 'post_auxiliary_call' and p['error'] else None


def totals(rows):
    """Requests, null-aware sums and report counts of a list of usage dicts."""
    known = {f: [r[f] for r in rows if r[f] is not None] for f in FIELDS}
    return {'requests': len(rows), **{f: sum(v) if v else None for f, v in known.items()},
            'field_coverage': {f: len(v) for f, v in known.items()}}


def pick(data):
    return {k: data[k] for k in ('requests', *FIELDS, 'field_coverage')}


def group(p, bindings):
    if p['task_id'] in bindings:
        return 'explicit', bindings[p['task_id']]
    for prefix, key in (('hermes:', 'task_id'), ('turn:', 'turn_id'), ('session:', 'session_id')):
        if p[key] is not None:
            return 'inferred', prefix + p[key]
    return 'unallocated', None


VALUES = {'api_request_id': ['r1', 'r2'], 'session_id': [None, 's1', 's2'], 'started_at': [None, 0, 1, 2.5], 'ended_at': [None, 0, 1, 2.5],
          'retry_count': [None, 0, 1], 'turn_id': [None, 't1'], 'task_id': [None, 'h1'], 'model': [None, 'm'],
          'usage': [None, {'output_tokens': 0}, {'output_tokens': 1}], 'error': [None, {'type': 'E1'}, {'type': 'E2'}]}


@pytest.mark.parametrize('field', VALUES)
@pytest.mark.parametrize('hook', core.HOOKS)
def test_events_differing_in_one_field_are_merged_only_if_the_contract_says_so(hook, field):
    base = {'api_request_id': 'r1', 'session_id': 's1', 'started_at': 1.0, 'ended_at': 2.0, 'retry_count': 0, 'turn_id': None,
            'task_id': None, 'model': 'm', 'usage': None, 'error': {'type': 'E1'}}
    seen = [{**base, field: value} for value in VALUES[field]]
    for a in seen:
        for b in seen:
            assert (core.project(hook, a)[0] == core.project(hook, b)[0]) is (identity(hook, a) == identity(hook, b)), (a, b)


def test_every_combination_of_small_counts_reads_as_the_contract_says():
    columns = [core.REQUEST_COLUMNS.index(f) for f in FIELDS]
    small, few = (None, 0, 1, 7), (None, 0, 5)
    for fresh, read, write, output, reasoning, total in itertools.product(small, small, small, few, few, ('absent', 'sum', 'wrong')):
        usage = {'input_tokens': fresh, 'cache_read_tokens': read, 'cache_write_tokens': write, 'output_tokens': output,
                 'reasoning_tokens': reasoning}
        if total != 'absent':
            usage['prompt_tokens'] = sum(v or 0 for v in (fresh, read, write)) + (total == 'wrong')
        row = core.project('post_api_request', {'api_request_id': 'r1', 'usage': usage})
        assert dict(zip(FIELDS, (row[i] for i in columns))) == expected_usage(usage), usage


@pytest.mark.parametrize('value', [True, -1, 1.0, '5', [5], 2**31])
def test_a_count_that_is_not_an_integer_in_range_is_unknown(value):
    row = core.project('post_api_request', {'api_request_id': 'r1', 'usage': {'output_tokens': value}})
    assert row[core.REQUEST_COLUMNS.index('output_tokens')] is None


def event(hook='post_api_request', **changes):
    return hook, {'api_request_id': 'r1', 'session_id': 's1', 'started_at': 1.0, 'ended_at': 2.0, 'retry_count': 0, 'turn_id': 't1',
                  'task_id': None, 'model': 'm', 'usage': None, 'error': None, 'error_type': None, **changes}


FULL = {'input_tokens': 1, 'cache_read_tokens': 2, 'cache_write_tokens': 4, 'output_tokens': 8, 'reasoning_tokens': 0}
STEPS = {
    'main call': event(task_id='h1', usage=FULL),
    'same call, other counts': event(task_id='h1', usage={**FULL, 'output_tokens': 9}),
    'second main call': event(api_request_id='r2', task_id='h1', usage={'output_tokens': 16}),
    'auxiliary call': event('post_auxiliary_call', turn_id=None, usage={**FULL, 'prompt_tokens': 99}, error_type='E1'),
    'failed auxiliary call': event('post_auxiliary_call', retry_count=1, error=SECRET, error_type='E1'),
    'failed main call': event('api_request_error', session_id=None, turn_id=None, error={'type': 'E2'}, error_type='E1'),
    'bind h1 to a': ('h1', 'a'),
    'bind h1 to b': ('h1', 'b'),
    'half a window passes': WINDOW // 2,
    'a window passes': WINDOW + 1,
}


@pytest.mark.parametrize('first', STEPS)
def test_every_sequence_of_three_steps_reads_like_the_model(tmp_path, monkeypatch, first):
    """Record, replay, bind and expire in every order: first version wins, totals match the rows, task groups partition them."""
    clock = [0]
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(WINDOW))
    monkeypatch.setattr(core, 'time', types.SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic, sleep=time.sleep))
    for n, rest in enumerate(itertools.product(STEPS, repeat=2)):
        path, rows, bindings = tmp_path / f'{n}.sqlite3', {}, {}
        clock[0] = 10**6
        for name in (first, *rest):
            step = STEPS[name]
            if type(step) is int:
                clock[0] += step
                with closing(core.connect_writer(path)) as db:
                    assert any(not core.maintain(db, path, core.max_ledger_bytes()) for _ in range(5))
                rows = {k: v for k, v in rows.items() if v[1] >= clock[0]}
            elif type(step[1]) is str:
                core.bind_task(path, *step)
                bindings[step[0]] = step[1]
            else:
                key = identity(*step)
                assert core.record(path, *step) is (key not in rows), (first, rest)
                rows.setdefault(key, (step, clock[0] + WINDOW))
        seen, groups = core.summary(path), {}
        for (hook, p), _ in rows.values():
            groups.setdefault(group(p, bindings), []).append(expected_usage(p['usage']))
        assert pick(seen) == totals([u for g in groups.values() for u in g]), (first, rest)
        assert {(t['attribution'], t['task_id']): pick(t) for t in seen['tasks']} == {k: totals(v) for k, v in groups.items()}, (first, rest)
        with closing(sqlite3.connect(path)) as db:
            errors = Counter(r[0] for r in db.execute('SELECT error_type FROM requests'))
        assert errors == Counter(expected_error(*step) for step, _ in rows.values()), (first, rest)


@pytest.mark.parametrize('hook', core.HOOKS)
@pytest.mark.parametrize('field', ['api_mode', 'provider', 'model', 'response_model', 'session_id', 'turn_id', 'task_id', 'aux_task',
                                   'error_type', 'finish_reason', 'error', 'messages', 'response'])
def test_free_text_never_reaches_the_ledger_files(tmp_path, hook, field):
    payload = {'api_request_id': 'r1', 'first_chunk_at': 1.0, 'error': {'type': 'E2', 'message': SECRET}, field: SECRET}
    if field == 'error':
        payload['error'] = {'type': SECRET, 'message': SECRET}
    path = tmp_path / 'ledger.sqlite3'
    assert core.record(path, hook, payload)
    assert all(SECRET.encode() not in f.read_bytes() for f in tmp_path.iterdir())


@pytest.mark.parametrize('hermes, task', [('', 'job'), ('two words', 'job'), (None, 'job'), ('h1', ''), ('h1', 'two words'), ('h1', None),
                                          ('h1', 'turn:t1')])
def test_a_binding_needs_two_valid_names(tmp_path, hermes, task):
    with pytest.raises(ValueError):
        core.bind_task(tmp_path / 'ledger.sqlite3', hermes, task)
    assert not list(tmp_path.iterdir())


def _writer(path, barrier, results):
    saved, refused, crashed = [], [], None
    try:
        barrier.wait(timeout=60)
        for n in range(40):
            try:
                if core.record(path, 'post_api_request', {'api_request_id': f'r{n}', 'started_at': n, 'usage': {'output_tokens': 1}}):
                    saved.append(n)
            except sqlite3.OperationalError:
                refused.append(n)
    except Exception as error:
        crashed = repr(error)
    results.put((saved, refused, crashed))


def test_parallel_writers_store_each_event_once_or_say_so(tmp_path, monkeypatch):
    # Spawn imports this module in a fresh interpreter. Pytest may prepend the parent
    # of a checkout named tokenscope, shadowing the inner library with the plugin entry.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    path, ctx = tmp_path / 'ledger.sqlite3', multiprocessing.get_context('spawn')
    barrier, results = ctx.Barrier(4), ctx.Queue()
    workers = [ctx.Process(target=_writer, args=(path, barrier, results), daemon=True) for _ in range(4)]
    for w in workers:
        w.start()
    outcomes = [results.get(timeout=120) for _ in workers]
    for w in workers:
        w.join(30)
    assert [crashed for *_, crashed in outcomes] == [None] * 4
    saved = Counter(n for numbers, *_ in outcomes for n in numbers)
    assert set(saved.values()) <= {1}  # never claimed twice
    data = core.summary(path)
    assert data['requests'] == (data['output_tokens'] or 0) == len(saved)
    for n in set(range(40)) - set(saved):
        assert all(n in refused for _, refused, _ in outcomes)  # lost only if every writer was told
