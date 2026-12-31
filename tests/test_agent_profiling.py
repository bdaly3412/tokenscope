"""Profiling parity (#139): tool results, projects and child sessions of ingested agents, completion of partial
observations, and reconciliation of each adapter's synthetic fixture against totals kept by hand."""
import itertools
import json
import random
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from tokenscope import claudecode, codex, experiment, opencode, optimise, projects, sdk, sources, tasks

FIXTURES = Path(__file__).parent / 'fixtures' / 'agents'
TRUTH = json.loads((FIXTURES / 'truth.json').read_text(encoding='utf-8'))
SECRET = 'SECRETMARKER-4711'
NOW = 1796119200 + 3600  # an hour after the fixtures' 2026-12-01T10:00:00Z
TOKENS = ('input_tokens', 'cached_input_tokens', 'cache_write_tokens', 'output_tokens', 'reasoning_tokens')


@pytest.fixture(autouse=True)
def _fixtures_have_fixed_dates(monkeypatch):
    """Their calls grow older than an ingest keeps."""
    monkeypatch.setattr(sdk, 'FILE_DAYS', 3650)


def make_opencode(root, version='2.3'):
    root.mkdir(parents=True)
    with closing(sqlite3.connect(root / 'opencode.db')) as db:
        db.executescript((FIXTURES / f'opencode-db-{version}' / 'opencode.sql').read_text(encoding='utf-8'))
    return root


def fixture(agent, tmp_path):
    """(data directory, adapter ingest) of an agent's fixture (``agent`` or ``agent-version``), copied so that nothing
    writes into the repository."""
    if agent.startswith('opencode'):
        return make_opencode(tmp_path / 'oc', agent.partition('-')[2] or '2.3'), opencode.ingest
    if agent == 'claude-code':
        agent_dir, name, sub, module = 'claude', 'claude-code-2.1', 'projects', claudecode
    else:
        agent_dir, sub, module = 'codex', '', codex
        name = 'codex-rollout-' + (agent.partition('-')[2] or '0.163')
    agent = agent_dir
    shutil.copytree(FIXTURES / name, tmp_path / agent)
    return tmp_path / agent / sub if sub else tmp_path / agent, module.ingest


def totals(home, agent):
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        row = db.execute(f"SELECT COUNT(*), {', '.join(f'SUM({k})' for k in TOKENS)} FROM requests").fetchone()
    return dict(zip(('calls', *TOKENS), row))


def tool_rows(agent, root, home):
    wanted = sources.agent_sessions(home)[agent]
    if agent == 'claude-code':
        return claudecode.load_tool_results(root, None)
    return {'codex': codex, 'opencode': opencode}[agent].load_tool_results(root, wanted)[0]


# ---- reconciliation ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', ['codex', 'codex-0.179', 'opencode', 'opencode-2.6', 'claude-code'])
def test_fixture_reconciles_with_hand_kept_truth(tmp_path, name):
    root, ingest = fixture(name, tmp_path)
    agent = name if name == 'claude-code' else name.split('-')[0]
    home, truth = tmp_path / 'h', TRUTH[name]
    now = time.time() + 1000  # past the Claude reader's "still streaming" window
    ingest(root, home, now=now)
    assert totals(home, agent) == truth['totals']
    again = ingest(root, home, now=now)
    assert again['written'] == 0 and not again['upgraded'] and totals(home, agent) == truth['totals']
    got = [[r['session'], r['tool'], r['chars'], r['later_calls'], r['bounded']] for r in tool_rows(agent, root, home)]
    assert sorted(got) == sorted(truth['results'])
    meta = sources.load_sessions(home, dirs={agent: root})
    assert {projects.of(meta).project(m).name.lower() for m in meta.values()} == {truth['project']}
    assert {sid: meta[sid]['parent'] for sid in truth.get('parents', {})} == truth.get('parents', {})


