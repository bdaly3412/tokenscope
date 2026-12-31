"""`tokenscope composition` (#140): measured and estimated figures stay apart, unknown is not zero, and a subagent, a fork, a
compaction, a rewind or a call without usage never shows up as growth or as a broken cache."""
import json
import os
import sqlite3
import time
from contextlib import closing

import pytest
from test_cachebust import TOOLS, post, pre
from test_cachebust import run as record_hermes
from test_json_schemas import SCHEMAS, check

from tokenscope import cachebust, claudecode, composition, core, sdk
from tokenscope.cli import main

SECRET = 'SECRETMARKER-4711'
T0 = time.time() - 7200
MODEL = 'claude-sonnet-4-6'


@pytest.fixture(autouse=True)
def every_report_matches_the_schema(monkeypatch):
    build = composition.build

    def checked(*args, **kw):
        doc = build(*args, **kw)
        assert check(SCHEMAS / 'composition.json', json.loads(json.dumps(dict(doc, unreadable_ledgers=[])))) == []
        return doc
    monkeypatch.setattr(composition, 'build', checked)


# ---- a Claude Code transcript, line by line --------------------------------------------------------------------

def iso(offset):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(T0 + offset))


def call(at, n, read, write, content=(), sid='main', model=MODEL, new=0, **extra):
    """One response. `n` makes its ids; prompt = new + read + write."""
    usage = {'input_tokens': new, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': write, 'output_tokens': 5}
    return {'type': 'assistant', 'sessionId': sid, 'timestamp': iso(at), 'requestId': f'req-{n}',
            'message': {'id': f'msg-{n}', 'model': model, 'usage': {k: v for k, v in usage.items() if v is not None},
                        'content': list(content)}, **extra}


def use(uid, name, **args):
    return {'type': 'tool_use', 'id': uid, 'name': name, 'input': args}


def result(at, uid, text, sid='main', **extra):
    return {'type': 'user', 'sessionId': sid, 'timestamp': iso(at),
            'message': {'content': [{'type': 'tool_result', 'tool_use_id': uid, 'content': text}]}, **extra}


def attach(at, sid='main', **attachment):
    return {'type': 'attachment', 'sessionId': sid, 'timestamp': iso(at), 'attachment': attachment}


def compaction(at, sid='main'):
    return {'type': 'system', 'subtype': 'compact_boundary', 'sessionId': sid, 'timestamp': iso(at)}


class Claude:
    def __init__(self, tmp_path):
        self.home, self.dir = tmp_path / 'home', tmp_path / 'claude' / 'projects'

    def file(self, lines, name='main', sub=None):
        path = self.dir / f'-home-{SECRET}' / (f'{name}/subagents/{sub}.jsonl' if sub else f'{name}.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(x if isinstance(x, str) else json.dumps(x) for x in lines) + '\n', encoding='utf-8')
        os.utime(path, (T0, T0))  # old enough that nothing counts as still streaming
        return self

    def report(self, **kw):
        claudecode.ingest(self.dir, self.home)
        doc = composition.build(*composition.load(self.home, claude_dir=self.dir, **kw))
        return next(s for s in doc['sources'] if s['source'] == 'claude-code')


@pytest.fixture
def claude(tmp_path):
    return Claude(tmp_path)


def said(d, item):
    return d['support'][item]['state'], d['support'][item]['reason']


def parts(section):
    return {p['component']: p for p in section['parts']}


# ---- measured, estimated, unexplained --------------------------------------------------------------------------

def test_measured_and_estimated_stay_apart_and_the_rest_is_unexplained(claude):
    d = claude.file([call(0, 1, 0, 20_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 8_000),
                     call(2, 2, 20_000, 3_000), call(3, 3, 23_000, 1_000)]).report()
    assert d['measured'] == dict(basis='measured', requests=3, input_tokens=67_000, input_unknown=0, cache_read_tokens=43_000,
                                 cache_read_of_input_tokens=67_000, cache_read_unknown=0, cache_write_tokens=24_000, cache_write_unknown=0)
    assert d['components']['basis'] == 'estimated'
    assert parts(d['components']) == {'Bash': dict(component='Bash', items=1, est_tokens=2_000, est_resent_tokens=2_000, requests=2, image_results=0)}
    # 67,000 measured minus 2,000 estimated in two requests: what is left is named, not spread over the known parts
    assert (d['unexplained']['tokens'], d['unexplained']['of_measured_input_tokens']) == (63_000, 67_000)
    assert d['unexplained']['basis'] == 'measured minus estimated'
    big = d['largest_request']
    assert (big['request'], big['measured_prompt_tokens'], big['est_known_tokens'], big['unexplained_tokens']) == (3, 24_000, 2_000, 22_000)


def test_an_estimate_above_the_prompt_gives_no_remainder(claude):
    d = claude.file([call(0, 1, 0, 1_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 40_000), call(2, 2, 1_000, 500)]).report()
    assert d['largest_request']['unexplained_tokens'] is None
    assert (d['unexplained']['requests'], d['unexplained']['requests_estimate_too_large']) == (1, 1)
    assert d['unexplained']['tokens'] == 1_000  # the first request only: the second is not counted as fully explained
    assert d['growth']['top'][0]['unexplained_tokens'] is None and d['growth']['unexplained']['tokens'] is None
    assert 'the estimate is larger than the prompt' in composition.render(dict(window_days=7, session=None, sources=[d]))


def test_text_labels_every_section(claude):
    d = claude.file([call(0, 1, 0, 20_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 8_000), call(2, 2, 20_000, 3_000)]).report()
    text = composition.render(dict(window_days=7, session=None, sources=[d]))
    for line in ('MEASURED  input 43,000', '~2,000 estimated', '~21,000 measured minus estimated', '1 REPEATED ACROSS REQUESTS (estimated)',
                 '2 CACHED PREFIX INVALIDATED (measured)', '5 LARGE, NOT REFERENCED LATER (estimated)'):
        assert line in text, line


# ---- what must not look like growth or a broken cache ----------------------------------------------------------

def test_a_subagent_is_its_own_context(claude):
    """Its calls carry the parent's session id in the ledger: read as one sequence, they are growth and breaks."""
    main_calls = [call(0, 1, 50_000, 1_000), call(10, 2, 51_000, 1_000), call(20, 3, 52_000, 1_000)]
    sub_calls = [call(5, 11, 2_000, 3_000), call(15, 12, 5_000, 1_000), call(25, 13, 6_000, 1_000)]
    d = claude.file(main_calls).file(sub_calls, sub='agent-x').report()
    assert (d['sessions'], d['contexts'], d['measured']['requests']) == (1, 2, 6)
    assert d['cache_breaks']['breaks'] == 0 and d['cache_breaks']['prompt_got_shorter'] == 0
    assert d['growth']['growth_tokens'] == 2_000 + 2_000
    assert sorted(r['subagent'] for r in d['growth']['top']) == [False, True]


def test_calls_of_a_lost_subagent_file_are_left_out_of_sequences(claude):
    claude.file([call(0, 1, 50_000, 1_000), call(10, 2, 51_000, 1_000)]).file([call(5, 11, 2_000, 3_000)], sub='agent-x').report()
    next(claude.dir.rglob('agent-x.jsonl')).unlink()
    d = claude.report()
    assert d['requests_without_context'] == 1 and d['measured']['requests'] == 3
    assert d['cache_breaks']['breaks'] == 0 and d['growth']['growth_tokens'] == 1_000
    assert said(d, 'growth') == ('partial', '1 of 3 requests could not be placed in one context')


def test_subagent_lines_inside_the_main_file_are_not_one_context(claude):
    d = claude.file([call(0, 1, 50_000, 1_000), call(5, 2, 2_000, 3_000, isSidechain=True), call(10, 3, 51_000, 1_000)]).report()
    assert d['growth'] is None and d['cache_breaks'] is None
    assert d['support']['growth']['state'] == 'unavailable' and '3 of 3 requests' in d['support']['growth']['reason']


def test_a_compaction_ends_growth_and_what_the_context_carried(claude):
    d = claude.file([call(0, 1, 60_000, 10_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 8_000),
                     call(2, 2, 70_000, 5_000), compaction(3), call(4, 3, 10_000, 45_000), call(5, 4, 55_000, 2_000)]).report()
    assert parts(d['components'])['Bash']['requests'] == 1  # not in the two requests after the boundary
    assert [(r['first_request'], r['last_request'], r['growth_tokens']) for r in d['growth']['top']] == [(1, 2, 5_000), (3, 4, 2_000)]
    causes = {c: v['breaks'] for c, v in d['cache_breaks']['by_cause'].items() if v['breaks']}
    assert causes == {'compaction': 1}
    # the new prompt is 55,000: only that much could have been read again, not the 75,000 cached before
    assert d['cache_breaks']['top'][0]['lost_tokens'] == 45_000


def test_a_large_unrecorded_drop_ends_growth_too(claude):
    d = claude.file([call(0, 1, 50_000, 50_000), call(1, 2, 20_000, 1_000), call(2, 3, 21_000, 9_000)]).report()
    assert [(r['first_request'], r['last_request']) for r in d['growth']['top']] == [(2, 3)]


def test_a_listing_is_carried_until_a_compaction_or_a_large_drop(claude):
    listing = attach(0, type='skill_listing', content='- pdf: ' + 'x' * 3_993)
    kept = claude.file([listing, call(1, 1, 0, 50_000), compaction(2), call(3, 2, 5_000, 35_000), call(4, 3, 40_000, 500)]).report()
    assert parts(kept['components'])['skill listing']['requests'] == 1  # the prompt barely shrank: only the record says it
    kept = claude.file([listing, call(1, 11, 0, 50_000), call(3, 12, 5_000, 5_000), call(4, 13, 10_000, 500)]).report()
    assert parts(kept['components'])['skill listing']['requests'] == 1  # nothing recorded, but most of the prompt is gone


def test_a_rewind_is_not_a_broken_cache(claude):
    """The conversation went back a few turns: the prefix that is left was read, the rest is gone, not invalidated."""
    d = claude.file([call(0, 1, 90_000, 10_000), call(1, 2, 80_000, 6_000)]).report()
    b = d['cache_breaks']
    assert (b['breaks'], b['prompt_got_shorter']) == (0, 1)


def test_a_fork_starts_where_its_parent_was_without_growth_or_a_break(claude):
    first = [call(0, 1, 0, 40_000, [use('a', 'Bash', command='ls')]), result(1, 'a', 'x' * 8_000), call(2, 2, 40_000, 5_000)]
    copied = [dict(line, sessionId='fork', forkedFrom={'sessionId': 'main', 'messageUuid': 'u'}) for line in first]
    d = claude.file(first).file([*copied, call(10, 21, 45_000, 1_000, sid='fork'), call(11, 22, 46_000, 1_000, sid='fork')], name='fork').report()
    assert (d['sessions'], d['measured']['requests'], d['cache_breaks']['breaks']) == (2, 4, 0)
    grown = {(r['first_prompt_tokens'], r['last_prompt_tokens']) for r in d['growth']['top']}
    assert grown == {(40_000, 45_000), (46_000, 47_000)}  # not 40,000 to 47,000
    assert parts(d['components'])['Bash']['requests'] == 1 + 2  # the copy is in the fork's own two requests, not in four


def test_a_call_without_usage_is_unknown_and_splits_the_sequence(claude):
    d = claude.file([call(0, 1, 50_000, 1_000), call(1, 2, None, 1_000), call(2, 3, 10_000, 90_000), call(3, 4, 100_000, 1_000)]).report()
    assert (d['measured']['input_tokens'], d['measured']['input_unknown']) == (51_000 + 100_000 + 101_000, 1)
    b = d['cache_breaks']
    assert (b['breaks'], b['pairs'], b['pairs_unknown']) == (0, 3, 2)  # call 3 against call 1 would look like a break
    assert [(r['first_request'], r['last_request'], r['growth_tokens']) for r in d['growth']['top']] == [(3, 4, 1_000)]


def test_no_reported_usage_is_unknown_not_zero(claude):
    d = claude.file([call(i, i, None, None) for i in range(3)]).report()
    m = d['measured']
    assert (m['input_tokens'], m['cache_read_tokens'], m['cache_write_tokens'], m['input_unknown']) == (None, None, None, 3)
    assert d['unexplained']['tokens'] is None and d['largest_request'] is None
    assert d['growth'] is None and d['cache_breaks'] is None
    assert 'cache reads and cache writes' in d['support']['cache_breaks']['reason']
    assert 'input unknown' in composition.render(dict(window_days=7, session=None, sources=[d]))


def test_a_model_change_is_named_and_not_growth(claude):
    d = claude.file([call(0, 1, 50_000, 5_000), call(1, 2, 0, 80_000, model='claude-opus-5-6')]).report()
    assert d['cache_breaks']['by_cause']['model_change']['breaks'] == 1 and d['growth'] is None


def test_an_unnamed_break_stays_unknown(claude):
    d = claude.file([call(0, 1, 50_000, 5_000), call(1, 2, 10_000, 50_000)]).report()
    assert d['cache_breaks']['by_cause']['unknown'] == dict(breaks=1, lost_tokens=45_000, evidence='nothing recorded names the cause')
    assert 'no end times' in d['support']['cache_breaks']['reason']


def test_a_session_is_read_from_its_start_not_from_the_window(claude):
    claude.file([call(-3 * 86400, 1, 0, 30_000, [use('a', 'Bash', command='ls')]), result(-3 * 86400 + 1, 'a', 'x' * 8_000),
                 call(0, 2, 30_000, 3_000)])
    d = claude.report(days=1)
    assert d['measured']['requests'] == 2 and parts(d['components'])['Bash']['est_tokens'] == 2_000


# ---- loaded, no recorded use -----------------------------------------------------------------------------------

LISTINGS = [attach(0, type='deferred_tools_delta', addedNames=['mcp__docs__search', 'mcp__docs__get', 'CronList'],
                   addedLines=['mcp__docs__search', 'mcp__docs__get', 'CronList']),
            attach(0, type='skill_listing', content=f'- plug:charts: draw {SECRET}\n  more\n- review: check code\n- pdf: read files'),
            attach(0, type='mcp_instructions_delta', addedNames=['docs', 'plugin:mail:imap'], addedBlocks=[f'## docs {SECRET}', '## imap']),
            attach(0, type='agent_listing_delta', addedTypes=['Explore', 'general-purpose'], addedLines=['- Explore: x', '- general-purpose: y']),
            attach(0, type='nested_memory', path=f'/{SECRET}/CLAUDE.md', content={'path': 'x', 'content': SECRET * 10})]


def by_kind(d):
    return {k['kind']: k for k in d['never_used']['named']}


def test_loaded_without_a_recorded_use_is_said_over_the_sessions_read(claude):
    d = claude.file([*LISTINGS, call(1, 1, 0, 30_000, [use('a', 'mcp__docs__search', q=1), use('b', 'Agent', prompt='p')]),
                     {'type': 'user', 'sessionId': 'main', 'timestamp': iso(2),
                      'message': {'content': '<command-message>review</command-message>\n<command-name>/review</command-name>'}},
                     call(3, 2, 30_000, 1_000, [use('c', 'Skill', skill='charts')])]).report()
    v, kinds = d['never_used'], by_kind(d)
    assert v['sessions_read'] == 1 and 'cannot be ruled out' in v['meaning']
    assert [n['name'] for n in kinds['tools']['names']] == ['mcp__docs__get', 'CronList'] and kinds['tools']['used'] == 1
    # typed as a command, or called without the plugin prefix: both are uses
    assert [n['name'] for n in kinds['skills']['names']] == ['pdf']
    assert [n['name'] for n in kinds['mcp_servers']['names']] == ['plugin:mail:imap']
    assert [n['name'] for n in kinds['agents']['names']] == ['Explore']  # no type given means general-purpose
    memory = kinds['memory_files']  # nothing records whether it was used: unknown, not unused
    assert (memory['use_recorded'], memory['loaded'], memory['used'], memory['without_recorded_use']) == (False, 1, None, None)
    assert d['support']['never_used']['state'] == 'partial'
    assert {'skill listing', 'MCP server instructions', 'memory files'} <= set(parts(d['components']))


def test_the_instructions_a_session_starts_with_are_memory_files(claude):
    files = [{'path': f'/{SECRET}/CLAUDE.md', 'type': 'User', 'content': 'x' * 400}, {'path': 'b', 'type': 'Project', 'content': 'y' * 40}, 7, {}]
    d = claude.file([attach(0, type='instructions', files=files), call(1, 1, 0, 9_000), call(2, 2, 9_000, 10)]).report()
    assert parts(d['components'])['memory files']['est_tokens'] == 110
    assert SECRET not in json.dumps(d)


def test_a_use_in_one_session_covers_the_name_everywhere(claude):
    listing = {'type': 'deferred_tools_delta', 'addedNames': ['CronList', 'CronCreate'], 'addedLines': ['CronList', 'CronCreate']}
    d = claude.file([attach(0, **listing), call(1, 1, 0, 9_000)]).file(
        [attach(0, sid='two', **listing), call(1, 2, 0, 9_000, [use('a', 'CronList')], sid='two')], name='two').report()
    assert by_kind(d)['tools']['names'] == [dict(name='CronCreate', sessions=2, est_tokens=2)]


def test_an_unreadable_line_withholds_the_statement(claude):
    d = claude.file([*LISTINGS, call(1, 1, 0, 30_000), '{"type": "assistant", broken']).report()
    tools = by_kind(d)['tools']
    assert (tools['without_recorded_use'], tools['not_judged'], tools['names'], tools['sessions_incomplete']) == (0, 3, [], 1)


def test_malformed_attachments_are_left_out(claude):
    bad = [attach(0, type='deferred_tools_delta', addedNames='CronList'), attach(0, type='skill_listing', content=7),
           attach(0, type=['x']), attach(0, type='nested_memory', content=[1]), attach(0, type='agent_listing_delta', addedTypes=[None, 3]),
           attach(0, type='instructions', files='x'), attach(0, type='instructions', files=[None]),
           dict(attach(0), attachment='text')]
    d = claude.file([*bad, call(1, 1, 0, 9_000), call(2, 2, 9_000, 10)]).report()
    assert not [p for p in d['components']['parts'] if p['est_tokens']]


# ---- large, not referenced later -------------------------------------------------------------------------------

def test_large_unreferenced_follows_its_stated_definition(claude):
    named = 'alpha_module.py beta_module.py gamma_module.py ' * 500       # 5,875 estimated tokens, with names to look for
    d = claude.file([call(0, 1, 0, 20_000, [use(u, t) for u, t in zip('abcde', ('Kept', 'Named', 'Plain', 'Small', 'Late'))]),
                     result(1, 'a', named), result(1, 'b', named.replace('alpha', 'omega')), result(1, 'c', 'word ' * 5_000),
                     result(1, 'd', 'delta_module.py one_module.py two_module.py '),
                     call(2, 2, 20_000, 20_000, [{'type': 'text', 'text': 'see omega_module.py'}]), call(3, 3, 40_000, 100),
                     result(4, 'e', named)]).report()
    w = d['large_unreferenced']
    assert w['basis'] == 'estimated' and '5,000' in w['definition'] and 'later' in w['definition']
    # Named was referenced, Plain has no name to look for, Small is small, Late was never sent
    assert (w['large_results'], w['found'], w['not_judged']) == (3, 1, 1)
    assert [(r['component'], r['requests'], r['est_resent_tokens']) for r in w['top']] == [('Kept', 2, len(named) // 4)]


# ---- Hermes ----------------------------------------------------------------------------------------------------

def hermes(tmp_path, steps, messages=()):
    home = tmp_path / 'home'
    record_hermes(home / 'tokenscope' / 'ledger.sqlite3', steps)
    with closing(sqlite3.connect(home / 'state.db')) as db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        db.execute("INSERT INTO sessions VALUES ('s1', 'm', NULL, NULL, NULL, 90)")
        db.execute('CREATE TABLE messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, '
                   'active INTEGER DEFAULT 1, _compressed_summary INTEGER DEFAULT 0, id INTEGER PRIMARY KEY)')
        db.executemany('INSERT INTO messages (session_id, role, content, tool_calls, tool_name, timestamp, active, _compressed_summary) '
                       "VALUES ('s1',?,?,?,?,?,?,?)", messages)
        db.commit()
    return home


def hermes_report(home):
    doc = composition.build(*composition.load(home, days=30, now=1_000))
    return next(s for s in doc['sources'] if s['source'] == 'hermes')


def sent(i, read, write, start):
    """`post` sends 10 new tokens; the observer adds both cache counters to get the whole prompt."""
    return post(i, read, write, start)


MESSAGE = ('assistant', 'hi', None, None, 101, 1, 0)


def test_hermes_digests_name_the_tool_set_as_in_cachebust(tmp_path):
    more = TOOLS + [{'type': 'function', 'function': {'name': 'mcp__docs__search', 'parameters': {}}}]
    home = hermes(tmp_path, [(pre(0), sent(0, 0, 50_000, 100)), (pre(1), sent(1, 50_000, 100, 110)),
                             (pre(2, tools=more), sent(2, 0, 60_000, 120))], [MESSAGE])
    d = hermes_report(home)
    top = d['cache_breaks']['top']
    assert [(b['cause'], b['lost_tokens'], b['tool_diff']) for b in top] == [
        ('tool_set', 50_100, {'added': ['mcp__docs__search'], 'removed': []})]
    known = cachebust.report(home / 'tokenscope' / 'ledger.sqlite3')
    assert (known['busts'], known['top'][0]['cause'], known['top'][0]['lost_read_tokens']) == (1, 'tool_set', 50_100)
    assert said(d, 'cache_breaks') == ('available', None)


def test_hermes_recorded_compaction_is_named_before_the_digests(tmp_path):
    home = hermes(tmp_path, [(pre(0), sent(0, 10, 90_000, 100)), (pre(1, history=['summary']), sent(1, 5_000, 40_000, 120))],
                  [MESSAGE, ('user', 'summary', None, None, 110, 1, 1)])
    (b,) = hermes_report(home)['cache_breaks']['top']
    assert (b['cause'], b['also_changed'], b['lost_tokens']) == ('compaction', [], 40_010)


def test_hermes_counts_definitions_without_a_call_and_a_retired_call_is_a_use(tmp_path):
    calls = json.dumps([{'id': 'c1', 'function': {'name': 'terminal', 'arguments': '{}'}}])
    home = hermes(tmp_path, [(pre(0), sent(0, 0, 9_000, 100)), (pre(1), sent(1, 9_000, 100, 110))],
                  [('assistant', '', calls, None, 101, 0, 0), MESSAGE])  # inactive: a compaction retired the message
    d = hermes_report(home)
    (one,) = d['never_used']['counted']
    assert (one['loaded'], one['called'], one['without_recorded_use_at_least']) == (2, 1, 1)
    assert d['never_used']['named'] is None and 'not their names' in d['support']['never_used']['reason']


def test_hermes_without_its_history_says_unavailable(tmp_path):
    home = hermes(tmp_path, [(pre(0), sent(0, 0, 9_000, 100)), (pre(1), sent(1, 9_000, 100, 110))])
    (home / 'state.db').unlink()
    d = hermes_report(home)
    for item in ('components', 'repeated', 'never_used', 'large_unreferenced'):
        assert d['support'][item]['state'] == 'unavailable' and d['support'][item]['reason'], item
    assert d['components'] is None and d['unexplained'] is None and d['large_unreferenced'] is None and d['never_used'] is None
    assert d['growth']['growth_tokens'] == 100 and d['growth']['components'] is None  # the measured part does not need it


# ---- sources with less -----------------------------------------------------------------------------------------

def events(agent, n=3, **kw):
    return [dict(agent=agent, event_id=f'{agent}-{i}', session_id='s', provider='p', model='m', started_at=T0 + i, outcome='success',
                 input_tokens=10_000 * (i + 1), output_tokens=5, **kw) for i in range(n)]


def test_codex_without_its_files_answers_from_the_counters_alone(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'none'))
    assert sdk.record_many(events('codex', cached_input_tokens=5_000), tmp_path / 'home')[0] == 3
    (d,) = composition.build(*composition.load(tmp_path / 'home'))['sources']
    # no cache write was reported: the reads alone say that nothing cached was lost
    assert (d['cache_breaks']['breaks'], d['cache_breaks']['pairs_from_reads_only'], d['support']['cache_breaks']['state']) == (0, 2, 'partial')
    assert d['measured']['cache_read_tokens'] == 15_000 and d['measured']['cache_write_tokens'] is None
    assert d['growth']['growth_tokens'] == 20_000 and d['support']['never_used']['state'] == 'unavailable'
    assert 'codex session files' in d['support']['components']['reason']


def test_equally_large_contexts_come_in_the_same_order_in_every_run(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'none'))
    sdk.record_many([dict(e, event_id=f'{s}{e["event_id"]}', session_id=s) for s in 'hbfdgace' for e in events('codex', 1)], tmp_path / 'home')
    order = [c['session'] for c in composition.load(tmp_path / 'home')[1]]
    assert order == sorted(order) and len(order) == 8


def test_a_codex_output_logged_before_its_counters_is_not_in_that_call():
    ctx = composition._context('codex', 'agent:codex', 's', covered=True)
    ctx['calls'] = [dict(started_at=t, input_tokens=1_000, model='m') for t in (10, 20, 30)]
    ctx['items'] = [composition._item('shell', 400, 15, later=1)]  # asked for by the call whose counters came at 20
    composition._place(ctx)
    assert ctx['known'] == [0, 0, 100]


def test_an_sdk_session_is_measured_only(tmp_path):
    sdk.record_many(events('my-agent', cached_input_tokens=0, cache_write_tokens=0), tmp_path / 'home')
    (d,) = composition.build(*composition.load(tmp_path / 'home'))['sources']
    assert d['source'] == 'sdk' and d['measured']['input_tokens'] == 60_000
    assert {s['state'] for s in d['support'].values()} == {'unavailable'} and all(s['reason'] for s in d['support'].values())
    assert 'which context' in d['support']['growth']['reason'] and 'token counts' in d['support']['components']['reason']
    text = composition.render(dict(window_days=7, session=None, sources=[d]))
    assert text.count('unavailable. ') == 6


# ---- privacy, isolation, command line --------------------------------------------------------------------------

def snapshot(root):
    return {p: p.read_bytes() for p in root.rglob('*') if p.is_file() and not p.name.endswith(('-shm', '-wal'))}


def test_no_text_or_path_leaves_and_nothing_is_written(claude, capsys):
    claude.file([*LISTINGS, call(1, 1, 0, 30_000, [{'type': 'text', 'text': SECRET}, use('a', 'Read', file_path=f'/{SECRET}/a.py'),
                                                  use('b', 'Bash', command=f'echo {SECRET}'), use('c', f'bad name {SECRET}')], cwd=f'/{SECRET}'),
                 result(2, 'a', f'{SECRET} body one_file.py two_file.py ' * 900), result(2, 'b', SECRET), result(2, 'c', 'x' * 400),
                 call(3, 2, 30_000, 9_000), call(4, 3, 0, 40_000)])
    claudecode.ingest(claude.dir, claude.home)
    before = snapshot(claude.home), snapshot(claude.dir)
    args = ['composition', '--home', str(claude.home), '--claude-dir', str(claude.dir), '--top', '50']
    assert main(args) == 0 and main([*args, '--json']) == 0
    out = capsys.readouterr()
    assert 'unknown' in out.out and SECRET not in out.out + out.err  # the unsafe tool name is shown as unknown
    assert (snapshot(claude.home), snapshot(claude.dir)) == before


def test_transcripts_are_read_only_for_sessions_this_home_recorded(claude, tmp_path, monkeypatch):
    claude.file([call(0, 1, 0, 9_000)])
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(claude.dir.parent))
    monkeypatch.setattr(claudecode, 'transcripts', lambda *a, **k: pytest.fail('read the transcripts of another home'))
    sdk.record_many(events('my-agent'), tmp_path / 'other')
    assert len(composition.build(*composition.load(tmp_path / 'other'))['sources']) == 1


def test_command_line(claude, tmp_path, capsys):
    (tmp_path / 'none').mkdir()
    assert main(['composition', '--home', str(tmp_path / 'none')]) == 3 and 'no ledger' in capsys.readouterr().err
    claude.file([call(0, 1, 0, 9_000)]).file([call(0, 2, 0, 5_000, sid='two')], name='two').report()
    base = ['composition', '--home', str(claude.home), '--claude-dir', str(claude.dir), '--json']
    assert main([*base, '--session', 'two']) == 0
    d = json.loads(capsys.readouterr().out)
    assert d['session'] and d['sources'][0]['measured']['input_tokens'] == 5_000 and d['unreadable_ledgers'] == []
    assert main([*base, '--session', 'missing']) == 2 and 'not found' in capsys.readouterr().err
    db = claude.home / 'tokenscope' / 'ledger.sqlite3'
    core.connect_writer(db).close()
    assert main(['--db', str(db), 'composition', '--json']) == 0 and json.loads(capsys.readouterr().out)['sources'] == []
