"""`tokenscope session` (docs/session.md): one session is named without guessing, its figures are those of the other reports, and
what a source cannot say is said, never shown as none. Homes are synthetic; expected figures are read off the calls written."""
import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import replace

import pytest
from synthetic_homes import AGENTS, INGESTED, LENGTH, NOW, Call, Home, scenario
from test_composition import SECRET, Claude, call, result, use
from test_json_schemas import SCHEMAS, check
from test_refresh import VARIABLE
from test_reingest import MODULE, files

from tokenscope import refresh, sdk, session, sources
from tokenscope.cli import main

START = NOW - 86_400


def chat(sid, n=0, start=START, steps=((1_000, 0, 9_000), (1_000, 10_000, 1_000), (1_000, 12_000, 1_000)), **kw):
    """One session: (fresh, read, written) per call, a minute apart."""
    return [Call(n + i, sid, start + 60 * i, fresh=f, read=r, write=w, **kw) for i, (f, r, w) in enumerate(steps)]


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def ask(home, *args, **kw):
    return home.cli('session', *args, '--home', home.home, '--claude-dir', home.dirs['claude-code'], **kw)


def doc(home, *args):
    """The JSON of one session, checked against its schema. The text is made too, so that no state breaks it."""
    d = json.loads(ask(home, *args, '--json'))
    assert check(SCHEMAS / 'session.json', d) == []
    assert ask(home, *args)
    return d['session']


def refused(home, *args):
    assert ask(home, *args, '--json', ok=(3,)) == ''  # nothing on standard output that a script could take for an answer
    return home.stderr


def ledger_of(agent):
    return 'default' if agent == 'hermes' else f'agent:{agent}'


def short(sid):
    return sources.sid8(sid)


def in_one(home, agent, calls):
    home.add(agent, calls)
    if agent in INGESTED:
        home.ingest(agent)
    return home


# ---- which session ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('agent', AGENTS)
def test_the_short_id_its_start_the_full_id_and_latest_name_one_session(home, agent):
    in_one(home, agent, chat('older') + chat('newer', 10, START + 7_200))
    for name in (short('newer'), short('newer').upper(), short('newer')[:6], 'newer', f'{ledger_of(agent)}/newer',
                 f'{ledger_of(agent)}/{short("newer")}', 'latest'):
        assert doc(home, name)['session'] == short('newer'), name


def test_an_unknown_id_names_the_newest_sessions(home):
    home.add('hermes', chat('older') + chat('newer', 10, START + 7_200))
    said = refused(home, 'zzz')
    assert "no session 'zzz'" in said and said.index(short('newer')) < said.index(short('older'))
    assert 'newer' not in said and 'older' not in said  # the agent's own ids are not printed
    assert 'no session' in refused(home, '') and 'no session' in refused(home, 'other/' + short('newer'))


def test_an_id_that_two_sessions_have_is_not_guessed(home):
    home.add('hermes', chat('same')).add('hermes', chat('same', 10), profile='coder')
    for name in ('same', short('same')):
        said = refused(home, name)
        assert 'names 2 sessions' in said and f'default/{short("same")}' in said and f'coder/{short("same")}' in said
    for profile in ('default', 'coder'):
        assert doc(home, f'{profile}/{short("same")}')['profile'] == doc(home, 'same', '--profile', profile)['profile'] == profile


def test_a_prefix_of_several_short_ids_names_them(home):
    names = [f's{i}' for i in range(40)]
    letter = max('0123456789abcdef', key=lambda x: sum(short(n)[0] == x for n in names))
    home.add('hermes', [c for i, n in enumerate(names) for c in chat(n, 10 * i, START + i)])
    said = refused(home, letter)
    assert 'name one of them' in said and {x.split('/')[1][0] for x in said.splitlines() if x.startswith('  default/')} == {letter}


def test_latest_is_refused_when_two_share_the_newest_time(home):
    home.add('hermes', chat('one') + chat('two', 10))
    said = refused(home, 'latest')
    assert '2 sessions share the newest call time' in said and short('one') in said and short('two') in said


