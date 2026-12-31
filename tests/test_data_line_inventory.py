"""#143: a surface that shows a figure or a finding says whether the data behind it can be trusted.

Every CLI command and MCP tool, dashboard route and SDK function is listed here: as one that carries the line (and is
run to prove it) or as an exception with its reason. A new one fails this file until it is in one of the two."""
import argparse
import itertools
import json
import sqlite3
import time
from contextlib import closing

import pytest

from tokenscope import health, mcpserver, sdk, webdash
from tokenscope.cli import build_parser, main

GAP = '1 of 2 calls have missing or contradictory usage'
# command -> arguments after it. {home} {policy} {results} {out} are filled in; a leading --db goes before the command.
REPORTS = {
    **{name: '--home {home}' for name in (
        'today', 'week', 'context', 'tools', 'projects', 'waste', 'windows', 'compress-audit', 'whatif', 'models',
        'sessions', 'trend', 'anomalies', 'latency', 'profile', 'composition', 'optimise', 'health', 'history',
        'cache-sim', 'share')},
    'session': 's --home {home}',
    'outcomes': '--home {home} --results {results}',
    'check': '--home {home} --max-day 100000000',
    'budgets': 'suggest --home {home}',
    'report': '--home {home} --stdout',
    'export': '--home {home} --format jsonl',
    'init': '--home {home} --dry-run --claude-dir {out} --codex-dir {out} --opencode-dir {out}',
    'counterfactual': '--home {home} --from m-1 --to m-2 --results {results}',
    'route simulate': '{policy} --home {home} --results {results} --multipliers {mult}',
    'route recommend': '--home {home} --quality-target 0.9 --results {results}',
    'task show': 'job --home {home}',
    'experiment report': 'trial',
    'stats': '', 'diagnose': '', 'cachebust': '', 'task inspect': 'job', 'task export': 'job',
}
DB = ('stats', 'diagnose', 'cachebust', 'task inspect', 'task export')
AS_JSON = ('export', 'health')  # a data dump says it on stderr; `health` prints the state in its own words
NOT_REPORTS = {
    'status': 'the observer\'s own counters for one ledger, no usage figure',
    'doctor': 'a diagnosis of one ledger; it prints its retained-row evidence itself',
    'context inspect': 'the loopback test fixture\'s evidence, not recorded usage',
    'alert': 'settings only',
    'handoff': 'writes a file of git facts, no usage figure',
    'statusline': 'one short status line; it marks unknown (`?`) and stale (`~`) itself',
    'hook': 'starts an ingest and prints nothing to read',
    'dashboard': 'serves the page; its routes are listed below',
    'mcp': 'serves the tools; they are listed below',
    'demo': 'writes synthetic data',
    'record': 'counts of what was written',
    'ingest otlp': 'counts of what was written', 'ingest claude-code': 'counts of what was written',
    'ingest codex': 'counts of what was written', 'ingest opencode': 'counts of what was written',
    'otlp-receiver': 'writes; prints no report',
    'outcome record': 'writes an outcome', 'outcome run': 'runs a command and writes its outcome',
    'outcome set-profile': 'changes stored outcomes, no figure',
    'experiment start': 'writes a record, no figure', 'experiment decide': 'sets a date, no figure', 'experiment link': 'writes a record, no figure',
    'experiment list': 'the recorded experiments, no figure',
    'experiment stop': 'ends a record; beside a verdict recorded against a finding it does add the line',
    'task define': 'writes a definition', 'task bind': 'writes a binding', 'task unbind': 'withdraws a binding',
    'eval run': 'a new run\'s pass count, from its own checks', 'eval list': 'recorded runs and pass counts',
    'eval compare': 'compares two stored manifests, which record their own missing evidence per attempt',
    'compress-experiment plan': 'a schedule, nothing measured', 'compress-experiment run': 'progress of the runs',
    'compress-experiment report': 'reads stored run manifests, which record their own missing evidence per attempt',
    'compress-experiment list': 'recorded experiments',
    'pilot-check': 'is itself a check of what the ledger holds against the sessions',
}
ALIASES = {'optimize'}

SDK_CARRIES = {'home_health', 'measurement_health',  # data about the data
               'history'}
SDK_OTHER = {'update_history', 'record', 'record_many', 'track', 'define_task', 'bind_task', 'record_outcome', 'set_outcome_profile'}  # write, never read a figure
# the rest is what the importers are built from: it reads an agent's own files and ledger bookkeeping, never a figure
SDK_HELPERS = {'setup_key', 'setup_hash', 'setup_word', 'validate', 'ledger_path', 'request_hash', 'ingest_files', 'record_files', 'file_state', 'file_meta', 'full_text',
               'folder_id', 'last_read', 'read_then', 'checkpoint_path', 'file_key', 'file_mark', 'load_checkpoint', 'save_checkpoint', 'settle_study'}
