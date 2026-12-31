"""#197: calls that were never recorded. Filled counters do not answer that, and a known gap counts against a claim.

An uncached prompt token costs one unit, so expected numbers are worked out by hand. OpenCode rows and totals go through the
real ingest from a synthetic database, verdicts come from the CLI.
"""
import json
import random
import sqlite3
import time
from contextlib import closing

import pytest
from test_codex import ctx, line, meta, use, write
from test_json_schemas import SCHEMAS, check
from test_measurement_integrity import DAY, Ledger, cli
from test_measurement_integrity import experiment as plain_experiment

from tokenscope import capture, codex, compressexp, core, evalharness, health, history, mcpserver, opencode, sdk, webdash
from tokenscope import experiment as ex
from tokenscope.cli import main

NAME = 'agent:opencode'
TOKENS = ('tokens_input', 'tokens_output', 'tokens_reasoning', 'tokens_cache_read', 'tokens_cache_write')
NOW = time.time()
START = NOW - 2 * DAY
INF = float('inf')


def database(path, sessions):
    """sessions: (id, start, uncached prompt of its one call, prompt tokens the total has beyond it or None for no total)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"CREATE TABLE session_v2 (id TEXT, {', '.join(TOKENS)}, time_created INTEGER, time_updated INTEGER)")
        db.execute('CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INTEGER, data TEXT)')
        for sid, at, size, beyond in sessions:
            ms = int(at * 1000)
            if beyond is not None:
                db.execute('INSERT INTO session_v2 VALUES (?,?,0,0,0,0,?,?)', (sid, (size or 0) + beyond, ms, ms + 5000))
            if size is not None:
                db.execute("INSERT INTO session_message VALUES (?,?,'assistant',1,?)", ('m' + sid, sid, json.dumps(dict(
                    time=dict(created=ms, completed=ms + 2000), model=dict(providerID='p', id='m'),
                    tokens=dict(input=size, output=0, reasoning=0, cache=dict(read=0, write=0))))))
    return path


def ingest(home, tmp_path, sessions, **kw):
    return opencode.ingest(database(tmp_path / 'oc' / 'opencode.db', sessions), home, **kw)


def stored(home, agent='opencode'):
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        db.row_factory = sqlite3.Row
        return {r['session']: dict(r) for r in db.execute('SELECT * FROM session_capture')}


def state(home, name=NAME, **kw):
    return capture.ledgers(home, [name], **kw)[name]


# ---- what ingest compares ----------------------------------------------------------------------------------------------

def test_opencode_totals_are_compared_and_kept_as_counts(tmp_path):
    home = tmp_path / 'h'
    out = ingest(home, tmp_path, [('whole', START, 100, 0), ('short', START, 100, 40), ('lost', START, None, 70), ('none', START, 100, None)])
    assert out['capture'] == dict(sessions_compared=3, sessions_with_gap=2,
                                  missing_tokens=dict(input_tokens=110, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0))
    c = state(home)
    assert (c['state'], c['sessions'], c['sessions_with_gap'], c['sessions_not_checked']) == ('known_gap', 4, 2, 1)
    assert c['missing_tokens']['input_tokens'] == 110
    assert not {'whole', 'short', 'lost'} & set(stored(home))  # hashes, not ids


def test_all_counters_filled_is_not_all_calls_recorded(tmp_path, capsys):
    home = tmp_path / 'h'
    ingest(home, tmp_path, [('a', NOW - 60, 100, 40)])
    d = cli(capsys, 'health', '--home', home, '--json')
    assert check(SCHEMAS / 'health.json', d) == []
    mine = next(e for e in d['ledgers'] if e['name'] == NAME)
    assert not any(v['missing'] for v in mine['counter_coverage'].values()) and mine['unknown_usage_calls'] == 0
    assert mine['capture']['state'] == 'known_gap' and d['data_trust']['state'] == 'partial'
    assert d['data_trust']['capture'] == {NAME: 'known_gap'}
    assert d['capabilities']['opencode']['token_usage'] == 'partial'
    assert main(['health', '--home', str(home)]) == 0
    assert 'every call recorded: no, 1 of 1 sessions used more' in capsys.readouterr().out
    assert main(['week', '--home', str(home)]) == 0
    first = capsys.readouterr().out.split('\n', 1)[0]
    assert first.startswith('DATA PARTIAL: ')
    assert 'agent:opencode: its own totals count more than its recorded calls in 1 of 1 sessions, by 40 input' in first


def test_a_shortfall_is_known_per_counter():
    order = list(capture.COUNTERS)
    total = dict(input_tokens=10, output_tokens=5, cached_input_tokens=4, cache_write_tokens=3)
    calls = [dict.fromkeys(order, 1), {**dict.fromkeys(order, 1), 'cache_write_tokens': None}]
    lost = lambda **kw: capture.shortfall({**total, **kw}, calls)
    want = {k: total[k] - 2 for k in order}
    assert lost() == {**want, 'cache_write_tokens': None}  # one call did not say what it wrote
    assert lost(cached_input_tokens=None)['cached_input_tokens'] is None and lost(input_tokens=None) is None
    assert lost(output_tokens=1) is None and lost(output_tokens=2)['output_tokens'] == 0  # it holds less than the calls: it vouches for nothing


def test_nothing_missing_creates_no_ledger_and_one_gap_does(tmp_path):
    none, some = dict.fromkeys(capture.COUNTERS, 0), {**dict.fromkeys(capture.COUNTERS, 0), 'output_tokens': 1}
    path = tmp_path / 'x' / 'ledger.sqlite3'
    entry = lambda missing: dict(missing=missing, first=1, last=2)
    capture.save(path, {'a': entry(none), 'b': entry(None)})
    assert not path.exists()
    capture.save(path, {'a': entry(none), 'b': entry(some)})
    assert path.exists()


def test_a_gap_is_as_large_as_its_largest_part_and_may_be_of_any_time_when_that_is_not_known(tmp_path):
    ingest(tmp_path, tmp_path, [('s', START, 100, 0)])
    size = dict(input_tokens=10, output_tokens=0, cached_input_tokens=100, cache_write_tokens=40)  # the differences need not fit together
    capture.save(sdk.ledger_path(tmp_path, 'opencode'), {'a': dict(missing=size, first=START + 5, last=START + 10), 'b': dict(missing=size, first=None, last=None)}, now=NOW)
    found = {k[1]: v for k, v in capture.load(tmp_path).items()}
    a, b = found[capture.digest('a')], found[capture.digest('b')]
    assert a == (pytest.approx(60), START + 5, START + 10) and b == (pytest.approx(60), -INF, INF)  # 100 x 0.1 + 40 x 1.25
    assert [len(capture.within({(NAME, 'a'): a}, [NAME], START + x, START + y)) for x, y in ((10, 20), (11, 20), (0, 5), (0, 6))] == [1, 0, 0, 1]
    assert capture.load(tmp_path, mult={'m': 3, 'n': .5})[NAME, capture.digest('a')][0] == pytest.approx(180)


@pytest.mark.parametrize('entry, since, kept, want', [  # entry: (output tokens missing, first, last) of a session without calls; kept: calls from before are gone
    ((5, -9, -1), 0, None, ('not_checked', 1, 0, 0)), ((5, -9, 0), 0, None, ('known_gap', 2, 1, 0)),  # its last call may be a missing one
    ((5, None, None), 0, None, ('known_gap', 2, 1, 0)), ((5, -9, -1), None, None, ('known_gap', 2, 1, 0)), ((0, -9, 5), 0, None, ('not_checked', 1, 0, 0)),
    ((0, -9, 5), None, -5, ('not_checked', 2, 0, 1)), ((0, -5, 5), None, -5, ('not_checked', 1, 0, 0)), ((0, None, 5), None, -5, ('not_checked', 1, 0, 0)),
    ((0, -9, 5), -7, -5, ('not_checked', 2, 0, 1)), ((0, -9, 5), -5, -5, ('not_checked', 1, 0, 0)), ((0, -9, -8), -7, -5, ('not_checked', 1, 0, 0))])
def test_a_session_counts_for_a_window_that_it_may_have_run_in(tmp_path, monkeypatch, entry, since, kept, want):
    """Beside it one session with a call at START + 1 that was not compared, so nothing here is ever complete."""
    ingest(tmp_path, tmp_path, [('s', START + 1, 100, None)])
    at = lambda t: None if t is None else START + t
    missing = {**dict.fromkeys(capture.COUNTERS, 0), 'output_tokens': entry[0]}
    capture.save(sdk.ledger_path(tmp_path, 'opencode'), {'gone': dict(missing=missing, first=at(entry[1]), last=at(entry[2]))}, now=NOW)
    monkeypatch.setattr(capture, '_stored_from', lambda db: (at(kept), 'expired' if kept else None))
    got = state(tmp_path, since=at(since))
    assert (got['state'], got['sessions'], got['sessions_with_gap'], got['sessions_partly_stored']) == want and got['sessions_not_checked'] == 1
    assert got['missing_tokens']['output_tokens'] == entry[0] * want[2] and got['stored_from'] == (at(kept) if want[3] else None)


def test_every_surface_with_a_data_line_says_what_was_not_recorded(tmp_path, capsys, monkeypatch):
    home = tmp_path / 'h'
    ingest(home, tmp_path, [('a', NOW - 60, 100, 40)])
    private = home / 'profiles' / 'private-name' / 'tokenscope'
    private.mkdir(parents=True)
    core.connect_writer(private / 'ledger.sqlite3').close()
    out = mcpserver.call_tool(home, 'usage_summary', {})
    found, text = out['structuredContent']['data_trust'], out['content'][0]['text']
    assert found['capture'] == {'hermes': 'not_checked', 'opencode': 'known_gap'}
    assert '; opencode: its own totals count more than' in text and 'private-name' not in json.dumps(found) + text
    d = cli(capsys, 'share', '--home', home, '--claude-dir', tmp_path / 'none')
    assert check(SCHEMAS / 'share.json', d) == [] and d['data_trust']['capture'] == {'known_gap': 1, 'not_checked': 1}
    ledger = sdk.ledger_path(home, 'opencode')  # one ledger by its path has no profile name
    assert cli(capsys, '--db', ledger, 'stats')['data_trust']['capture'] == {'default': 'known_gap'}
    service = webdash.Service(home)
    try:
        got = service.handle('trust', {})[1]
        assert got['data_trust']['capture'][NAME] == 'known_gap' and any('did not store cannot be recovered' in x for x in got['todo'])
        assert 'every call recorded: no, 1 of 1 sessions' in json.dumps(service.handle('health', {})[1]['sections'])
    finally:
        service.close()


def test_the_view_of_one_profile_opens_no_other_ledger(tmp_path, monkeypatch):
    home, opened, reader = tmp_path / 'h', [], core.reader
    ingest(home, tmp_path, [('a', NOW - 60, 100, 40)])
    Ledger(home).write()
    monkeypatch.setattr(core, 'reader', lambda path, *a, **kw: opened.append(str(path)) or reader(path, *a, **kw))
    d = health.view(home, ['default'], shared=False)
    assert opened and not [p for p in opened if 'opencode' in p] and d['data_trust']['capture'] == {'default': 'not_checked'}


@pytest.mark.parametrize('sessions, expected', [
    ([('a', START, 100, 0)], 'reconciled'),
    ([('a', START, 100, 0), ('b', START, 100, None)], 'not_checked'),  # one not compared: never complete
    ([('a', START, 100, -30)], 'not_checked'),  # a total below its calls vouches for nothing
])
def test_only_a_ledger_compared_in_full_is_reconciled(tmp_path, sessions, expected):
    ingest(tmp_path / 'h', tmp_path, sessions)
    assert state(tmp_path / 'h')['state'] == expected


def test_a_later_ingest_replaces_the_comparison(tmp_path):
    home = tmp_path / 'h'
    for beyond, expected in ((40, 'known_gap'), (0, 'reconciled'), (-1, 'not_checked')):
        ingest(home, tmp_path, [('a', START, 100, beyond)])
        assert state(home)['state'] == expected


def test_calls_left_out_by_since_are_no_gap_and_a_dry_run_stores_nothing(tmp_path):
    home, sessions = tmp_path / 'h', [('old', NOW - 9 * DAY, 100, 0), ('new', NOW - 60, 100, 0)]
    assert ingest(home, tmp_path, sessions, dry_run=True)['capture']['sessions_compared'] == 2
    assert not sdk.ledger_path(home, 'opencode').exists()
    assert ingest(home, tmp_path, sessions, since_days=2)['capture']['sessions_with_gap'] == 0


def test_a_comparison_is_kept_as_long_as_the_history(tmp_path):
    home, path = tmp_path / 'h', sdk.ledger_path(tmp_path / 'h', 'opencode')
    ingest(home, tmp_path, [('a', START, 100, 40)])
    lost = dict(input_tokens=1, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0)
    capture.save(path, {'b': dict(missing=lost, first=START, last=START)}, now=START + 399 * DAY)
    assert len(stored(home)) == 2
    capture.save(path, {}, now=START + 401 * DAY)
    assert not stored(home)


def test_a_comparison_that_cannot_be_kept_is_reported_and_the_calls_stay(tmp_path, monkeypatch):
    def full(*a, **kw):
        raise core.LedgerFull('full')
    monkeypatch.setattr(capture, 'save', full)
    out = ingest(tmp_path / 'h', tmp_path, [('a', START, 100, 40)])
    assert out['written'] == 1 and out['issues'] == ['capture check not kept: LedgerFull']
    assert state(tmp_path / 'h')['state'] == 'not_checked'


def test_a_source_without_totals_is_not_checked_and_that_is_no_warning(tmp_path):
    Ledger(tmp_path).write()
    sdk.record(dict(agent='claude-code', event_id='cc-1', outcome='success', started_at=NOW, session_id='s', input_tokens=1,
                    output_tokens=1, cached_input_tokens=0, cache_write_tokens=0), tmp_path)
    found = health.trust(tmp_path)
    assert found['capture'] == {'default': 'not_checked', 'agent:claude-code': 'not_checked'}
    assert found['state'] == 'no_known_gaps' and not found['reasons']


# ---- Codex's running total ---------------------------------------------------------------------------------------------

def total(i, inp, out, last=None, write=True):
    """A token_count line: running total of (input, output) and, if given, the last call."""
    names = lambda a, b: {'input_tokens': a, 'cached_input_tokens': 0, 'output_tokens': b, 'reasoning_output_tokens': 0,
                          'total_tokens': a + b, **({'cache_write_input_tokens': 0} if write else {})}
    return line('event_msg', {'type': 'token_count', 'info': {'total_token_usage': names(inp, out),
                                                             **({'last_token_usage': names(*last)} if last else {})}}, i)


def call(i, inp=100, out=10):
    return use(i, f'r{i}', inp, 0, out, 0)


@pytest.mark.parametrize('lines, missing', [
    ([call(1), total(2, 100, 10, (100, 10)), call(3), total(4, 200, 20, (100, 10))], (0, 0)),
    ([total(2, 100, 10, (100, 10)), total(4, 350, 30, (100, 10))], (150, 10)),  # the total moved by more than the call
    ([call(1), total(2, 100, 10, (100, 10)), total(4, 200, 20)], (100, 10)),  # a response only the total speaks of
    ([call(1), total(2, 100, 10, (100, 10)), call(3), total(4, 100, 10, (100, 10))], (0, 0)),  # an unchanged total says nothing
    ([call(1), total(2, 500, 50, (100, 10)), call(3), total(4, 100, 10, (100, 10))], (400, 40)),  # it starts again from 0
    ([call(1), total(2, 100, 10, (100, 10)), call(3, 900, 0), call(4), total(5, 200, 20, (100, 10))], (0, 0)),  # a compaction
    ([call(1), total(2, 100, 10, (100, 10)), call(3)], (0, 0)),  # a record after the last total
])
def test_codex_running_total(tmp_path, lines, missing):
    write(tmp_path / 'c', [meta(), ctx(), *lines])
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    (row,) = stored(tmp_path / 'h', 'codex').values()
    assert (row['input_tokens'], row['output_tokens']) == missing


def test_codex_fork_starts_at_its_parents_total(tmp_path):
    write(tmp_path / 'c', [meta(forked_from_id='parent'), ctx(), call(1), total(2, 5100, 510, (100, 10))])
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    assert state(tmp_path / 'h', 'agent:codex')['state'] == 'reconciled'


def test_codex_turn_without_any_usage_is_a_gap_of_unknown_size(tmp_path):
    write(tmp_path / 'c', [meta(), ctx(), line('event_msg', {'type': 'task_complete'}, 3)])
    out = codex.ingest(tmp_path / 'c', tmp_path / 'h')
    c = state(tmp_path / 'h', 'agent:codex')
    assert out['capture']['sessions_with_gap'] == 1 and (c['state'], c['missing_tokens']) == ('known_gap', None)
    (most, *_), = capture.load(tmp_path / 'h').values()
    assert most == float('inf')


def test_codex_without_cache_writes_in_its_total_is_bounded_at_the_dearest(tmp_path):
    write(tmp_path / 'c', [meta(), ctx(), total(2, 100, 0, (100, 0), False), total(3, 300, 0, (100, 0), False)])
    codex.ingest(tmp_path / 'c', tmp_path / 'h')
    (most, *_), = capture.load(tmp_path / 'h').values()
    assert most == 125  # 100 tokens missing, any of them may have been a cache write


def test_codex_files_read_before_this_existed_are_compared_once(tmp_path):
    cdir, home = tmp_path / 'c', tmp_path / 'h'
    write(cdir, [meta(), ctx(), call(1), total(2, 100, 10, (100, 10))])
    codex.ingest(cdir, home)
    with closing(sqlite3.connect(sdk.ledger_path(home, 'codex'))) as db, db:
        db.execute('DROP TABLE session_capture')
    path = codex._checkpoint_path(home)
    marks = {k: {n: x for n, x in v.items() if n != 'capture'} for k, v in json.loads(path.read_text(encoding='utf-8')).items()}
    path.write_text(json.dumps(marks), encoding='utf-8')
    assert state(home, 'agent:codex')['state'] == 'not_checked'
    assert 'unchanged_files' not in codex.ingest(cdir, home) and state(home, 'agent:codex')['state'] == 'reconciled'
    assert codex.ingest(cdir, home)['unchanged_files'] == 1


# ---- calls that were read and are not in the ledger (#234) --------------------------------------------------------------

def test_an_old_ledger_says_what_it_no_longer_stores_and_is_not_called_broken(tmp_path, capsys):
    home = tmp_path / 'h'
    out = ingest(home, tmp_path, [(f'old{i}', NOW - (100 + i) * DAY, 100, 0) for i in range(6)] + [(f'new{i}', NOW - i * DAY - 60, 100, 0) for i in range(6)])
    assert (out['written'], out['skipped']['older_than_kept'], out['capture']['sessions_compared']) == (6, 6, 12)
    c = state(home)
    assert (c['state'], c['sessions'], c['sessions_partly_stored'], c['not_stored_because']) == ('partly_stored', 12, 6, 'expired')
    assert NOW - 91 * DAY <= c['stored_from'] <= NOW - 89 * DAY and not c['sessions_with_gap'] and c['missing_tokens']['input_tokens'] == 0
    recent = state(home, since=NOW - 7 * DAY)  # nothing of this window is gone
    assert (recent['state'], recent['sessions_partly_stored'], recent['stored_from']) == ('reconciled', 0, None)
    assert state(home, since=NOW - 7 * DAY, summed=True) == recent and state(home, summed=True)['state'] == 'reconciled'
    d = cli(capsys, 'health', '--home', home, '--json')
    assert check(SCHEMAS / 'health.json', d) == []
    assert d['data_trust']['state'] == 'no_known_gaps' and d['data_trust']['reasons'] == [] and d['data_trust']['capture'] == {NAME: 'partly_stored'}
    assert main(['health', '--home', str(home)]) == 0
    text = capsys.readouterr().out
    assert 'every call recorded: yes, when they were read, by its own totals (12 sessions); calls from before 20' in text and 'are no longer stored\n' in text
    assert cli(capsys, 'week', '--home', home, '--json')['data_trust']['capture'] == {NAME: 'reconciled'}
    d = cli(capsys, 'share', '--home', home, '--days', '365')
    assert check(SCHEMAS / 'share.json', d) == [] and d['data_trust']['capture'] == {'partly_stored': 1}


def test_a_full_ledger_does_not_hold_all_that_was_read(tmp_path, monkeypatch):
    home = tmp_path / 'h'
    monkeypatch.setenv('TOKENSCOPE_MAX_BYTES', '700000')
    path = database(tmp_path / 'oc' / 'opencode.db', [(f's{d}', NOW - d * DAY, 100, 9900) for d in range(1, 21)])  # 100 calls each
    with closing(sqlite3.connect(path)) as db, db:
        for k in range(1, 100):
            db.execute("INSERT INTO session_message SELECT id || '-' || ?, session_id, type, seq, json_set(data, '$.time.created', "
                       "json_extract(data, '$.time.created') + ?) FROM session_message WHERE id IN (SELECT 'm' || id FROM session_v2)", (k, k))
    out = opencode.ingest(path, home)
    assert out['skipped']['ledger_full'] > 100 and out['capture']['sessions_with_gap'] == 0 and 'issues' not in out
    c = state(home)
    assert (c['state'], c['not_stored_because'], c['sessions']) == ('partly_stored', 'ledger_full', 20) and 1 < c['sessions_partly_stored'] < 20
    assert 'the ledger is full' in capture.not_stored(c)
    assert state(home, since=c['stored_from'] + DAY)['state'] == 'reconciled'


def test_calls_that_a_shorter_first_ingest_left_out_are_said_until_all_is_read(tmp_path):
    home, sessions = tmp_path / 'h', [('old', NOW - 9 * DAY, 100, 0), ('new', NOW - 60, 100, 0)]
    ingest(home, tmp_path, sessions, since_days=2)
    c = state(home)
    assert (c['state'], c['sessions_partly_stored'], c['not_stored_because']) == ('partly_stored', 1, 'not_read') and '--since' in capture.not_stored(c)
    assert state(home, since=NOW - DAY)['state'] == 'reconciled'
    ingest(home, tmp_path, sessions)
    assert state(home)['state'] == 'reconciled'
    ingest(home, tmp_path, sessions, since_days=2)  # everything is stored by now
    assert state(home)['state'] == 'reconciled'


def test_a_known_gap_and_a_session_that_was_not_compared_come_first(tmp_path):
    old = ('old', NOW - 100 * DAY, 100, 0)
    for i, (other, expected) in enumerate(((40, 'known_gap'), (None, 'not_checked'))):
        home = tmp_path / f'h{i}'
        ingest(home, tmp_path, [old, ('new', NOW - 60, 100, other)])
        c = state(home)
        assert (c['state'], c['sessions_partly_stored']) == (expected, 1)
        assert any('no longer stored' in n for n in capture.beside(home, [NAME])['notes'])


# ---- verdicts ----------------------------------------------------------------------------------------------------------

def experiment(tmp_path, capsys, hidden=0, hidden_before=0, before=2000, after=1000):
    """30 sessions of one fully reported call on each side of a change; `hidden`: tokens the total of each later one has beyond it."""
    home, store = tmp_path / 'h', tmp_path / 'x.json'
    ingest(home, tmp_path, [(f'b{i}', START - DAY + 600 * i, before, hidden_before) for i in range(30)]
           + [(f'a{i}', START + 3600 + 600 * i, after, hidden) for i in range(30)])
    store.write_text(json.dumps({'experiments': [dict(name='e', lever='target_ratio', expected=None, profiles=[NAME], note='', started_at=START,
                                                      created_at=START, stopped_at=None, decision=dict(at=NOW, set_at=START, moved=[]),
                                                      config_at_start={NAME: {}})]}), encoding='utf-8')
    args = 'experiment', '--store', store, '--home', home, 'report', 'e'
    r = cli(capsys, *args, '--json')
    assert r['before']['unknown_usage_calls'] == r['after']['unknown_usage_calls'] == 0  # every counter is filled
    assert main([str(a) for a in args]) == 0
    return r, capsys.readouterr().out


@pytest.mark.parametrize('hidden, improved', [(0, True), (500, True), (900, False), (5000, False)])
def test_moving_work_into_calls_that_are_not_stored_is_no_saving(tmp_path, capsys, hidden, improved):
    r, text = experiment(tmp_path, capsys, hidden)  # 1,000 + hidden against 2,000: a 10% fall holds up to 800
    v = r['vs_same_length']
    assert v['verdict'].startswith('improved') is improved
    assert r['after']['capture_gap_sessions'] == (30 if hidden else 0) and r['after']['capture_gap_at_most'] == 30 * hidden
    assert r['capture']['profiles'] == {NAME: 'known_gap' if hidden else 'reconciled'}
    if not improved:
        assert v['verdict'] == 'inconclusive (some usage unknown)' and '30 sessions with use that their source counted' in v['note']
        assert 'capture: agent:opencode: its own totals count more' in text


def test_a_gap_before_the_change_makes_no_saving_and_can_hide_a_rise(tmp_path, capsys):
    said = lambda sub, **kw: experiment(tmp_path / sub, capsys, **kw)[0]['vs_same_length']['verdict']
    assert not said('1', before=1000, hidden_before=5000).startswith(('improved', 'worse'))
    assert said('2', before=1000, after=2000) == 'worse'
    assert not said('3', before=1000, after=2000, hidden_before=5000).startswith(('improved', 'worse'))


def test_not_checked_is_stated_beside_the_verdict_and_withholds_nothing(tmp_path, capsys):
    r = plain_experiment(tmp_path, capsys, 2000, 1000)
    assert r['vs_same_length']['verdict'].startswith('improved')
    assert r['capture']['profiles'] == {'default': 'not_checked'} and 'is not checked' in r['capture']['notes'][0]


@pytest.mark.parametrize('hidden, direction', [(0, 'lower'), (500, 'lower'), (5000, None)])
def test_cost_per_accepted_task_counts_the_gap(tmp_path, capsys, hidden, direction):
    home = tmp_path / 'h'
    ingest(home, tmp_path, [('start', START - DAY, 1, 0)] + [(f'b{i}', START + 600 * i, 2000, 0) for i in range(12)]
           + [(f'a{i}', START + DAY + 600 * i, 1000, hidden) for i in range(12)])
    files = []
    for side in 'ba':
        files.append(tmp_path / f'{side}.jsonl')
        files[-1].write_text('\n'.join(json.dumps(dict(id=f't{i}', passed=True, session_id=f'{side}{i}')) for i in range(12)), encoding='utf-8')
    d = cli(capsys, 'outcomes', '--home', home, '--baseline', files[0], '--results', files[1], '--json')
    assert d['baseline']['direction'] == direction
    assert d['weighted_per_success'] == 1000 and d['weighted_per_success_bounds'] == [1000, 1000 + hidden]
    assert d['lower_bound'] is bool(hidden) and d['tasks_with_capture_gap'] == (12 if hidden else 0)
    assert (d['baseline']['difference'] is None) is bool(hidden)


@pytest.mark.parametrize('hidden, verdict', [(0, 'improvement'), (500, 'improvement'), (5000, 'inconclusive')])
def test_eval_and_compress_experiment_set_the_gap_against_the_cheaper_run(tmp_path, hidden, verdict):
    home, runs = tmp_path / 'h', []
    ingest(home, tmp_path, [(f'b{i}', START + 100 * i + 1, 2000, 0) for i in range(20)]
           + [(f'h{i}', START + DAY + 100 * i + 1, 1000 - i, hidden) for i in range(20)])
    for k, name in enumerate(('base', 'head')):
        at = START + k * DAY
        attempts = [dict(task=f't{i}', attempt=0, passed=True, reason='x', started_at=at + 100 * i, ended_at=at + 100 * i + 50) for i in range(20)]
        priced = {}
        found = evalharness.attach_costs(home, attempts, {f't{i}': True for i in range(20)}, at - 1, [NAME], priced)
        runs.append(dict(run_id=name, label=name, suite_sha256='h', attempts=attempts, capture=found, pricing=priced))
    r, _ = evalharness.compare_runs(*runs)
    assert r['metrics']['cost_per_accepted']['verdict'] == verdict
    assert all(a['cost']['status'] == 'known' for a in runs[1]['attempts'])
    text = evalharness.render(r)
    assert ('capture (' in text) is bool(hidden) and (verdict != 'inconclusive' or '20 attempts include use that their source' in text)
    # one ratio nearer to the rest can narrow a paired interval, so there a gap of any size withholds the saving
    pairs = {f't{i}': [(b, a)] for i, (b, a) in enumerate(zip(runs[0]['attempts'], runs[1]['attempts']))}
    assert compressexp._compare(pairs, 0.05, 0, 200, 'x')['cost_ratio']['verdict'] == ('too little data' if hidden else 'saves')


def test_a_run_made_before_the_check_says_so():
    a = [dict(task='t', attempt=0, passed=True, started_at=0, ended_at=1, cost=dict(status='known', weighted=1, ttfc_s=[]))]
    r, _ = evalharness.compare_runs(*[dict(run_id=x, label=x, suite_sha256='h', attempts=a) for x in 'ab'])
    assert r['capture'] == dict(base=None, head=None)
    assert 'capture (base, head): whether every call was recorded is not checked' in evalharness.render(r)


@pytest.mark.parametrize('hidden, verdict', [(0, 'improved'), (500, 'improved'), (5000, 'inconclusive (some usage unknown)')])
def test_history_counts_the_gap(tmp_path, hidden, verdict):
    today, home = int(NOW // DAY), tmp_path / 'h'
    at = lambda day, i: (today - day) * DAY + 3600 + 600 * i
    ingest(home, tmp_path, [('first', at(16, 0), 1, 0)] + [(f'{d}-{i}', at(d, i), 2000 if d > 7 else 1000, 0 if d > 7 else hidden)
                                                          for d in range(1, 15) for i in range(5)])
    r = history.build(home, days=7, now=today * DAY + DAY // 2, store=tmp_path / 'none.json')
    assert check(SCHEMAS / 'history.json', json.loads(json.dumps(r))) == []
    assert r['cost']['verdict'].startswith(verdict), (r['cost'], r['reasons'])
    assert r['capture'] == {NAME: 'known_gap' if hidden else 'reconciled'}
    lo, hi = r['periods']['after']['weighted_bounds']
    assert lo == 35_000 and 0 <= hi - lo - 35 * hidden <= 1
    assert r['periods']['after']['comparison']['capture_gap_at_most'] == 35 * hidden


def test_a_gap_of_unknown_size_leaves_the_days_of_its_session_without_an_upper_end(tmp_path):
    today, home = int(NOW // DAY), tmp_path / 'h'
    ingest(home, tmp_path, [(f's{d}', (today - d) * DAY + 3600, 1000, 0) for d in range(1, 17)])
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db, db:
        assert db.execute('UPDATE session_capture SET input_tokens = NULL WHERE session = ?', (capture.digest('s3'),)).rowcount == 1
    r = history.build(home, days=7, now=today * DAY + DAY // 2, store=tmp_path / 'none.json')
    assert [14 - i for i, x in enumerate(r['daily']) if x['weighted_bounds'] != [1000, 1000]] == [3]
    assert r['daily'][11]['weighted_bounds'] == [1000, None] and r['periods']['after']['weighted_bounds'] == [7000, None]
    assert r['periods']['before']['weighted_bounds'] == [7000, 7000]


def test_a_gap_can_only_take_a_claim_away():
    """Random sides: whatever is missing on either, no verdict becomes a claim that the calls alone did not make."""
    rng = random.Random(197)
    row = lambda sid, t, n: dict(event_id=f'e{sid}', profile=NAME, session_id=sid, model='m', kind='main', outcome='success', aux_task=None,
                                 started_at=t, ended_at=t + 1, input_tokens=n, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0)
    claims = 0
    for _ in range(40):
        level = rng.choice((500, 1000, 1700, 2500))
        rows = ([row(f'b{i}', i, rng.randint(1200, 2400)) for i in range(30)]
                + [row(f'a{i}', 1000 + i, rng.randint(level // 2, level)) for i in range(30)])
        gaps = {(NAME, r['session_id']): (rng.choice((10, 800, 6000)), r['started_at'], r['ended_at']) for r in rows if rng.random() < 0.3}
        plain, short = (ex.compare(*ex._compare_profiles(rows, {}, {}, [NAME], (0, 1000, 2000), {}, {}, [], g)[:2])['verdict']
                        for g in ({}, gaps))
        assert short == plain or not short.startswith(('improved', 'worse')), (plain, short)
        claims += short.startswith('improved')
    assert claims  # some savings are large enough to survive


def test_a_session_without_any_count_is_not_said_to_be_compared_with_a_total():
    unsized = dict(missing=capture.UNSIZED, first=None, last=None)
    line = capture.compared('codex', capture.summary({'a': unsized}))
    assert 'compared with' not in line and 'at least' not in line
    assert line == "codex: 1 sessions made calls and left no count of tokens, so what they used is not known"
    whole = dict(missing=dict.fromkeys(capture.COUNTERS, 0), first=None, last=None)
    assert capture.compared('codex', capture.summary({'a': unsized, 'b': whole})) == (
        "compared with codex's own totals: 1 sessions, 0 with use that is not in its recorded calls; "
        '1 sessions made calls and left no count of tokens, so what they used is not known')
