"""Which calls belong to a task when work moves, resumes, is delegated, is recorded twice or is partly removed.

Everything goes through the real ingest path (hook writer, SDK, `ingest claude-code`, `ingest codex`) and the CLI. A relation that no
source recorded is reported as not known; it is never invented (docs/measurement.md, "Tasks").
"""
import json
import os
import time
from contextlib import closing

import pytest
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import HOUR, line, results, state, text

from tokenscope import core, sdk


def outcome(tmp_path, capsys, home, *tasks):
    f = results(tmp_path / 'r.jsonl', [dict(dict(passed=True), **t) for t in tasks])
    return cli(capsys, 'outcomes', '--results', f, '--home', home, '--json')


def ledger(home, profile='default'):
    led = Ledger(home, profile)
    led.ok('before', time.time() - 90 * HOUR, usage(1))  # the profile's record starts well before the task
    return led


# --- hand-over, resume, delegation -------------------------------------------------------------------------------------

@pytest.mark.parametrize('recorded', [True, False])
def test_a_task_handed_to_another_agent(recorded, tmp_path, capsys):
    """1,000 units by the first agent, 4,000 by the second. Only a recorded parent ties the second part to the task."""
    home, t = tmp_path / 'h', time.time() - HOUR
    a, b = ledger(home), ledger(home, 'coder')
    a.ok('first', t, usage(1000)), b.ok('second', t + 60, usage(4000))
    a.write(), b.write()
    state(home, [('first', None, t)])
    state(home, [('second', 'first' if recorded else None, t + 60)], 'coder')
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='first'))
    assert d['weighted_per_success'] == (5000 if recorded else 1000)
    assert d['use']['not_tied']['weighted'] == (2 if recorded else 4002)  # an unrecorded hand-over stays visible as use of no task


def test_a_session_resumed_after_its_result_is_said(tmp_path, capsys):
    """The task was accepted after 1,000 units. Three days later the same session is resumed for 9,000 more: whether that was still
    the task is not recorded, so the calls count and the report says how many there are."""
    home, t = tmp_path / 'h', time.time() - 80 * HOUR
    led = ledger(home)
    led.ok('s', t, usage(1000)), led.ok('s', t + 72 * HOUR, usage(9000))
    led.write()
    state(home, [('s', None, t)])
    task = dict(id='x', session_id='s', recorded_at=t + 60)
    d = outcome(tmp_path, capsys, home, task)
    assert d['weighted_per_success'] == 10_000 and d['after_result'] == dict(tasks=1, calls=1, weighted=9000)
    assert '9,000 units' in line(text(capsys, 'outcomes', '--results', tmp_path / 'r.jsonl', '--home', home), '1 tasks went on after')


def test_a_session_resumed_from_before_the_record_is_a_lower_bound(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - HOUR
    led = ledger(home)
    led.ok('s', t, usage(1000))
    led.write()
    state(home, [('s', None, t - 200 * HOUR)])
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='s'))
    assert d['lower_bound'] and d['weighted_per_success_bounds'] == [1000, None]


def test_a_delegation_cycle_counts_each_call_once(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - HOUR
    led = ledger(home)
    led.ok('a', t, usage(100)), led.ok('b', t + 1, usage(20)), led.ok('c', t + 2, usage(3))
    led.write()
    state(home, [('a', 'c', t), ('b', 'a', t), ('c', 'b', t)])
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='a'), dict(id='y', session_id='b'))
    assert d['total_weighted'] == 123 and d['overlapping_tasks'] == 2 and d['use']['tied']['weighted'] == 123


def test_a_parent_that_left_no_calls_makes_its_task_a_lower_bound(tmp_path, capsys):
    """The child's 500 units are known; the parent is recorded, or only named by the child, and has no rows."""
    home, t = tmp_path / 'h', time.time() - HOUR
    led = ledger(home)
    led.ok('kid', t, usage(500)), led.ok('orphan', t, usage(70))
    led.write()
    state(home, [('parent', None, t), ('kid', 'parent', t), ('orphan', 'nowhere', t)])
    for sid, known in (('parent', 500), ('nowhere', 70)):
        d = outcome(tmp_path, capsys, home, dict(id='x', session_id=sid))
        assert d['weighted_per_success'] == known and d['lower_bound'] and d['weighted_per_success_bounds'] == [known, None]
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='orphan'))  # its own calls are all there
    assert d['weighted_per_success_bounds'] == [70, 70]