# every route is a part of one of three pages, each of which shows /trust above all of them
PAGE_ROUTES = {'overview', 'models', 'sessions', 'trend', 'anomalies', 'tools', 'waste', 'optimise', 'recommendations',
               'context', 'windows', 'composition'}


def commands(parser=None, path=()):
    parser = parser or build_parser()
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if path and (not subs or not subs[0].required):
        yield ' '.join(path)
    for action in subs:
        for name, child in action.choices.items():
            if name not in ALIASES:
                yield from commands(child, (*path, name))


def test_every_command_is_listed():
    found = set(commands())
    assert not found - set(REPORTS) - set(NOT_REPORTS), 'new command: give it the data line, or say here why not'
    assert not (set(REPORTS) | set(NOT_REPORTS)) - found
    assert not set(REPORTS) & set(NOT_REPORTS) and all(NOT_REPORTS.values())


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A home with one gap: two calls of one agent, one of which did not report its usage."""
    home, now = tmp_path / 'home', time.time()
    for var in ('HERMES_HOME', 'TOKENSCOPE_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR'):
        monkeypatch.setenv(var, str(tmp_path / 'empty'))
    call = dict(agent='bot', session_id='s', model='m-1', outcome='success', started_at=now - 60, ended_at=now - 59)
    written, rejected = sdk.record_many([
        dict(call, event_id='a', input_tokens=10, output_tokens=5, cached_input_tokens=0, cache_write_tokens=0),
        dict(call, event_id='b', task_id='job')], home)
    assert (written, rejected) == (2, [])
    fill = dict(home=home, out=tmp_path / 'none', policy=tmp_path / 'policy.json', mult='{"m-2":1}', results=tmp_path / 'results.jsonl')
    fill['results'].write_text(json.dumps(dict(id='job', passed=True)) + '\n', encoding='utf-8')
    fill['policy'].write_text(json.dumps(dict(rules=[dict(when=dict(model='m-1'), route_to='m-2')])), encoding='utf-8')
    main(['task', 'define', 'job', '--home', str(home)])
    return fill


def argv(name, world):
    words = name.split()
    args = [w.format(**{k: str(v).replace(' ', '\0') for k, v in world.items()}).replace('\0', ' ')
            for w in REPORTS[name].split()]
    if name in DB:
        words = ['--db', str(sdk.ledger_path(world['home'], 'bot')), *words]
    return words + args


@pytest.mark.parametrize('name', REPORTS)
def test_report_carries_the_data_line(name, world, capsys, monkeypatch, tmp_path):
    if name.startswith('experiment'):
        from tokenscope import experiment

        monkeypatch.setattr(experiment, 'STORE', tmp_path / 'experiments.json')
        monkeypatch.setenv('TOKENSCOPE_HOME', str(world['home']))
        assert main(['experiment', 'start', 'trial', '--lever', 'x', '--from', '2020-01-01', '--profile', 'agent:bot']) == 0
    capsys.readouterr()
    command = argv(name, world)
    main(command)
    out, err = capsys.readouterr()
    if name == 'health':
        assert GAP in out
    elif name == 'report':
        assert GAP in out and health.HEADLINES['partial'] in out
    elif name in ('stats', 'diagnose', 'share'):  # JSON only
        assert json.loads(out)['data_trust']['unknown_usage_calls'] == 1
    elif name == 'task inspect':
        assert GAP in err and json.loads(out)['requests']
    elif name in ('export', 'task export'):
        assert GAP in err and 'DATA' not in out
    else:
        assert 'DATA PARTIAL: ' in out and GAP in out, out + err  # a young record is a second reason


def has_json(name):
    parser = build_parser()
    for word in name.split():  # walk to the command's own parser
        action = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
        parser = action.choices[word] if action else parser
    return any('--json' in a.option_strings for a in parser._actions)


@pytest.mark.parametrize('name', sorted(n for n in REPORTS if n not in AS_JSON and has_json(n)))  # the others: the test above
def test_report_json_carries_data_trust(name, world, capsys, monkeypatch, tmp_path):
    args = argv(name, world)
    if name.startswith('experiment'):
        from tokenscope import experiment

        monkeypatch.setattr(experiment, 'STORE', tmp_path / 'experiments.json')
        monkeypatch.setenv('TOKENSCOPE_HOME', str(world['home']))
        main(['experiment', 'start', 'trial', '--lever', 'x', '--from', '2020-01-01', '--profile', 'agent:bot'])
    capsys.readouterr()
    main([*args, '--json'])
    out = capsys.readouterr().out
    found = json.loads(out)['data_trust']
    assert found['state'] == 'partial' and found['unknown_usage_calls'] == 1


def test_export_keeps_the_line_out_of_the_data(world, capsys):
    main(argv('export', world))
    out, err = capsys.readouterr()
    assert [json.loads(line) for line in out.splitlines()] and GAP in err


def test_a_ledger_in_an_unusual_place_is_said_to_be_unchecked(world, capsys, tmp_path):
    copy = tmp_path / 'copy.sqlite3'
    copy.write_bytes(sdk.ledger_path(world['home'], 'bot').read_bytes())
    main(['--db', str(copy), 'stats'])
    assert json.loads(capsys.readouterr().out)['data_trust'] is None
    main(['--db', str(copy), 'task', 'export', 'job'])
    assert 'DATA UNKNOWN' in capsys.readouterr().err


@pytest.mark.parametrize('name', sorted(mcpserver.RUN))
def test_every_mcp_tool_carries_it(name, world):
    out = mcpserver.call_tool(world['home'], name, {})
    text = out['content'][0]['text']
    assert text.startswith('DATA PARTIAL: ') and GAP in text
    assert out['structuredContent']['data_trust']['unknown_usage_calls'] == 1


def test_the_mcp_data_line_names_no_hermes_profile(tmp_path):
    ledger = tmp_path / 'profiles' / 'private-name' / 'tokenscope'
    ledger.mkdir(parents=True)
    (ledger / 'ledger.sqlite3').write_text('not a database', encoding='utf-8')
    out = mcpserver.call_tool(tmp_path, 'usage_summary', {})
    found = out['structuredContent']['data_trust']
    assert found['state'] == 'unreadable' and found['unreadable_ledgers'] == ['hermes']
    assert 'private-name' not in json.dumps(found) + out['content'][0]['text']


PRIVATE = 'private-name'
STATES = {
    'healthy': (),
    'unreadable': None,
    'newer version': ('PRAGMA user_version = 999',),
    'holds part of the window': ('DELETE FROM requests WHERE started_at < {now} - 86400',),
    'undated calls': ('UPDATE requests SET started_at = 9e999 WHERE rowid % 2 = 0',),
}


@pytest.mark.parametrize('state', STATES)
def test_no_mcp_result_names_a_hermes_profile(tmp_path, state):
    """The whole result of every tool, with every argument, not only the fields that are known to hold a ledger name."""
    home, now = tmp_path / 'demo', time.time()
    assert main(['demo', '--out', str(home)]) == 0
    (home / 'profiles' / 'coder').rename(home / 'profiles' / PRIVATE)
    ledger = home / 'profiles' / PRIVATE / 'tokenscope' / 'ledger.sqlite3'
    if STATES[state] is None:
        ledger.write_bytes(b'not a database')
    else:
        with closing(sqlite3.connect(ledger)) as db, db:
            for statement in STATES[state]:
                db.execute(statement.format(now=now))
    for tool, spec in mcpserver.BY_NAME.items():
        props = spec['inputSchema']['properties']
        ids = ['latest', *(s['session'] for s in mcpserver.call_tool(home, 'expensive_sessions', dict(days=30), now)['structuredContent']['sessions'])]
        choices = [p.get('enum') or ('pattern' in p and ids) or sorted({p['minimum'], p['default'], p['maximum']}) for p in props.values()]
        for values in itertools.product(*choices):
            args = dict(zip(props, values))
            out = mcpserver.call_tool(home, tool, args, now)
            assert not out['isError'] and PRIVATE not in json.dumps(out), (tool, args, out)


def test_dashboard_routes_are_listed_and_the_pages_show_the_check(world):
    assert set(webdash.ROUTES) == PAGE_ROUTES | {'trust', 'health'}
    service = webdash.Service(world['home'])
    try:
        status, got = service.handle('trust', {})
        assert status == 200 and got['data_trust']['unknown_usage_calls'] == 1 and got['headline'] and got['todo']
        status, got = service.handle('health', {})
        text = json.dumps(got['sections'])
        for shown in ('recorded calls lately', 'last successful ingestion', 'missing counters', 'dropped:',
                      'Possible double counting', 'contradictory cache rows', 'recorded calls: first',
                      'What can be analysed', 'efficiency conclusion', 'agent:bot'):
            assert shown in text
        assert 'score' not in text
    finally:
        service.close()
    for name in ('tokenscope/web/app.js', 'dashboard/dist/index.js', 'desktop/plugin.js'):
        source = (webdash.WEB.parents[1] / name).read_text(encoding='utf-8')
        assert 'trust' in source and 'data_trust' in source and 'found.reasons' in source, name


def test_sdk_functions_are_listed():
    public = {n for n, v in vars(sdk).items() if not n.startswith('_') and callable(v) and not isinstance(v, type)
              and getattr(v, '__module__', '').startswith('tokenscope')}
    mine = {n for n in public if getattr(sdk, n).__module__ == 'tokenscope.sdk'} | {'measurement_health'}
    assert mine == SDK_CARRIES | SDK_OTHER | SDK_HELPERS


def test_weekly_digest_carries_it(world, tmp_path, capsys):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location('digest', Path(__file__).parents[1] / 'scripts/tokenscope_digest.py')
    digest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(digest)
    assert digest.main(['--home', str(world['home']), '--out', str(tmp_path / 'digests')]) == 0
    text = next((tmp_path / 'digests').glob('*.md')).read_text(encoding='utf-8')
    assert 'DATA PARTIAL: ' in text and GAP in text


def test_the_hermes_tab_opens_nothing_outside_its_profiles(tmp_path, monkeypatch):
    from tokenscope import core, dashboard_data, outcomes, source_overlap

    for name in ('profiles/mine', 'profiles/theirs'):
        directory = tmp_path / name / 'tokenscope'
        directory.mkdir(parents=True)
        (directory / 'ledger.sqlite3').write_text('not a database', encoding='utf-8')

    def refuse(*a, **k):
        raise AssertionError('read what is shared between profiles')

    monkeypatch.setattr(source_overlap, 'cross_ledger_overlap', refuse)
    monkeypatch.setattr(outcomes, 'load_store', refuse)
    opened, real = [], core.reader
    monkeypatch.setattr(core, 'reader', lambda path, *a, **k: opened.append(str(path)) or real(path, *a, **k))
    got = (dashboard_data.data_trust(tmp_path, ['mine']), dashboard_data.data_health(tmp_path, ['mine'], shared=False))
    assert 'mine' in json.dumps(got) and 'theirs' not in json.dumps(got)
    assert opened and not [p for p in opened if 'theirs' in p]


def test_an_unreadable_ledger_reaches_the_standalone_dashboard(tmp_path):
    (tmp_path / 'tokenscope').mkdir()
    (tmp_path / 'tokenscope' / 'ledger.sqlite3').write_text('not a database', encoding='utf-8')
    service = webdash.Service(tmp_path)
    try:
        status, got = service.handle('trust', {})
        assert status == 200 and got['status'] == 'ok' and got['data_trust']['state'] == 'unreadable'
    finally:
        service.close()


def test_a_window_longer_than_what_is_stored_is_said_on_these_surfaces_too(tmp_path, capsys):
    now = time.time()
    profile = tmp_path / 'profiles' / 'private-name'
    call = dict(agent='bot', event_id='a', session_id='s', model='m', outcome='success', started_at=now - 3600,
                ended_at=now - 3599, input_tokens=1, output_tokens=1, cached_input_tokens=0, cache_write_tokens=0)
    sdk.record_many([call], tmp_path)
    (profile / 'tokenscope').mkdir(parents=True)
    (profile / 'tokenscope' / 'ledger.sqlite3').write_bytes(sdk.ledger_path(tmp_path, 'bot').read_bytes())
    sdk.ledger_path(tmp_path, 'bot').unlink()

    out = mcpserver.call_tool(tmp_path, 'usage_summary', {})
    found = out['structuredContent']['data_trust']
    assert list(found['stored_from']) == ['hermes'] and '(hermes)' in out['content'][0]['text']
    assert 'private-name' not in json.dumps(found) + out['content'][0]['text']
    main(['share', '--home', str(tmp_path), '--claude-dir', str(tmp_path / 'none')])
    shared = capsys.readouterr().out
    assert json.loads(shared)['data_trust']['stored_from'] == 1 and 'private-name' not in shared
    service = webdash.Service(tmp_path)
    try:
        got = service.handle('trust', {})[1]
        assert got['data_trust']['stored_from'] and any('shorter period' in x for x in got['todo'])
    finally:
        service.close()
    main(['history', '--home', str(tmp_path), '--json'])
    assert json.loads(capsys.readouterr().out)['data_trust']['stored_from'] == {}


def test_a_hermes_profile_whose_name_begins_like_another_is_not_named_over_mcp(tmp_path):
    call = dict(agent='bot', event_id='a', session_id='s', model='m', outcome='success', started_at=time.time() - 3600,
                input_tokens=1, output_tokens=1)
    sdk.record_many([call], tmp_path)
    for name in ('work', 'work-secretclient'):
        (tmp_path / 'profiles' / name / 'tokenscope').mkdir(parents=True)
        (tmp_path / 'profiles' / name / 'tokenscope' / 'ledger.sqlite3').write_bytes(sdk.ledger_path(tmp_path, 'bot').read_bytes())
    out = mcpserver.call_tool(tmp_path, 'usage_summary', {})
    assert out['content'][0]['text'].count('(hermes)') >= 2 and '(bot)' in out['content'][0]['text']
    assert 'secretclient' not in json.dumps(out)


def test_sdk_history_carries_it(world):
    assert sdk.history(world['home'])['data_trust']['unknown_usage_calls'] == 1