@pytest.mark.parametrize('agent', ['codex', 'opencode'])
def test_capabilities_say_what_each_source_supports_and_nothing_private_leaves(tmp_path, agent):
    root, ingest = fixture(agent, tmp_path)
    home = tmp_path / 'h'
    ingest(root, home)
    s = optimise.Snapshot(home, source='all', now=NOW, **{f'{agent}_dir': root})
    cap = optimise.capabilities(s)[agent]
    assert (cap['tool_attribution'], cap['delegation'], cap['project_attribution']) == ('available',) * 3
    assert cap['failed_calls'] == ('available' if agent == 'opencode' else 'unavailable')
    assert s.tool_input_total == TRUTH[agent]['totals']['input_tokens']
    assert ('lower bound' in cap.get('reasons', '')) is (agent == 'opencode')
    assert optimise.coverage(s)['tool_result_input_tokens'] == s.tool_input_total
    assert s.project_of(next(iter(TRUTH[agent]['parents'])))[1] == 'inferred'
    doc = optimise.build(home, now=NOW, source='all')  # default directories are empty here (conftest)
    assert SECRET not in json.dumps(doc)
    missing = doc['capabilities'][agent]
    assert (missing['tool_attribution'], missing['delegation'], missing['project_attribution']) == ('unavailable',) * 3
    assert 'no session record' in missing['reasons'] and doc['coverage']['tool_result_input_tokens'] == 0
    hermes_only = optimise.capabilities(optimise.Snapshot(home, source='hermes', now=NOW, **{f'{agent}_dir': root}))
    assert hermes_only[agent]['tool_attribution'] == 'unavailable' and '--source all' in hermes_only[agent]['reasons']
    for path in home.rglob('*'):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path.name


@pytest.mark.parametrize('agent, variable', [('codex', 'CODEX_HOME'), ('opencode', 'OPENCODE_DATA_DIR')])
def test_a_task_follows_the_child_sessions_an_agent_names(tmp_path, monkeypatch, agent, variable):
    """#138 with #139: binding the parent session is enough while the agent's files name the parent, and not after."""
    root, ingest = fixture(agent, tmp_path)
    home, sessions = tmp_path / 'h', TRUTH[agent]['parents']
    ingest(root, home, now=time.time())
    main = next(sid for sid, parent in sessions.items() if parent is None)
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        calls = dict(db.execute('SELECT session_id, COUNT(*) FROM requests GROUP BY 1'))
    assert set(calls) == set(sessions) and len(calls) == 2
    monkeypatch.setenv(variable, str(root))
    tasks.bind('ship', f'agent:{agent}', main, home=home)
    r = tasks.report(home, 'ship')
    assert r['explicit']['calls'] == sum(calls.values()) and r['unavailable']['delegation'] == []
    monkeypatch.setenv(variable, str(tmp_path / 'gone'))
    r = tasks.report(home, 'ship')
    assert r['explicit']['calls'] == calls[main] and r['unavailable']['delegation'] == [f'agent:{agent}']


def test_a_task_says_claude_code_names_no_child_sessions(tmp_path, monkeypatch):
    root, ingest = fixture('claude-code', tmp_path)
    home = tmp_path / 'h'
    ingest(root, home, now=time.time() + 1000)
    monkeypatch.setattr(claudecode, 'default_dir', lambda *_: root)
    sid = next(iter(sources.agent_sessions(home)['claude-code']))
    assert sources.load_sessions(home)[sid]['cwd']  # the project is known, the parent is not
    tasks.bind('ship', 'agent:claude-code', sid, home=home)
    r = tasks.report(home, 'ship')
    assert r['total']['calls'] and r['unavailable']['delegation'] == ['agent:claude-code']


@pytest.mark.parametrize('agent, variable', [('codex', 'CODEX_HOME'), ('opencode', 'OPENCODE_DATA_DIR')])
def test_finding_ids_and_monitoring_know_the_ingested_agent(tmp_path, monkeypatch, agent, variable):
    """#141 with #139: whose tool results a finding is about is part of its id, and does not change when the agent's files
    go. A before/after comparison can see the project of these calls, until then."""
    root, ingest = fixture(agent, tmp_path)
    home, name = tmp_path / 'h', f'agent:{agent}'
    of = lambda **kw: optimise.Snapshot(home, now=NOW, **{'source': 'all', **kw}).tool_sources
    assert of() == ('hermes',)
    ingest(root, home, now=time.time())
    monkeypatch.setenv(variable, str(root))
    mix = lambda: experiment.project_mix(sources.load_attempts(home), sources.load_sessions(home), [name], 0, time.time())
    assert set(of()) == {agent, 'hermes'} and of(only=['default']) == of(source='hermes') == ('hermes',)
    assert len(mix()) == 1 and '' not in mix()
    monkeypatch.setenv(variable, str(tmp_path / 'gone'))
    assert set(of()) == {agent, 'hermes'} and mix() == {'': 100.0}