def test_a_session_really_called_latest_is_that_session(home):
    home.add('hermes', chat('latest') + chat('newer', 10, START + 7_200))
    assert doc(home, 'latest')['session'] == short('latest')


def test_calls_without_a_time_are_counted_and_a_session_of_only_those_is_refused(home):
    home.add('hermes', [replace(c, at=None) for c in chat('none')])
    home.add('hermes', [replace(c, at=None) if i == 1 else c for i, c in enumerate(chat('some', 10))])
    assert 'none of the 3 calls' in refused(home, 'none')
    d = doc(home, 'some')
    assert (d['calls'], d['undated_calls']) == (2, 1) and '1 more calls have no usable start time' in ask(home, 'some')


def test_a_home_without_a_ledger_and_a_damaged_one(home):
    refused(home, 'latest')
    home.add('hermes', chat('here')).add('hermes', chat('there', 10), profile='coder')
    home.ledger('coder').write_bytes(b'not a database' * 500)
    assert 'The ledger of coder could not be read' in refused(home, 'there')
    out = json.loads(ask(home, 'here', '--json'))
    assert out['unreadable_ledgers'] == ['coder'] and 'coder' in home.stderr and 'INCOMPLETE' in ask(home, 'here')
    children = out['session']['children']  # a child can be in that ledger
    assert children['state'] == 'partial' and 'coder' in children['reason']


def test_one_ledger_can_be_named(home):
    home.add('hermes', chat('one')).add('hermes', chat('one', 10), profile='coder')
    d = json.loads(home.cli('--db', home.ledger('coder'), 'session', 'one', '--json'))
    assert d['session']['calls'] == 3


# ---- the figures are those of the other reports ----------------------------------------------------------------------

@pytest.mark.parametrize('agent', AGENTS)
def test_the_usage_is_what_sessions_and_the_dashboard_show(home, agent):
    in_one(home, agent, scenario(3))
    listed = home.ask('cli sessions', agent)['sessions']
    page = {s['session']: s for s in home.ask('dashboard sessions', agent)['sessions']}
    assert len(listed) == 3
    for entry in listed:
        d = doc(home, entry['session'])
        assert {k: d[k] for k in entry} == entry
        same = entry.keys() & page[entry['session']].keys()
        assert len(same) > 10 and {k: d[k] for k in same} == {k: page[entry['session']][k] for k in same}


@pytest.mark.parametrize('agent', AGENTS)
def test_the_largest_step_names_the_tool_result_that_entered_before_it(home, agent):
    calls = chat('s', steps=((1_000, 0, 9_000), (1_000, 10_000, 1_000), (1_000, 12_000, 24_000), (1_000, 37_000, 500)))
    calls[1] = replace(calls[1], tool=('search', None, 80_000))
    d = doc(in_one(home, agent, calls), 's')
    top = d['growth']['jumps'][0]
    assert (top['after_call'], top['call'], top['from_tokens'], top['to_tokens'], top['growth_tokens']) == (2, 3, 12_000, 37_000, 25_000)
    assert [(p['kind'], p['est_tokens'], p['items']) for p in top['entered']] == [('tool result', 20_000, 1)]
    assert 'docs' in top['entered'][0]['name'] and top['not_named_tokens'] == 5_000
    assert [j['growth_tokens'] for j in d['growth']['jumps']] == [25_000, 2_000, 1_500] and d['growth']['growing'] == d['growth']['steps'] == 3
    assert (d['growth']['state'], d['tool_output']['status']) == ('available', 'checked')
    assert len(doc(home, 's', '--top', '1')['growth']['jumps']) == 1 and '+25,000 at call 3 (12,000 to 37,000)' in ask(home, 's')


def test_a_call_of_unknown_prompt_makes_its_steps_unknown_not_flat(home):
    calls = chat('s')
    home.add('hermes', calls)
    with closing(sqlite3.connect(home.ledger())) as db:
        db.execute('UPDATE requests SET input_tokens = NULL WHERE started_at = ?', (calls[1].at,))
        db.commit()
    d = doc(home, 's')
    g = d['growth']
    assert (g['state'], g['steps'], g['steps_unknown'], g['jumps'], g['growing']) == ('unavailable', 2, 2, None, None)
    assert '2 of 2 steps are unknown' in g['reason'] and d['counters']['input_tokens'] == dict(tokens=24_000, unknown_calls=1)
    text = ask(home, 's')
    assert 'input at least 24,000' in text and 'no call had a larger prompt' not in text