@pytest.mark.parametrize('has_rows', [True, False])
def test_a_child_in_another_profile(has_rows, tmp_path, capsys):
    """The child ran in `coder`. With rows in coder's ledger it is part of the task; without, the task is a lower bound."""
    home, t = tmp_path / 'h', time.time() - HOUR
    a, b = ledger(home), ledger(home, 'coder')
    a.ok('p', t, usage(1000))
    if has_rows:
        b.ok('kid', t + 5, usage(300))
    a.write(), b.write()
    state(home, [('p', None, t)])
    state(home, [('kid', 'p', t + 5)], 'coder')
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='p'))
    assert d['weighted_per_success_bounds'] == ([1300, 1300] if has_rows else [1000, None])


# --- retention ---------------------------------------------------------------------------------------------------------

def test_a_task_whose_first_calls_were_removed_does_not_look_cheap(tmp_path, capsys):
    """Three calls of 1,000; housekeeping removed the first two. What is left is at least 1,000, not 1,000."""
    home, t = tmp_path / 'h', time.time() - 5 * HOUR
    led = Ledger(home)
    for i in range(3):
        led.ok('s', t + i * HOUR, usage(1000))
    led.ok('later', t + 4 * HOUR, usage(1000))
    led.write()
    with closing(core.connect_writer(led.path)) as db:
        with core.writer_transaction(db):  # received long ago: past retention
            db.execute('''UPDATE request_receipts SET retain_until = 1 WHERE event_id IN
                          (SELECT event_id FROM requests ORDER BY started_at LIMIT 2)''')
        core.maintain(db, led.path, core.max_ledger_bytes())
    state(home, [('s', None, t - 1), ('later', None, t + 4 * HOUR - 1)])
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='s'))
    assert d['weighted_per_success'] == 1000 and d['lower_bound'] and d['weighted_per_success_bounds'] == [1000, None]
    d = outcome(tmp_path, capsys, home, dict(id='y', session_id='later'))
    assert not d['lower_bound'] and d['weighted_per_success_bounds'] == [1000, 1000]


# --- the same request twice --------------------------------------------------------------------------------------------

T0 = time.time() - 10 * HOUR


def iso(at):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(at)) + 'Z'


def said(n, sid='s', out=0, **extra):
    return json.dumps(dict(type='assistant', timestamp=iso(T0 + n), sessionId=sid, requestId=f'req_{n}', message=dict(
        id=f'msg_{n}', model='m', usage=dict(input_tokens=1000, cache_read_input_tokens=0, cache_creation_input_tokens=0, output_tokens=out)), **extra))


def transcript(tmp_path, name, *lines):
    f = tmp_path / 'claude' / 'proj' / f'{name}.jsonl'
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.utime(f, (T0 + HOUR, T0 + HOUR))  # finished long ago: no response is still streaming


def ingest(tmp_path, capsys, home):
    return cli(capsys, 'ingest', 'claude-code', '--claude-dir', tmp_path / 'claude', '--home', home, '--json')


@pytest.mark.parametrize('sdk_first', [True, False])
def test_one_request_from_the_sdk_and_from_the_transcript_counts_once(sdk_first, tmp_path, capsys):
    """A script records its call with the provider's request id; Claude Code's transcript has the same request. 1,000 units, once.
    A second SDK event with its own request id is another call."""
    home = tmp_path / 'h'
    transcript(tmp_path, 's', said(1))
    events = [dict(agent='claude-code', event_id=f'mine-{n}', request_id=f'req_{n}', outcome='success', started_at=T0 + n, session_id='s', model='m',
                   input_tokens=1000, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0) for n in (1, 2)]
    steps = [lambda: sdk.record_many(events, home), lambda: ingest(tmp_path, capsys, home)]
    for step in steps if sdk_first else steps[::-1]:
        step()
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='s'))
    assert d['weighted_per_success'] == 2000 and d['attempts'] == 2


def test_sdk_events_that_share_a_request_id_are_separate_calls(tmp_path, capsys):
    """Within one source the event id decides: a logical request id may cover several attempts (docs/sdk.md)."""
    home = tmp_path / 'h'
    sdk.record_many([dict(agent='bot', event_id=f'e{n}', request_id='same', outcome='success', started_at=T0 + n, session_id='s', input_tokens=10,
                          output_tokens=0, cached_input_tokens=0, cache_write_tokens=0) for n in (1, 2)], home)
    assert outcome(tmp_path, capsys, home, dict(id='x', session_id='s'))['total_weighted'] == 20


