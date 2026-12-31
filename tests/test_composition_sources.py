"""`tokenscope composition` (#140) on what each agent itself records of its system prompt, tools and instructions. Every
fixture is written by hand in the shape the agent uses; sizes are chosen so that the expected figures can be read off."""
import json
import sqlite3
import time
from contextlib import closing

import pytest
import test_codex as cx
import test_opencode as oc
from test_cachebust import pre
from test_composition import (
    MESSAGE,
    SECRET,
    Claude,
    attach,
    by_kind,
    call,
    compaction,
    every_report_matches_the_schema,
    hermes,
    hermes_report,
    iso,
    parts,
    result,
    sent,
    use,
)

from tokenscope import codex, composition, opencode

__all__ = ['every_report_matches_the_schema']  # autouse here too

ITEMS = ('prompt_start', 'repeated', 'cache_breaks', 'growth', 'never_used', 'large_unreferenced')


def text_of(d):
    return composition.render(dict(window_days=7, session=None, sources=[d]))


def group(d, *missing):
    return next(g for g in d['prompt_start']['groups'] if g['not_recorded'] == list(missing))


def one(v):
    return dict(median=v, min=v, max=v)


# ---- Claude Code: the recorded request --------------------------------------------------------------------------

def tool(name, size, **kw):
    """A tool definition of exactly `size` characters as it is measured."""
    empty = len(json.dumps(dict(name=name, description='', **kw), separators=(',', ':')))
    return dict(name=name, description='d' * (size - empty), **kw)


def request(at, n, system, tools):
    shape = {'type': 'api-request-shape', 'sessionId': 'main', 'timestamp': iso(at), 'shapeHash': f'h{n}',
             'shape': {'system': [{'type': 'text', 'text': system}], 'tools': tools}}
    return [shape, {'type': 'api-request', 'sessionId': 'main', 'timestamp': iso(at), 'shapeHash': f'h{n}'}]


def typed(at, text):
    return {'type': 'user', 'sessionId': 'main', 'timestamp': iso(at), 'message': {'content': text}}


def test_claude_code_system_prompt_and_tools_are_sized_from_the_recorded_request(tmp_path):
    tools = [tool('Bash', 4_000), tool('Edit', 400), dict(tool('Later', 9_000), defer_loading=True)]
    system = SECRET.ljust(8_000, 's')
    d = Claude(tmp_path).file([
        typed(0, 'x' * 800), *request(0, 1, system, tools), call(1, 1, 0, 4_000, [use('a', 'Bash', command='ls')]),
        result(2, 'a', 'y' * 400), *request(2, 1, system, tools), call(3, 2, 4_000, 100)]).report()
    p = parts(d['components'])
    assert (p['system prompt']['est_tokens'], p['system prompt']['est_resent_tokens'], p['system prompt']['requests']) == (2_000, 2_000, 2)
    assert (p['tool definitions']['items'], p['tool definitions']['est_tokens']) == (2, 1_100)  # the deferred one is not in the prompt
    g = group(d)
    # 13,200 characters recorded = 3,300 estimated of 4,000 measured: the error of characters / 4, not a missing part
    assert (g['contexts'], g['first_prompt_tokens'], g['est_recorded_tokens'], g['est_of_measured']) == (1, one(4_000), one(3_300), one(0.82))
    assert g['est_not_recorded_tokens'] is None and d['support']['prompt_start']['state'] == 'available'
    definitions = by_kind(d)['tool_definitions']
    assert (definitions['loaded'], definitions['used'], definitions['est_tokens_without_recorded_use']) == (2, 1, 100)
    assert [n['name'] for n in definitions['names']] == ['Edit']
    assert SECRET not in json.dumps(d) + text_of(d) and '0.82 times the measured size' in text_of(d)


def test_claude_code_a_recorded_change_names_the_break_and_only_the_new_tool_is_growth(tmp_path):
    first, more = [tool('Bash', 4_000)], [tool('Bash', 4_000), tool(f'bad {SECRET}', 400), tool('Edit', 400)]
    d = Claude(tmp_path).file([
        *request(0, 1, 's' * 400, first), call(1, 1, 0, 50_000), call(2, 2, 50_000, 100),
        *request(3, 2, 's' * 400, more), call(4, 3, 0, 50_300),
        compaction(5), *request(6, 2, 's' * 400, more), call(7, 4, 50_300, 100)]).report()
    (b,) = d['cache_breaks']['top']
    assert (b['cause'], b['tool_diff'], b['lost_tokens']) == ('tool_set', dict(added=['Edit', 'unknown'], removed=[]), 50_100)
    (run,) = d['growth']['top']
    assert run['components'] == [dict(component='tool definitions', est_tokens=200)]
    assert parts(d['components'])['tool definitions']['requests'] == 4  # sent beside the conversation: a compaction keeps it
    assert 'tool set shows as unknown' not in d['support']['cache_breaks']['reason']