def test_a_changed_model_is_said_beside_the_step(home):
    calls = chat('s')
    home.add('hermes', [*calls[:2], replace(calls[2], model='model-b')])
    assert {j['call']: j['model_changed'] for j in doc(home, 's')['growth']['jumps']} == {2: False, 3: True}
    assert 'the model changed' in ask(home, 's')


# ---- rebuilds --------------------------------------------------------------------------------------------------------

def test_a_rebuild_has_the_gap_before_it_and_the_first_call_has_none(home):
    calls = chat('s', steps=((1_000, 0, 40_000), (1_000, 41_000, 1_000), (1_000, 0, 50_000)))
    calls[2] = replace(calls[2], at=calls[1].at + 3 * 3600)
    d = doc(home.add('hermes', calls), 's')
    assert (d['rebuilds']['count'], d['cache_rebuilds']) == (2, 2)
    late, first = d['rebuilds']['largest']
    assert (late['call'], late['after_call'], late['gap_s'], late['start_gap_s']) == (3, 2, 3 * 3600 - LENGTH, 3 * 3600)
    assert (first['call'], first['first_of_context'], first['after_call'], first['gap_s'], first['start_gap_s']) == (1, True, None, None, None)
    text = ask(home, 's')
    assert 'call 3: 50,000 written, 2h 59m after call 2 ended' in text and 'call 1: 40,000 written, the first recorded call' in text


def test_a_gap_after_a_call_without_an_end_is_the_most_it_can_be(home):
    home.add('hermes', chat('s', steps=((1_000, 0, 1_000), (1_000, 0, 50_000))))
    with closing(sqlite3.connect(home.ledger())) as db:
        db.execute('UPDATE requests SET ended_at = NULL')
        db.commit()
    (r,) = doc(home, 's')['rebuilds']['largest']
    assert (r['gap_s'], r['start_gap_s']) == (None, 60) and 'at most 1m 0s after call 1, whose end is not recorded' in ask(home, 's')


def test_rebuilds_are_unknown_where_the_provider_never_reports_a_cache_write(home):
    d = doc(in_one(home, 'codex', chat('s', steps=((1_000, 0, 0), (1_000, 9_000, 0), (1_000, 11_000, 0)))), 's')
    assert (d['rebuilds']['count'], d['rebuilds']['unknown_calls'], d['rebuilds']['largest']) == (None, 3, None)
    assert d['counters']['cache_write_tokens'] == dict(tokens=None, unknown_calls=3)
    text = ask(home, 's')
    assert 'CACHE REBUILDS: unknown' in text and 'written to cache unknown' in text


# ---- read again ------------------------------------------------------------------------------------------------------

def reading(sid='s', n=0):
    calls = chat(sid, n, steps=((1_000, 0, 9_000), (1_000, 10_000, 1_000), (1_000, 12_000, 1_000), (1_000, 14_000, 1_000)))
    return [replace(c, tool=('read', 'src/main.py', 4_000)) if i < 3 else c for i, c in enumerate(calls)]


@pytest.mark.parametrize('agent', ['hermes', 'claude-code', 'opencode'])
def test_files_read_again_are_named_without_their_folder(home, agent):
    d = doc(in_one(home, agent, reading()), 's')
    assert d['read_again']['files'] == [dict(file='main.py', reads=3, est_repeat_tokens=2_000, image_results=0)]
    assert (d['read_again']['count'], d['read_again']['est_repeat_tokens']) == (1, 2_000)
    (found,) = [f for f in d['findings'] if f['kind'] == 'repeated_file_reads']
    assert found['tokens'] == 2_000 and 'repeated file reads' in d['first_look']
    assert 'READ AGAIN (estimated): 1 file, ~2,000 tokens' in ask(home, 's')