def test_agent_files_are_read_only_for_sessions_the_ledger_holds(tmp_path):
    root, _ = fixture('codex', tmp_path)
    other = tmp_path / 'h'
    sdk.record({'agent': 'codex', 'event_id': 'x', 'outcome': 'success', 'session_id': 'elsewhere', 'started_at': NOW - 5,
                'input_tokens': 10, 'output_tokens': 1}, other)
    covered = {}
    assert sources.load_agent_tool_results(other, dirs={'codex': root}, covered=covered) == []
    assert covered['codex']['read'] == set() and sources.load_sessions(other, dirs={'codex': root}) == {}


def test_a_source_without_tool_data_does_not_dilute_the_shares(tmp_path):
    root, ingest = fixture('codex', tmp_path)
    home = tmp_path / 'h'
    ingest(root, home)
    sdk.record({'agent': 'mybot', 'event_id': 'x', 'outcome': 'success', 'session_id': 's', 'started_at': NOW - 5,
                'input_tokens': 10 ** 6, 'output_tokens': 1}, home)
    s = optimise.Snapshot(home, source='all', now=NOW, codex_dir=root)
    assert s.tool_input_total == TRUTH['codex']['totals']['input_tokens'] < s.input_total


def test_unknown_output_shape_is_partial_not_zero(tmp_path):
    root, ingest = fixture('codex', tmp_path)
    home = tmp_path / 'h'
    ingest(root, home)
    path = next(root.rglob('*000000000001.jsonl'))
    lines = [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]
    next(x for x in lines if x['payload'].get('type') == 'function_call_output')['payload']['output'] = 17
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    s = optimise.Snapshot(home, source='all', now=NOW, codex_dir=root)
    assert optimise.capabilities(s)['codex']['tool_attribution'] == 'partial'
    assert len(s.results) == len(TRUTH['codex']['results']) - 1 and all(r['chars'] for r in s.results)


def test_only_an_explicit_parent_counts(tmp_path):
    assert codex._header({'source': 'cli', 'parent_thread_id': 'p'})['parent'] is None  # a fork, not a child
    assert codex._header({'source': {'subagent': 'review'}}) == {'cwd': None, 'parent': None, 'parent_known': False}
    assert codex._header({'source': {'subagent': 'x'}, 'parent_thread_id': 'p'})['parent'] == 'p'
    assert codex._header({})['parent_known'] is False
    root = make_opencode(tmp_path / 'oc')
    with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
        db.execute('ALTER TABLE session_v2 DROP COLUMN parent_id')
    meta = opencode.session_meta(root, {'ses_child'})
    assert meta['ses_child']['parent'] is None and meta['ses_child']['parent_known'] is False


def ledger_by_session(home, agent):
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        return {r[0]: list(r[1:]) for r in db.execute(
            f"SELECT session_id, {', '.join(f'SUM({k})' for k in TOKENS)} FROM requests GROUP BY 1")}


def change_db(root, sql, *args):
    with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
        db.execute(sql, args)


def rewrite(root, *swaps):
    for path in root.rglob('*.jsonl'):
        text = path.read_text(encoding='utf-8')
        for old, new in swaps:
            text = text.replace(old, new)
        path.write_text(text, encoding='utf-8')


def test_codex_totals_equal_the_running_total_codex_keeps(tmp_path):
    root, ingest = fixture('codex-0.179', tmp_path)
    home, own = tmp_path / 'h', {}
    ingest(root, home)
    for path in root.rglob('*.jsonl'):
        lines = [json.loads(x)['payload'] for x in path.read_text(encoding='utf-8').splitlines()]
        total = [x['info']['total_token_usage'] for x in lines if x.get('type') == 'token_count'][-1]
        own[lines[0]['id']] = [total[k] for k in ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                                                  'output_tokens', 'reasoning_output_tokens')]
    assert ledger_by_session(home, 'codex') == own