def test_claude_code_a_changed_system_prompt_replaces_the_old_one(tmp_path):
    d = Claude(tmp_path).file([*request(0, 1, 's' * 400, []), call(1, 1, 10, 50_000), *request(2, 2, 't' * 800, []),
                               call(3, 2, 0, 50_100)]).report()
    p = parts(d['components'])['system prompt']
    assert (p['items'], p['est_tokens'], p['est_resent_tokens']) == (2, 300, 0)
    assert d['cache_breaks']['by_cause']['system_prompt']['breaks'] == 1
    assert group(d)['contexts'] == 1  # a request without tools is recorded as that, not as missing


def test_claude_code_an_unrecorded_drop_does_not_remove_the_system_prompt(tmp_path):
    d = Claude(tmp_path).file([attach(0, type='skill_listing', content='- pdf: '.ljust(4_000, 'x')), *request(0, 1, 's' * 400, []),
                               call(1, 1, 0, 50_000), call(2, 2, 10_000, 5_000)]).report()
    p = parts(d['components'])
    assert (p['system prompt']['requests'], p['skill listing']['requests']) == (2, 1)


def test_claude_code_without_a_recorded_request_bounds_what_is_missing(tmp_path):
    d = Claude(tmp_path).file([attach(0, type='skill_listing', content='- pdf: '.ljust(4_000, 'x')), typed(0, 'x' * 4_000),
                               call(1, 1, 0, 12_000), call(2, 2, 12_000, 100)]).report()
    g = group(d, 'system prompt', 'tool definitions')
    assert g['est_not_recorded_tokens'] == one(10_000) and g['est_resent_tokens'] == 10_000 and g['est_of_measured'] is None
    assert g['est_not_recorded_range'] == dict(low=12_000 - 8_000 // 2, high=12_000 - 8_000 // 5)
    assert 'system prompt + tool definitions: ~10,000 left' in text_of(d)


def test_a_start_that_cannot_be_sized_is_counted_not_guessed(tmp_path):
    image = {'type': 'user', 'sessionId': 'main', 'timestamp': iso(0), 'message': {'content': [{'type': 'image', 'source': {}}]}}
    c = Claude(tmp_path).file([image, call(1, 1, 0, 12_000)])
    c.file([call(1, 2, None, 5, sid='two')], name='two').file([call(1, 3, 0, 9_000, sid='three')], name='three')
    c.report()
    path = next(c.dir.rglob('three.jsonl'))  # as if the row of its first response had expired from the ledger
    path.write_text(json.dumps(call(-50, 4, 0, 5_000, sid='three')) + '\n' + path.read_text(encoding='utf-8'), encoding='utf-8')
    (d,) = composition.build(*composition.load(c.home, claude_dir=c.dir))['sources']
    state = d['support']['prompt_start']
    assert d['prompt_start'] is None and state['state'] == 'unavailable'
    assert all(x in state['reason'] for x in ('no recorded size (1 ', 'not in the ledger', 'did not report its prompt size (1 '))


# ---- Codex -------------------------------------------------------------------------------------------------------

def message(role, *pieces, kinds=True):
    """A message whose parts are (kind, text)."""
    meta = {'internal_chat_message_metadata_passthrough': {'content_item_kinds': [k for k, _ in pieces]}} if kinds else {}
    return dict(type='message', role=role, content=[{'type': 'input_text', 'text': t} for _, t in pieces], **meta)


def item(at, payload):
    return cx.line('response_item', payload, at)


def fn(name, size):
    return tool(name, size, type='function')


def added(*spaces):
    return {'type': 'additional_tools', 'role': 'developer', 'tools': [
        {'type': 'namespace', 'name': n, 'description': '', 'tools': list(tools)} for n, tools in spaces]}


BASE = SECRET.ljust(8_000, 'b')
DEFERRED = '- mcp__mail: post\n- mcp__calendar: dates'
SKILLS = (f'<skills_instructions>\n- plug:charts: draw {SECRET} (file: r0/charts/SKILL.md)\n- pdf: read (file: r0/pdf-files/SKILL.md)\n'
          '- idle: nothing (file: r0/idle/SKILL.md)')


@pytest.fixture
def codex_report(tmp_path, monkeypatch):
    def report(*files):
        root = tmp_path / 'codex'
        monkeypatch.setenv('CODEX_HOME', str(root))
        for name, lines in files:
            cx.write(root, lines, name=f'rollout-2026-12-17T00-00-00-{name}.jsonl')
        codex.ingest(root, tmp_path / 'home')
        (d,) = composition.build(*composition.load(tmp_path / 'home'))['sources']
        assert SECRET not in json.dumps(d) + text_of(d)
        return d
    return report


def test_codex_sizes_what_its_rollout_records_and_counts_the_base_text_once(codex_report):
    d = codex_report((cx.THREAD, [
        cx.meta(base_instructions={'text': BASE}),
        item(0, added(('functions', [fn('exec', 4_000), fn('wait', 400)]), ('mcp__docs', [fn('search', 800)]))),
        item(0, message('developer', ('model.base_instructions', BASE))),
        item(0, message('developer', ('host_skills.instructions', SKILLS), ('permissions.instructions', 'p' * 400),
                        ('tools.deferred_namespaces', DEFERRED))),
        item(0, message('user', ('agents_md.instructions', SECRET.ljust(2_000, 'm')))), item(0, message('user', ('user.text', 'x' * 80))),
        item(1, {'type': 'custom_tool_call', 'call_id': 'a', 'name': 'exec', 'input': 'cat r0/pdf-files/SKILL.md; tools.mcp__mail__send()'}),
        cx.use(1, 'r1', inp=5_000, cached=0), cx.use(5, 'r2', inp=5_100, cached=4_900)]))
    p = parts(d['components'])
    assert (p['system prompt']['est_tokens'], p['system prompt']['items'], p['system prompt']['requests']) == (2_000, 1, 2)
    assert (p['tool definitions']['est_tokens'], p['tool definitions']['items']) == (1_300, 3)
    assert p['memory files']['est_tokens'] == 500 and p['other instructions']['est_tokens'] == 100
    chars = 8_000 + 5_200 + len(SKILLS) + 400 + len(DEFERRED) + 2_000 + 80
    g = group(d)
    assert g['est_recorded_tokens'] == one(chars // 4) and g['est_of_measured'] == one(round(chars / 4 / 5_000, 2))
    kinds = by_kind(d)
    assert {n['name'] for n in kinds['skills']['names']} == {'plug:charts', 'idle'}  # pdf: its file was read
    assert {n['name'] for n in kinds['tools']['names']} == {'mcp__calendar'}  # mail: called from inside the script
    assert {n['name'] for n in kinds['tool_definitions']['names']} == {'mcp__docs__search', 'wait'}
    assert kinds['memory_files']['use_recorded'] is False and kinds['instructions']['use_recorded'] is False


def test_codex_a_long_word_in_what_a_tool_was_given_does_not_hang_the_report(codex_report):
    """A patch with encoded data in it is one word. Trying it from each of its letters took 10 s for 40 KB and four times that for twice the size."""
    began = time.monotonic()
    d = codex_report((cx.THREAD, [
        cx.meta(), item(0, message('developer', ('host_skills.instructions', SKILLS + f'\n- long: {"b" * 40_000} (file: r0/long/SKILL.md)'))),
        item(1, {'type': 'custom_tool_call', 'call_id': 'a', 'name': 'exec', 'input': 'a' * 40_000 + ' cat r0/pdf-files/SKILL.md r0\\\\idle\\SKILL.md'}),
        cx.use(2, 'r1', inp=5_000, cached=0)]))
    assert time.monotonic() - began < 5
    assert {n['name'] for n in by_kind(d)['skills']['names']} == {'plug:charts', 'long'}


def test_codex_tools_added_later_are_growth_and_name_the_break(codex_report):
    d = codex_report((cx.THREAD, [
        cx.meta(), item(0, added(('functions', [fn('exec', 4_000)]))), item(0, message('user', ('user.text', 'x' * 40))),
        cx.use(1, 'r1', inp=50_000, cached=0), cx.use(2, 'r2', inp=50_100, cached=49_900),
        item(3, added(('functions', [fn('view', 8_000)]))), cx.use(4, 'r3', inp=52_200, cached=10_000)]))
    (b,) = d['cache_breaks']['top']
    assert (b['cause'], b['lost_tokens'], b['cache_write_tokens'], b['tool_diff']) == ('tool_set', 39_900, None, dict(added=['view'], removed=[]))
    assert d['growth']['top'][0]['components'] == [dict(component='tool definitions', est_tokens=2_000)]
    assert parts(d['components'])['tool definitions']['est_resent_tokens'] == 2_000  # exec in two later requests; view in none


def test_codex_a_break_is_read_from_cache_reads_because_it_reports_no_writes(codex_report):
    """Every write is 0 there: the rule that asks for a write would report 0 breaks whatever happened."""
    d = codex_report((cx.THREAD, [cx.meta(), cx.use(1, 'r1', inp=50_000, cached=40_000), cx.use(2, 'r2', inp=51_000, cached=5_000),
                                  cx.use(3, 'r3', inp=51_500, cached=50_900), cx.use(4, 'r4', inp=20_000, cached=2_000)]))
    b = d['cache_breaks']
    assert (b['breaks'], b['pairs_from_reads_only'], b['prompt_got_shorter']) == (1, 3, 1)
    assert b['by_cause']['unknown']['lost_tokens'] == 35_000
    assert 'no cache writes reported in 3 pairs' in d['support']['cache_breaks']['reason']


def test_codex_a_compaction_replaces_what_the_context_held(codex_report):
    d = codex_report((cx.THREAD, [
        cx.meta(base_instructions={'text': 'b' * 400}), item(0, added(('functions', [fn('exec', 4_000)]))),
        item(0, message('developer', ('permissions.instructions', 'p' * 4_000))),
        cx.use(1, 'r1', inp=50_000, cached=40_000), cx.use(2, 'r2', inp=50_500, cached=50_000),
        cx.line('compacted', {'message': '', 'replacement_history': [
            message('developer', ('permissions.instructions', 'p' * 400)), added(('functions', [fn('exec', 4_000)]))]}, 3),
        cx.line('event_msg', {'type': 'context_compacted'}, 4), cx.use(5, 'r3', inp=40_000, cached=5_000), cx.use(6, 'r4', inp=40_100, cached=39_000)]))
    p = parts(d['components'])
    assert (p['system prompt']['items'], p['system prompt']['requests']) == (1, 4)  # not part of the conversation
    assert (p['tool definitions']['items'], p['tool definitions']['est_resent_tokens']) == (2, 2_000)
    assert (p['other instructions']['est_tokens'], p['other instructions']['est_resent_tokens']) == (1_100, 1_100)
    assert [b['cause'] for b in d['cache_breaks']['top']] == ['compaction']
    assert sorted((r['first_request'], r['last_request']) for r in d['growth']['top']) == [(1, 2), (3, 4)]


def test_codex_without_recorded_tools_bounds_their_size_and_a_fork_is_left_out(codex_report):
    own = cx.use(9, 'f1', inp=9_000)
    own['payload'].update(thread_id='thread-bbbb', session_id='thread-bbbb')
    d = codex_report(
        (cx.THREAD, [cx.meta(base_instructions={'text': 'b' * 8_000}),
                     item(0, message('developer', (None, '<permissions instructions>'.ljust(400, 'p')), kinds=False)),
                     item(0, message('user', (None, 'x' * 1_600), kinds=False)),
                     item(1, {'type': 'reasoning', 'encrypted_content': 'z' * 900}),
                     cx.use(1, 'r1', inp=9_000, cached=0), cx.use(2, 'r2', inp=9_100, cached=8_000)]),
        ('thread-bbbb', [cx.meta(id='thread-bbbb', session_id='thread-bbbb', forked_from_id=cx.THREAD), cx.meta(), own]))
    g = group(d, 'tool definitions')
    assert (g['contexts'], g['est_not_recorded_tokens'], g['est_resent_tokens']) == (1, one(6_500), 6_500)  # 9,000 - 10,000 / 4
    assert d['prompt_start']['contexts_not_judged'] == 1
    assert '2 of 2 contexts do not record their tool definitions' in d['support']['never_used']['reason']
    assert parts(d['components'])['other instructions']['est_tokens'] == 100


def test_codex_malformed_lines_are_left_out(codex_report):
    bad = [{'type': 'additional_tools', 'tools': 'x'}, {'type': 'additional_tools', 'tools': [None, {'name': 7, 'tools': [3, {}]}]},
           {'type': 'message', 'role': 'developer', 'content': 'text'}, {'type': 'message', 'role': 'user', 'content': [None, {'text': 5}]},
           {'type': 'message', 'role': 'user', 'content': 7}, {'type': 'message', 'role': 'user', 'content': [], 'internal_chat_message_metadata_passthrough': 'x'}]
    d = codex_report((cx.THREAD, [cx.meta(base_instructions=[SECRET]), *(item(0, b) for b in bad),
                                  item(0, message('developer', ('permissions.instructions', 'p' * 400))),
                                  cx.line('compacted', {'replacement_history': 7}, -5), cx.use(1, 'r1', inp=9_000, cached=0)]))
    p = parts(d['components'])
    assert 'system prompt' not in p and p['other instructions']['est_tokens'] == 100


# ---- OpenCode ------------------------------------------------------------------------------------------------------

CATALOGUE = {'header': 'h' * 400, 'blocks': [{'_tag': 'tool', 'path': ['media', 'image'], 'text': SECRET.ljust(800, 'i')},
                                           {'_tag': 'tool', 'path': ['media', 'video'], 'text': 'v' * 1_200},
                                           {'_tag': 'namespace', 'path': ['browser'], 'text': 'n' * 400}]}
BLOCKS = {'core/codemode': CATALOGUE, 'core/date': 'd' * 400,
          'core/skill-guidance': [{'id': 'pdf', 'name': 'pdf', 'description': 'p' * 394},
                                  {'id': 'charts', 'name': 'charts', 'description': SECRET.ljust(388, 'c')}],
          'core/mcp-guidance': [{'server': 'docs', 'instructions': 'q' * 396}],
          'core/instructions': [{'path': f'/{SECRET}/AGENTS.md'.ljust(100, '/'), 'content': 'a' * 1_900}]}


def opencode_report(tmp_path, monkeypatch, rows, epoch=1, extra=()):
    data = tmp_path / 'data'
    monkeypatch.setenv('OPENCODE_DATA_DIR', str(data))
    oc.make_db(data / 'opencode.db', rows)
    with closing(sqlite3.connect(data / 'opencode.db')) as db:
        db.execute('CREATE TABLE instruction_blob (hash text, value text)')
        db.execute('CREATE TABLE instruction_state (session_id text, epoch_start integer, through_seq integer, initial_values text, current_values text)')
        db.executemany('INSERT INTO instruction_blob VALUES (?,?)', [(f'h-{k}', json.dumps(v)) for k, v in BLOCKS.items()])
        db.execute('INSERT INTO instruction_state VALUES (?,?,?,?,?)', (oc.SID, epoch, epoch, json.dumps({k: f'h-{k}' for k in BLOCKS}), '{}'))
        db.executemany('INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)', extra)
        db.commit()
    opencode.ingest(data, tmp_path / 'home')
    (d,) = composition.build(*composition.load(tmp_path / 'home'))['sources']
    assert SECRET not in json.dumps(d) + text_of(d)
    return d


def ran(n, name, at, inputs=None, inner=()):
    data = {'type': 'tool', 'name': name, 'time': {'completed': oc.ms(at)},
            'state': {'status': 'completed', 'input': inputs or {}, 'content': [{'type': 'text', 'text': 'ok'}],
                      'metadata': {'toolCalls': [{'tool': t} for t in inner]}}}
    return ('m1', oc.SID, n, 'tool', f'call-{n}', oc.ms(at), oc.ms(at), json.dumps(data))


def test_opencode_sizes_its_instruction_blocks_and_bounds_the_rest(tmp_path, monkeypatch):
    d = opencode_report(tmp_path, monkeypatch, [
        oc.user(0, seq=2), oc.assistant('m1', 1, oc.use(0, read=0, write=10_000), seq=3),
        oc.assistant('m2', 9, oc.use(0, read=10_000, write=100), seq=4)],
        extra=[ran(1, 'execute', 4, inner=['media.image']), ran(2, 'skill', 5, {'id': 'pdf'})])
    p = parts(d['components'])
    assert (p['tool definitions']['est_tokens'], p['tool definitions']['items'], p['tool definitions']['requests']) == (500, 2, 2)
    assert (p['skill listing']['est_tokens'], p['memory files']['est_tokens'], p['other instructions']['est_tokens']) == (200, 500, 300)
    g = group(d, 'system prompt', 'built-in tool definitions')
    recorded = 2_800 + 800 + 400 + 2_000 + 400 + len(SECRET)  # the blocks, and what the user typed
    assert g['est_recorded_tokens'] == one(recorded // 4) and g['est_not_recorded_tokens'] == one(10_000 - recorded // 4)
    kinds = by_kind(d)
    assert [n['name'] for n in kinds['tool_definitions']['names']] == ['media.video']
    assert [n['name'] for n in kinds['skills']['names']] == ['charts'] and [n['name'] for n in kinds['mcp_servers']['names']] == ['docs']


def test_opencode_blocks_of_a_later_epoch_say_nothing_about_the_start(tmp_path, monkeypatch):
    boundary = ('c', oc.SID, 'compaction', 4, oc.ms(3), oc.ms(3), json.dumps({'status': 'started'}))
    changed = ('s', oc.SID, 'system', 6, oc.ms(6), oc.ms(6), json.dumps({'text': SECRET.ljust(800, 'z')}))
    d = opencode_report(tmp_path, monkeypatch, [
        oc.user(0, seq=2), oc.assistant('m1', 1, oc.use(0, read=1, write=10_000), seq=3), boundary,
        oc.assistant('m2', 5, oc.use(0, read=2_000, write=7_000), seq=5), changed,
        oc.assistant('m3', 8, oc.use(0, read=9_000, write=200), seq=7)], epoch=4)
    p = parts(d['components'])
    assert p['tool definitions']['requests'] == 2 and p['memory files']['requests'] == 2
    assert p['other instructions']['est_tokens'] == 300 + 200  # a changed instruction is appended as a message
    g = group(d, 'system prompt', 'built-in tool definitions', 'instructions')
    assert g['est_recorded_tokens'] == one(len(SECRET) // 4)
    assert d['cache_breaks']['by_cause']['compaction']['breaks'] == 1


def test_opencode_without_the_instruction_tables_still_answers(tmp_path, monkeypatch):
    data = oc.write_default(tmp_path, [oc.user(0), oc.assistant('m1', 1), oc.assistant('m2', 2)])
    monkeypatch.setenv('OPENCODE_DATA_DIR', str(data))
    opencode.ingest(data, tmp_path / 'home')
    (d,) = composition.build(*composition.load(tmp_path / 'home'))['sources']
    assert group(d, 'system prompt', 'built-in tool definitions', 'instructions')['contexts'] == 1
    assert d['never_used'] is None and 'no line' in d['support']['never_used']['reason']


# ---- Hermes --------------------------------------------------------------------------------------------------------

def test_hermes_sizes_the_stored_system_prompt_and_bounds_the_tools(tmp_path):
    home = hermes(tmp_path, [(pre(0), sent(0, 0, 9_990, 100)), (pre(1), sent(1, 10_000, 90, 110))],
                  [('user', 'u' * 400, None, None, 99, 1, 0), MESSAGE, ('user', 'later' * 100, None, None, 105, 1, 0)])
    d = hermes_report(home)
    assert group(d, 'system prompt', 'tool definitions')['est_not_recorded_tokens'] == one(10_000 - 100)
    with closing(sqlite3.connect(home / 'state.db')) as db:
        db.execute('ALTER TABLE sessions ADD COLUMN system_prompt TEXT')
        db.execute('UPDATE sessions SET system_prompt = ?', (SECRET.ljust(8_000, 's'),))
        db.commit()
    d = hermes_report(home)
    p = parts(d['components'])['system prompt']
    assert (p['est_tokens'], p['est_resent_tokens'], p['requests']) == (2_000, 2_000, 2)
    assert group(d, 'tool definitions')['est_not_recorded_tokens'] == one(10_000 - 2_100)
    assert SECRET not in json.dumps(d) + text_of(d)


# ---- every source, every question ----------------------------------------------------------------------------------

def test_every_question_says_what_it_rests_on_and_what_is_not_recorded():
    for source, gaps in composition.UNRECORDED.items():
        assert set(gaps) == set(composition.ITEMS) and all(gaps.values()), source
        got = composition._support(source, [], {}, [{}], dict(stretches=0), dict(pairs=0), None, dict(why=[], groups=[]))
        for name in ITEMS:
            assert got[name]['reason'] and got[name]['not_recorded'], (source, name)
            assert source == 'sdk' or got[name]['measured'] or got[name]['estimated'], (source, name)