def test_codex_has_no_read_tool_so_nothing_is_said_about_files(home):
    d = doc(in_one(home, 'codex', reading()), 's')
    assert d['read_again']['state'] == 'unavailable' and d['read_again']['count'] is None and d['read_again']['files'] is None
    assert 'READ AGAIN: not checked. Codex has no whole-file read tool' in ask(home, 's')


@pytest.mark.parametrize('agent', ['claude-code', 'codex', 'opencode'])
def test_without_the_agents_own_files_nothing_is_called_none(home, agent):
    in_one(home, agent, reading())
    for p in home.dirs[agent].rglob('*'):
        if p.is_file():
            p.unlink()
    d = doc(home, 's', '--no-ingest')
    assert d['calls'] == 4 and d['tool_output']['status'] == 'not_checked' and d['read_again']['state'] == 'unavailable'
    assert d['growth']['jumps'] and all(j['entered'] is j['est_entered_tokens'] is j['not_named_tokens'] is None for j in d['growth']['jumps'])
    assert d['children']['state'] == 'unavailable' and d['children']['count'] is None
    text = ask(home, 's', '--no-ingest')
    assert 'CHILDREN: unknown.' in text and 'READ AGAIN: not checked.' in text and 'none recorded' not in text


def test_an_sdk_agent_has_its_counters_and_says_what_is_missing(home):
    sdk.record_many([dict(agent='my-agent', event_id=f'e{i}', session_id='s', provider='p', model='m', started_at=START + i, outcome='success',
                          input_tokens=1_000 * (i + 1), output_tokens=5) for i in range(3)], home.home)
    d = doc(home, 's')
    assert (d['source'], d['calls'], d['peak_prompt_tokens'], d['counters']['input_tokens']['tokens']) == ('sdk', 3, 3_000, 6_000)
    assert d['weighted'] is None and d['weighted_unknown_rows'] == 3  # the cache counters were not reported
    assert d['growth']['state'] == 'partial' and 'which context' in d['growth']['reason'] and d['growth']['jumps'][0]['entered'] is None
    assert {d[k]['state'] for k in ('read_again', 'children')} == {'unavailable'} and d['rebuilds']['count'] is None


# ---- children --------------------------------------------------------------------------------------------------------

def mark(home, *subagents):
    with closing(sqlite3.connect(home.home / 'state.db')) as db:
        db.execute('ALTER TABLE sessions ADD COLUMN source TEXT')
        db.executemany("UPDATE sessions SET source = 'subagent' WHERE id = ?", [(s,) for s in subagents])
        db.commit()


def test_hermes_children_and_theirs_are_apart_from_the_total(home):
    home.add('hermes', chat('top') + chat('child', 10, START + 70, parent='top') + chat('grand', 20, START + 80, parent='child')
             + chat('next', 30, START + 7_200, parent='top') + chat('other', 40))
    mark(home, 'child', 'grand')
    d = doc(home, 'top')
    c = d['children']
    assert d['calls'] == 3 and (c['state'], c['count'], c['calls'], c['without_calls']) == ('available', 3, 9, 0)
    assert {(k['session'], k['level'], k['marked_subagent']) for k in c['largest']} == {
        (short('child'), 1, True), (short('grand'), 2, True), (short('next'), 1, None)}
    assert c['weighted'] == sum(doc(home, s)['weighted'] for s in ('child', 'grand', 'next')) and 'not in the total' in c['counted']
    assert doc(home, 'child')['started_by'] == short('top') and d['started_by'] is None
    assert ask(home, 'top').count('not marked as a subagent') == 1
    assert f'its parent is session {short("top")}' in ask(home, 'child')


def test_a_child_in_another_profile_is_found_unless_that_profile_has_a_parent_of_that_name(home):
    home.add('hermes', chat('top')).add('hermes', chat('child', 10, START + 70, parent='top'), profile='coder')
    assert doc(home, 'top', '--profile', 'default')['children']['count'] == 0  # `Home` gave coder a session `top` too: that is the parent
    with closing(sqlite3.connect(home.folder('coder') / 'state.db')) as db:
        db.execute("DELETE FROM sessions WHERE id = 'top'")
        db.commit()
    (k,) = doc(home, 'top', '--profile', 'default')['children']['largest']
    assert (k['session'], k['profile'], k['calls']) == (short('child'), 'coder', 3)