def test_opencode_totals_equal_the_session_totals_opencode_keeps(tmp_path):
    root, ingest = fixture('opencode-2.6', tmp_path)
    home = tmp_path / 'h'
    out = ingest(root, home)
    with closing(sqlite3.connect(root / 'opencode.db')) as db:
        own = {sid: [i + read + write, read, write, o + r, r] for sid, i, o, r, read, write in db.execute(
            'SELECT id, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write '
            'FROM session_v2')}
    assert ledger_by_session(home, 'opencode') == own and out['skipped'] == {}
    with closing(sqlite3.connect(sdk.ledger_path(home, 'opencode'))) as db:
        assert db.execute("SELECT COUNT(*) FROM requests WHERE kind = 'auxiliary'").fetchone()[0] == 1  # the compaction
    assert ingest(root, home)['written'] == 0 and ledger_by_session(home, 'opencode') == own


def test_opencode_unfinished_or_countless_compaction_is_not_a_call(tmp_path):
    root = make_opencode(tmp_path / 'oc', '2.6')
    change_db(root, "UPDATE session_message SET data = json_set(data, '$.status', 'running') WHERE type = 'compaction'")
    out = opencode.ingest(root, tmp_path / 'h')
    assert (out['calls'], out['skipped']) == (4, {'in_progress': 1})
    change_db(root, "UPDATE session_message SET data = json_remove(data, '$.tokens') WHERE type = 'compaction'")
    out = opencode.ingest(root, tmp_path / 'h2')
    assert (out['calls'], out['skipped']) == (4, {})


def test_opencode_shell_family_and_part_text_are_read(tmp_path):
    root = make_opencode(tmp_path / 'oc', '2.6')
    shell = lambda: next(r for r in opencode.load_tool_results(root, {'ses_a'}, big_tokens=10)[0] if r['tool'] == 'shell')
    assert shell()['family'] == 'pytest'
    change_db(root, "UPDATE session_part SET data = json_set(data, '$.state.content[0].text', ?) WHERE call_id = 'p1'",
              'src/alpha_one.py src/beta_two.py src/gamma_three.py ' * 2)
    assert shell()['unreferenced'] is True
    change_db(root, "INSERT INTO session_part VALUES ('m2', 'ses_a', 1, 'text', NULL, 0, 0, ?)",
              json.dumps({'type': 'text', 'text': 'see beta_two.py'}))
    assert shell()['unreferenced'] is False


# ---- formats the readers do not know -----------------------------------------------------------------------------

def test_codex_renamed_usage_record_still_counts_from_token_count(tmp_path):
    root, ingest = fixture('codex-0.179', tmp_path)
    rewrite(root, ('"token_usage_record"', '"usage_v9"'))
    out = ingest(root, tmp_path / 'h')
    assert (out['calls'], out['skipped']) == (3, {})


def test_codex_renamed_usage_fields_are_reported_not_read_as_zero(tmp_path):
    root, ingest = fixture('codex-0.179', tmp_path)
    rewrite(root, ('"input_tokens"', '"in_v9"'), ('"output_tokens"', '"out_v9"'))
    out = ingest(root, tmp_path / 'h')
    assert (out['calls'], out['skipped']) == (0, {'no_usage': 6})  # three records, three counts


def test_codex_renamed_usage_lines_are_reported(tmp_path):
    root, ingest = fixture('codex-0.179', tmp_path)
    rewrite(root, ('"token_usage_record"', '"usage_v9"'), ('"token_count"', '"count_v9"'))
    out = ingest(root, tmp_path / 'h')
    assert (out['calls'], out['skipped']) == (0, {'turns_without_usage_file': 1})  # only the parent ends a turn