def test_ingesting_a_transcript_again_after_it_grew_or_in_another_order(tmp_path, capsys):
    """Three responses; the last one is first seen half written (50 of 100 output tokens). 3 x 1,000 + 100 x 5 = 3,500, however often
    and in whatever order the files are read."""
    totals = []
    for case in ('grown', 'at once', 'reversed'):
        home, claude = tmp_path / case, tmp_path / case
        if case == 'grown':
            transcript(claude, 's', said(1), said(2, out=50))
            ingest(claude, capsys, home), ingest(claude, capsys, home)
            transcript(claude, 's', said(1), said(2, out=50), said(2, out=100))
            transcript(claude, 'z', said(3))
            ingest(claude, capsys, home)
        else:
            names = ('s', 'z') if case == 'at once' else ('z', 'a')  # file order is name order
            transcript(claude, names[0], said(1), said(2, out=50), said(2, out=100))
            transcript(claude, names[1], said(3))
        ingest(claude, capsys, home)
        d = outcome(tmp_path, capsys, home, dict(id='x', session_id='s'))
        totals.append((d['weighted_per_success'], d['attempts']))
    assert totals == [(3500, 3)] * 3


@pytest.mark.parametrize('names', [('a', 'b'), ('b', 'a')])
def test_a_forked_transcript_keeps_shared_responses_with_the_session_that_made_them(names, tmp_path, capsys):
    """Session `old` made responses 1 and 2. A branch copied both into a new file under the id `new`, with `forkedFrom` naming `old`, and
    added response 3. The calls exist once: 2,000 units belong to `old`, 1,000 to `new`, whatever the files are called."""
    home, copied = tmp_path / 'h', dict(forkedFrom=dict(sessionId='old', messageUuid='u'))
    transcript(tmp_path, names[0], said(1, 'old'), said(2, 'old'))
    transcript(tmp_path, names[1], said(1, 'new', **copied), said(2, 'new', **copied), said(3, 'new'))
    ingest(tmp_path, capsys, home)
    d = [outcome(tmp_path, capsys, home, dict(id='x', session_id=s))['total_weighted'] for s in ('old', 'new')]
    assert d == [2000, 1000]


def test_copies_that_do_not_say_whose_they_are_belong_to_no_session(tmp_path, capsys):
    """`--fork-session` copies lines without a mark. Which of the two sessions made responses 1 and 2 is not recorded, so neither gets
    them by the accident of a file name: their 2,000 units stay visible as tied to no task."""
    home = tmp_path / 'h'
    transcript(tmp_path, 'a', said(1, 'new'), said(2, 'new'), said(3, 'new'))
    transcript(tmp_path, 'b', said(1, 'old'), said(2, 'old'), said(4, 'old'))
    ingest(tmp_path, capsys, home)
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='old'), dict(id='y', session_id='new'))
    assert (d['use']['tied']['weighted'], d['use']['not_tied']['weighted']) == (2000, 2000)


def test_a_codex_subagent_is_not_silently_missing(tmp_path, capsys):
    """Codex says that a thread is a subagent's; the ledger has no column for its parent. The use must stay visible as tied to no task."""
    home = tmp_path / 'h'
    day = tmp_path / 'codex' / 'sessions' / '2026' / '01' / '01'
    day.mkdir(parents=True)
    for sid, source, inp in (('main', 'cli', 1000), ('sub', dict(subagent=dict(thread_spawn=dict(parent_thread_id='main'))), 4000)):
        use = dict(input_tokens=inp, cached_input_tokens=0, cache_write_input_tokens=0, output_tokens=0, reasoning_output_tokens=0)
        (day / f'rollout-{sid}.jsonl').write_text('\n'.join(json.dumps(dict(timestamp=iso(T0), type=k, payload=p)) for k, p in (
            ('session_meta', dict(id=sid, source=source)), ('turn_context', dict(model='m')),
            ('token_usage_record', dict(thread_id=sid, response_id=f'r-{sid}', usage=use)))) + '\n', encoding='utf-8')
    cli(capsys, 'ingest', 'codex', '--codex-dir', tmp_path / 'codex', '--home', home, '--json')
    d = outcome(tmp_path, capsys, home, dict(id='x', session_id='main'))
    assert (d['use']['tied']['weighted'], d['use']['not_tied']['weighted']) == (1000, 4000)
    assert d['start_not_recorded_tasks'] == 1