def test_a_child_without_a_recorded_call_is_counted(home):
    home.add('hermes', chat('top') + chat('child', 10, parent='top'))
    with closing(sqlite3.connect(home.ledger())) as db:
        db.execute("DELETE FROM requests WHERE session_id = 'child'")
        db.commit()
    c = doc(home, 'top')['children']
    assert (c['count'], c['without_calls']) == (0, 1) and 'have no recorded call' in ask(home, 'top')


def codex_child(home, child, parent):
    path = next(home.dirs['codex'].rglob(f'rollout-{child}.jsonl'))
    kept, lines = path.stat(), path.read_text(encoding='utf-8').splitlines()
    head = json.loads(lines[0])
    head['payload']['source'] = dict(subagent=dict(thread_spawn=dict(parent_thread_id=parent)))
    path.write_text('\n'.join([json.dumps(head), *lines[1:]]) + '\n', encoding='utf-8')
    os.utime(path, (kept.st_atime, kept.st_mtime))


def opencode_child(home, child, parent):
    with closing(sqlite3.connect(home.dirs['opencode'] / 'opencode.db')) as db:
        db.execute('UPDATE session_v2 SET parent_id = ? WHERE id = ?', (parent, child))
        db.commit()


@pytest.mark.parametrize(('agent', 'tie'), [('codex', codex_child), ('opencode', opencode_child)])
def test_children_of_codex_and_opencode_are_found_from_their_own_records(home, agent, tie):
    home.add(agent, chat('top') + chat('child', 10, START + 70) + chat('grand', 20, START + 80) + chat('other', 30, START + 75))
    tie(home, 'child', 'top')
    tie(home, 'grand', 'child')
    home.ingest(agent)
    d = doc(home, 'top')
    assert {(k['session'], k['level']) for k in d['children']['largest']} == {(short('child'), 1), (short('grand'), 2)}
    assert d['calls'] == 3 and d['children']['calls'] == 6 and doc(home, 'child')['started_by'] == short('top')
    none = doc(home, 'other')['children']
    assert (none['state'], none['count'], none['weighted']) == ('available', 0, 0) and 'CHILDREN: none recorded' in ask(home, 'other')


def by_hand(claude, *args):
    """The command on hand-written transcripts, which are not on the clock of `Home`."""
    return main(['session', *args, '--home', str(claude.home), '--claude-dir', str(claude.dir), '--no-ingest'])


def test_claude_code_subagents_are_inside_the_session(tmp_path, capsys):
    claude = Claude(tmp_path)
    claude.file([call(0, 1, 0, 50_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 4_000), call(10, 2, 50_000, 3_000)])
    claude.file([call(5, 11, 0, 5_000), call(15, 12, 5_000, 1_000)], sub='agent-x').report()
    capsys.readouterr()
    assert by_hand(claude, 'main', '--json') == 0
    printed = capsys.readouterr().out
    out = json.loads(printed)
    assert check(SCHEMAS / 'session.json', out) == [] and SECRET not in printed
    d = out['session']
    assert d['calls'] == 4 and d['children']['count'] == 1 and 'part of this session' in d['children']['counted']
    (k,) = d['children']['largest']
    assert (k['session'], k['from_call'], k['calls'], k['peak_prompt_tokens'], k['marked_subagent']) == (None, 2, 2, 6_000, True)
    # call 2, the subagent's 5,000 after 50,000, is another context: no fall, and call 3 is no jump back
    assert [(j['after_call'], j['call'], j['growth_tokens'], j['subagent']) for j in d['growth']['jumps']] == [(1, 3, 3_000, False), (2, 4, 1_000, True)]
    assert [p['est_tokens'] for p in d['growth']['jumps'][0]['entered']] == [1_000]


def test_calls_of_a_lost_subagent_file_are_not_called_no_children(tmp_path, capsys):
    claude = Claude(tmp_path)
    claude.file([call(0, 1, 0, 50_000), call(10, 2, 50_000, 3_000)]).file([call(5, 11, 0, 5_000)], sub='agent-x').report()
    next(claude.dir.rglob('agent-x.jsonl')).unlink()
    capsys.readouterr()
    assert by_hand(claude, 'main') == 0
    text = capsys.readouterr().out
    assert 'CHILDREN: none found' in text and '1 of 3 calls could not be matched' in text