@pytest.mark.parametrize('change, calls, skipped', [
    ("UPDATE session_message SET type = 'assistant_v9' WHERE type IN ('assistant', 'compaction')", 0,
     {'session_usage_without_messages': 2}),
    ("UPDATE session_message SET data = json_remove(json_set(data, '$.usage', json_extract(data, '$.tokens')), "
     "'$.tokens') WHERE type = 'assistant'", 1, {'no_usage': 4}),  # the compaction still reads
    ('ALTER TABLE session_message RENAME COLUMN data TO data_v9', 0, {'unreadable_db': 1}),
])
def test_opencode_newer_format_is_reported(tmp_path, change, calls, skipped):
    root = make_opencode(tmp_path / 'oc', '2.6')
    change_db(root, change)
    out = opencode.ingest(root, tmp_path / 'h')
    assert (out['calls'], out['skipped']) == (calls, skipped)


def test_capabilities_say_exec_commands_have_no_family(tmp_path):
    root, ingest = fixture('codex-0.179', tmp_path)
    home = tmp_path / 'h'
    ingest(root, home)
    cap = optimise.capabilities(optimise.Snapshot(home, source='all', now=NOW, codex_dir=root))['codex']
    assert 'command_families:' in cap['reasons']


def test_compressed_rollouts_beside_the_plain_ones_are_counted(tmp_path, monkeypatch):
    root, ingest = fixture('codex-0.179', tmp_path)
    path = sorted(root.rglob('*.jsonl'))[0]
    path.with_name(path.name + '.zst').write_bytes(b'unreadable here')
    path.unlink()
    monkeypatch.setattr(codex, 'zstd', None)
    out = ingest(root, tmp_path / 'h')
    assert (out['files'], out['calls'], out['skipped']) == (2, 1, {'zst_unsupported': 1})
    home = tmp_path / 'h2'
    sdk.record({'agent': 'codex', 'event_id': 'z', 'outcome': 'success', 'session_id': 'elsewhere', 'started_at': NOW - 5,
                'input_tokens': 1, 'output_tokens': 1}, home)
    cap = optimise.capabilities(optimise.Snapshot(home, source='all', now=NOW, codex_dir=root))['codex']
    assert cap['tool_attribution'] == 'unavailable' and 'Python 3.14+' in cap['reasons']
    assert 'R02 does not apply' in cap['reasons'] and 'project_attribution:' in cap['reasons']


# ---- end to end: the rules that need tool results -----------------------------------------------------------------

def codex_home(tmp_path, turns=14):
    """One session per finding: three oversized outputs, and a broad search repeating with the same size."""
    root = tmp_path / 'codex'
    day = root / 'sessions' / '2026' / '12' / '01'
    day.mkdir(parents=True)
    for n, (command, size) in enumerate((('cat big.log', 100_000), ('rg needle', 8_000))):
        sid = f'cccccccc-0000-4000-8000-00000000000{n}'
        lines = [{'type': 'session_meta', 'payload': {'id': sid, 'cwd': '/w/app', 'source': 'cli'}}]
        for i in range(turns):
            item = {'type': 'function_call', 'name': 'exec_command', 'call_id': f'{sid}-{i}',
                    'arguments': json.dumps({'cmd': command})}
            lines.append({'type': 'response_item', 'payload': item})
            lines.append({'type': 'token_usage_record', 'payload': {'thread_id': sid, 'response_id': f'{sid}-r{i}', 'usage': {
                'input_tokens': 40_000 + 1_000 * i, 'cached_input_tokens': 39_000, 'output_tokens': 20}}})
            lines.append({'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': f'{sid}-{i}',
                                                               'output': 'x' * size}})
        stamp = [dict(x, timestamp=f'2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z') for i, x in enumerate(lines)]
        (day / f'rollout-2026-12-01T10-00-0{n}-{sid}.jsonl').write_text(
            ''.join(json.dumps(x) + '\n' for x in stamp), encoding='utf-8')
    return root


def opencode_home(tmp_path, turns=14):
    """The same file read again and again, and results big enough for R01."""
    root = make_opencode(tmp_path / 'opencode')
    start = (NOW - 3600) * 1000
    with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
        db.execute('DELETE FROM session_message')
        db.execute('DELETE FROM session_part')
        for i in range(turns):
            state = {'status': 'completed', 'input': {'filePath': '/w/app/big.py'}, 'output': 'y = 1\n' * 16_000}
            data = {'time': {'created': start + i * 1000, 'completed': start + i * 1000 + 500},
                    'model': {'providerID': 'p', 'id': 'm'},
                    'tokens': {'input': 100, 'output': 20, 'reasoning': 0, 'cache': {'read': 30_000, 'write': 900}},
                    'content': [{'type': 'tool', 'id': f't{i}', 'name': 'read', 'state': state}]}
            db.execute('INSERT INTO session_message VALUES (?,?,?,?,?,?,?)',
                       (f'm{i}', 'ses_main', 'assistant', i, start + i * 1000, start, json.dumps(data)))
    return root


def test_codex_home_yields_tool_findings(tmp_path, monkeypatch):
    root, home = codex_home(tmp_path), tmp_path / 'h'
    codex.ingest(root, home)
    monkeypatch.setenv('CODEX_HOME', str(root))
    doc = optimise.build(home, now=NOW, source='all')
    rules = {f['rule'] for f in doc['findings']}
    assert {'R01', 'R15'} <= rules and 'R02' not in rules  # Codex has no whole-file read tool
    r01 = next(f for f in doc['findings'] if f['rule'] == 'R01')
    assert r01['scope']['tool'] == 'exec_command' and r01['observation']['results_over_threshold'] == 14
    assert doc['capabilities']['codex']['tool_attribution'] == 'available'


def test_opencode_home_yields_tool_findings(tmp_path, monkeypatch):
    root, home = opencode_home(tmp_path), tmp_path / 'h'
    opencode.ingest(root, home)
    monkeypatch.setenv('OPENCODE_DATA_DIR', str(root))
    doc = optimise.build(home, now=NOW, source='all')
    found = {f['rule']: f for f in doc['findings']}
    assert {'R01', 'R02'} <= set(found)
    assert found['R02']['observation']['worst_file'] == 'big.py' and '/w/app' not in json.dumps(doc)


def test_codex_child_sessions_support_the_delegation_rule(tmp_path, monkeypatch):
    root, home = tmp_path / 'codex', tmp_path / 'h'
    (root / 'sessions').mkdir(parents=True)
    parent = 'dddddddd-0000-4000-8000-000000000000'
    for n in range(7):
        sid = f'dddddddd-0000-4000-8000-00000000000{n}'
        source = 'cli' if n == 0 else {'subagent': {'thread_spawn': {'parent_thread_id': parent}}}
        lines = [{'type': 'session_meta', 'payload': {'id': sid, 'source': source}},
                 {'timestamp': '2026-12-01T10:00:00Z', 'type': 'token_usage_record', 'payload': {
                     'thread_id': sid, 'response_id': f'r{n}', 'usage': {'input_tokens': 5_000, 'cached_input_tokens': 0,
                                                                        'cache_write_input_tokens': 0, 'output_tokens': 5}}}]
        (root / 'sessions' / f'rollout-{sid}.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    codex.ingest(root, home)
    monkeypatch.setenv('CODEX_HOME', str(root))
    found = {f['rule']: f for f in optimise.build(home, now=NOW, source='all')['findings']}
    assert found['R06']['observation']['child_sessions'] == 6 and found['R06']['observation']['parent_sessions'] == 1


# ---- partial observations ----------------------------------------------------------------------------------------

def test_combine_fills_and_never_lowers_in_any_order():
    full = dict(input_tokens=100, cached_input_tokens=60, cache_write_tokens=10, output_tokens=40, reasoning_tokens=7,
                model='m', ended_at=20.0, started_at=10.0, outcome='success')
    rng = random.Random(139)
    for _ in range(200):
        seen = [{k: v if k in ('started_at', 'outcome') or rng.random() < 0.6 else None for k, v in full.items()}
                for _ in range(3)] + [dict(full)]
        results = []
        for order in itertools.permutations(seen):
            got = order[0]
            for other in order[1:]:
                new = claudecode.combine(got, other)
                assert all(new[k] is not None and (k != 'output_tokens' or new[k] >= v) for k, v in got.items() if v is not None)
                assert claudecode.combine(new, other) == new
                got = new
            results.append(got)
        assert all(r == full for r in results)


def test_combine_keeps_a_contradiction_as_first_seen():
    old = dict(input_tokens=100, cached_input_tokens=None, cache_write_tokens=None, output_tokens=5, reasoning_tokens=None)
    new = dict(input_tokens=90, cached_input_tokens=50, cache_write_tokens=0, output_tokens=3, reasoning_tokens=9)
    got = claudecode.combine(old, new)
    assert (got['input_tokens'], got['cached_input_tokens'], got['cache_write_tokens'], got['output_tokens'],
            got['reasoning_tokens']) == (100, None, None, 5, None)  # reasoning above the output is not taken
    bigger = claudecode.combine(dict(old, input_tokens=None), dict(new, input_tokens=None, cached_input_tokens=200))
    assert bigger['cached_input_tokens'] == 200
    over = claudecode.combine(old, dict(new, input_tokens=None, cached_input_tokens=200))
    assert over['cached_input_tokens'] is None  # would not fit in the known total


def row(home, agent):
    with closing(sqlite3.connect(sdk.ledger_path(home, agent))) as db:
        db.row_factory = sqlite3.Row
        (got,) = db.execute('SELECT r.*, t.first_chunk_at, t.finish_reason FROM requests r LEFT JOIN request_timing t '
                            'ON t.event_id = r.event_id').fetchall()
    return dict(got)


def codex_version(tmp_path, name, **usage):
    root = tmp_path / name
    (root / 'sessions').mkdir(parents=True)
    lines = [{'type': 'session_meta', 'payload': {'id': 'partial', 'source': 'cli'}},
             {'timestamp': '2026-12-01T10:00:00Z', 'type': 'token_usage_record',
              'payload': {'thread_id': 'partial', 'response_id': 'r', 'usage': usage}}]
    (root / 'sessions' / 'rollout-partial.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    return root


def test_codex_later_read_completes_the_row_and_an_older_copy_cannot_undo_it(tmp_path):
    early = codex_version(tmp_path, 'early', input_tokens=100, output_tokens=2)
    late = codex_version(tmp_path, 'late', input_tokens=100, output_tokens=30, cached_input_tokens=80,
                         cache_write_input_tokens=5, reasoning_output_tokens=9)
    home = tmp_path / 'h'
    codex.ingest(early, home, full=True)
    assert row(home, 'codex')['cached_input_tokens'] is None
    out = codex.ingest(late, home, full=True)
    assert (out['written'], out['duplicates'], out['upgraded']) == (0, 1, 1)
    done = row(home, 'codex')
    assert [done[k] for k in TOKENS] == [100, 80, 5, 30, 9]
    for root in (early, late):
        assert codex.ingest(root, home, full=True)['upgraded'] == 0
        assert row(home, 'codex') == done
    reverse = tmp_path / 'h2'
    codex.ingest(late, reverse, full=True)
    codex.ingest(early, reverse, full=True)
    assert row(reverse, 'codex') == done


def test_opencode_later_read_completes_an_errored_message(tmp_path):
    root, home = make_opencode(tmp_path / 'oc'), tmp_path / 'h'
    start = 1796119200000

    def put(data):
        with closing(sqlite3.connect(root / 'opencode.db')) as db, db:
            db.execute('DELETE FROM session_message')
            db.execute('INSERT INTO session_message VALUES (?,?,?,?,?,?,?)',
                       ('m', 'ses_main', 'assistant', 1, start, start, json.dumps(data)))

    error = {'type': 'ProviderError'}
    put({'time': {'created': start}, 'error': error, 'tokens': {'output': 1}})
    opencode.ingest(root, home)
    assert row(home, 'opencode')['input_tokens'] is None
    put({'time': {'created': start, 'completed': start + 900, 'firstToken': start + 100}, 'finish': 'error',
         'error': {**error, 'status': 500}, 'tokens': {'input': 4, 'output': 8, 'reasoning': 2, 'cache': {'read': 6, 'write': 1}}})
    assert opencode.ingest(root, home)['upgraded'] == 1
    done = row(home, 'opencode')
    assert [done[k] for k in TOKENS] == [11, 6, 1, 10, 2]
    assert (done['status_code'], done['finish_reason'], done['outcome']) == (500, 'error', 'failed')
    assert done['ended_at'] and done['first_chunk_at']
    assert opencode.ingest(root, home)['upgraded'] == 0 and row(home, 'opencode') == done