# ---- two sessions ----------------------------------------------------------------------------------------------------

def test_two_sessions_side_by_side_without_a_verdict(home):
    home.add('hermes', chat('one') + chat('two', 10, START + 7_200, cwd='/else/app', steps=((1_000, 0, 40_000), (1_000, 41_000, 1_000))))
    out = json.loads(ask(home, 'one', '--compare', 'two', '--json'))
    assert check(SCHEMAS / 'session.json', out) == []
    for part, name in (('session', 'one'), ('compared_with', 'two')):
        assert out[part] == dict(doc(home, name), project=out[part]['project'])
    assert out['session']['project'] != out['compared_with']['project']  # two folders called app
    text = ask(home, 'one', '--compare', 'two')
    rows = {x[:22].strip(): x[22:].split() for x in text.splitlines()}
    assert rows['Calls'] == ['3', '2'] and rows['Largest prompt'] == ['14,000', '43,000'] and rows['Cache rebuilds'] == ['0', '1']
    said = text.lower()
    assert 'not a verdict' in said and not any(w in said for w in ('better', 'worse', 'cheaper', 'improved', 'saved'))


def test_a_comparison_says_unknown_where_one_side_cannot_tell(home):
    in_one(home, 'codex', reading('coded'))
    home.add('hermes', reading('chatted', 10))
    text = ask(home, 'chatted', '--compare', 'coded')
    row = next(x for x in text.splitlines() if x.startswith('Files read again '))
    assert row.split()[-2:] == ['1', 'unknown'] and f'Files read again, {short("coded")}: Codex has no' in text


def test_a_session_is_not_compared_with_itself(home):
    home.add('hermes', chat('one'))
    assert 'needs another session' in refused(home, 'one', '--compare', short('one'))
    assert 'no session' in refused(home, 'one', '--compare', 'zzz')


# ---- privacy, isolation ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('agent', AGENTS)
def test_no_full_id_path_or_text_leaves_and_other_sessions_are_not_loaded(home, agent, monkeypatch):
    private = 'private-session-id'
    in_one(home, agent, [replace(c, cwd='/work/hidden/app') for c in reading(private)] + chat('another-id', 10, START + 7_200))
    for args in ((private,), (private, '--compare', 'another-id'), ('zzz',)):
        for flags in ((), ('--json',)):
            out = ask(home, *args, *flags, ok=(0, 3)) + home.stderr
            assert not any(x in out for x in (private, 'another-id', 'hidden', '/work', 'unmentioned', 'on it', str(home.root)))
    asked, real = [], sources.load_session_attempts
    monkeypatch.setattr(session.sources, 'load_session_attempts', lambda h, keys: asked.append(set(keys)) or real(h, keys))
    doc(home, private)
    assert asked == [{(ledger_of(agent), private)}] * 2


@pytest.mark.parametrize('agent', INGESTED)
def test_it_reads_new_calls_first_and_not_with_no_ingest(tmp_path, monkeypatch, capsys, agent):
    monkeypatch.delenv(refresh.SWITCH)  # on, as for a user; the ingest is a process of its own, so this runs on the real clock
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    monkeypatch.setattr(refresh, 'PAUSE', 0)
    now = time.time()
    root, home = files(agent, tmp_path / agent, {'first': [now - 7_200, now - 7_100]}), tmp_path / 'home'
    monkeypatch.setenv(VARIABLE[agent], str(root))
    MODULE[agent].ingest(MODULE[agent].default_dir(), home)
    files(agent, tmp_path / agent, {'first': [now - 7_200, now - 7_100], 'second': [now - 3_600]})
    capsys.readouterr()
    calls = {}
    for flags in (['--no-ingest'], []):
        assert main(['session', 'latest', '--json', '--home', str(home), *flags]) == 0
        calls[bool(flags)] = json.loads(capsys.readouterr().out)['session']['calls']
    assert calls == {True: 2, False: 1}
