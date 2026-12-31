"""Context status is the same for every agent (#199): the latest main session, its prompt size and when it was read; a
subagent's call is never the chat's; an old reading is never a warning."""
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from tokenscope import claudecode, core, dashboard_data as dd, gate, mcpserver, sdk, sources
from tokenscope.cli import main

NOW = time.time()
CHAT, KID = 'chat-1111', 'kid-2222'
MAIN, SUB = 155_000, 9_000  # the chat's latest call, and a later one of its subagent


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')


def hermes(tmp_path, home, at):
    ledger = home / 'tokenscope' / 'ledger.sqlite3'
    for n, (sid, size, t) in enumerate([(CHAT, MAIN, at), (KID, SUB, at + 30)]):
        assert core.record(ledger, 'post_api_request', dict(
            api_request_id=f'r{n}', session_id=sid, started_at=t, ended_at=t + 1, provider='p', model='m',
            usage=dict(input_tokens=size, output_tokens=1, cache_read_tokens=0, cache_write_tokens=0, prompt_tokens=size)))
    with closing(sqlite3.connect(home / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id TEXT, source TEXT, model_config TEXT)')
        db.executemany('INSERT INTO sessions VALUES (?, ?, ?)', [
            (CHAT, 'cli', None), (KID, 'subagent', json.dumps({'_delegate_from': CHAT}))])
    return 'default'


def claude(tmp_path, home, at):
    def line(n, size, t, **extra):
        return dict(type='assistant', sessionId=CHAT, requestId=f'req{n}', timestamp=iso(t), **extra,
                    message=dict(id=f'msg{n}', model='m', usage=dict(input_tokens=size, output_tokens=1,
                                                                     cache_read_input_tokens=0, cache_creation_input_tokens=0)))

    root = tmp_path / 'claude' / 'projects' / 'proj'
    lines(root / f'{CHAT}.jsonl', [line(0, MAIN, at)])
    lines(root / CHAT / 'subagents' / 'agent-a.jsonl', [line(1, SUB, at + 30, isSidechain=True)])
    claudecode.ingest(tmp_path / 'claude' / 'projects', home, now=NOW + 3600)
    return 'agent:claude-code'


def codex(tmp_path, home, at):
    for sid, size, t, source in [(CHAT, MAIN, at, 'cli'), (KID, SUB, at + 30, {'subagent': {'thread_spawn': {'parent_thread_id': CHAT}}})]:
        lines(tmp_path / 'codex' / 'sessions' / f'rollout-2026-{sid}.jsonl', [
            dict(type='session_meta', payload=dict(id=sid, source=source)),
            dict(type='turn_context', payload=dict(model='m', turn_id='t')),
            dict(type='event_msg', timestamp=iso(t), payload=dict(type='token_count', info=dict(total_token_usage=dict(total_tokens=size))))])
        record(home, 'codex', sid, size, t)
    return 'agent:codex'


def opencode(tmp_path, home, at):
    data = tmp_path / 'opencode'
    data.mkdir()
    with closing(sqlite3.connect(data / 'opencode.db')) as db, db:
        db.execute('CREATE TABLE session (id TEXT, directory TEXT, parent_id TEXT)')
        db.executemany('INSERT INTO session VALUES (?, ?, ?)', [(CHAT, '/w', None), (KID, '/w', CHAT)])
    record(home, 'opencode', CHAT, MAIN, at)
    record(home, 'opencode', KID, SUB, at + 30)
    return 'agent:opencode'


def record(home, agent, sid, size, t, event_id=None):
    assert sdk.record(dict(agent=agent, event_id=event_id or f'{sid}-{t}', outcome='success', started_at=t, session_id=sid,
                           model='m', input_tokens=size), home)


AGENTS = [hermes, claude, codex, opencode]


@pytest.fixture
def where(tmp_path, monkeypatch):
    for name, folder in (('CLAUDE_CONFIG_DIR', 'claude'), ('CODEX_HOME', 'codex'), ('OPENCODE_DATA_DIR', 'opencode')):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setattr(time, 'time', lambda: NOW)  # the CLI reads the clock itself: an age must not depend on how fast tests run
    return tmp_path, tmp_path / 'home'


def cli(home, capsys, *flags):
    assert main(['context', '--home', str(home), *flags]) == 0
    return capsys.readouterr().out


@pytest.mark.parametrize('agent', AGENTS)
def test_every_agent_shows_its_main_chat(where, capsys, agent):
    tmp_path, home = where
    profile = agent(tmp_path, home, NOW - 120)
    page = dd.context(home, now=NOW)
    chat, = page['chats']
    assert (chat['profile'], chat['context_tokens'], chat['session']) == (profile, MAIN, sources.sid8(CHAT))
    assert chat['status'] == 'handoff now' and page['attention'] == chat and chat['measured_at']
    said = json.loads(cli(home, capsys, '--json'))
    assert (said['context_tokens'], said['session'], said['status']) == (MAIN, chat['session'], chat['status'])
    text = cli(home, capsys)
    assert '155,000 / 160,000' in text and '2 min ago' in text and "the model's is not known" in text
    mcp = mcpserver.context_waste(home, dict(agent='all', days=1), NOW)[1]['context']
    assert (mcp['context_tokens'], mcp['status']) == (MAIN, 'handoff now') and mcp['chats'][0]['session'] == chat['session']


@pytest.mark.parametrize('agent', AGENTS)
def test_an_old_reading_is_shown_as_old_and_never_warns(where, capsys, agent):
    tmp_path, home = where
    agent(tmp_path, home, NOW - 8 * 3600)
    page = dd.context(home, now=NOW)
    assert page['chats'][0]['status'] == 'idle' and page['attention'] is None
    assert dd.context_rec(home, now=NOW) is None
    text = cli(home, capsys)
    assert 'idle, old reading' in text and '8 h ago' in text and 'handoff' not in text


@pytest.mark.parametrize('agent', ['bot', 'claude-code', 'codex', 'opencode'])
def test_a_context_that_cannot_be_told_is_said_not_guessed(where, capsys, agent):
    """SDK and OTLP events, and agent ledgers whose own session records are gone."""
    _, home = where
    record(home, agent, CHAT, MAIN, NOW - 60)
    page = dd.context(home, now=NOW)
    assert page['chats'] == [] and page['status'] == 'unknown' and page['attention'] is None
    lost, = page['unread']
    assert lost['profile'] == f'agent:{agent}' and 'context_tokens' not in lost
    assert lost['reason'] == sources.SDK_CONTEXT if agent == 'bot' else 'subagent' in lost['reason']
    text = cli(home, capsys)
    assert 'context: unknown' in text and f'agent:{agent}' in text and '155,000' not in text


def test_the_model_size_is_used_where_recorded_and_named(where):
    tmp_path, home = where
    codex(tmp_path, home, NOW - 60)
    rollout = tmp_path / 'codex' / 'sessions' / f'rollout-2026-{CHAT}.jsonl'
    with rollout.open('a', encoding='utf-8') as f:
        f.write(json.dumps(dict(type='event_msg', payload=dict(type='token_count', info=dict(model_context_window=400_000)))) + '\n')
    chat, = dd.context(home, now=NOW)['chats']
    assert (chat['cap'], chat['cap_source'], chat['status']) == (400_000, 'recorded', 'ok')
    assert (chat['handoff_soon'], chat['handoff_now']) == (300_000, 375_000)  # the default 120K and 150K of 160K
    (home / 'tokenscope').mkdir(exist_ok=True)
    (home / 'tokenscope' / 'limits.json').write_text(json.dumps(dict(context_windows={'m': 200_000})), encoding='utf-8')
    chat, = dd.context(home, now=NOW)['chats']
    assert (chat['cap'], chat['cap_source'], chat['status']) == (200_000, 'model', 'handoff soon')


def test_every_agent_and_the_hermes_meter_keep_their_own_numbers(where):
    tmp_path, home = where
    for n, agent in enumerate(AGENTS):
        agent(tmp_path, home, NOW - 600 + n)
    (home / 'tokenscope' / 'limits.json').write_text(json.dumps(dict(context_windows={'m': 1_000_000})), encoding='utf-8')
    chats = dd.context(home, now=NOW)['chats']
    assert [c['profile'] for c in chats] == ['default', 'agent:opencode', 'agent:codex', 'agent:claude-code']
    assert chats[0]['cap'] == 160_000 and {c['cap'] for c in chats[1:]} == {1_000_000}


def test_a_call_that_names_no_session_is_said_too(where):
    _, home = where
    assert sdk.record(dict(agent='bot', event_id='e', outcome='success', started_at=NOW - 60, input_tokens=MAIN), home)
    assert [u['reason'] for u in dd.context(home, now=NOW)['unread']] == [sources.SDK_CONTEXT]


POLL = '''
const painted = [], scrolled = [], asked = [];
let answer = { status: 'ok', chats: [{ context_tokens: 1, age_s: 10 }] }, top = 100, ctxShown = null;
const details = { open: true }, summary = { focus() { painted.push('focus'); } };
const sec = { hasAttribute: () => false, contains: (n) => n === summary, querySelector: (s) => (s === 'details' ? details : summary) };
const below = { getBoundingClientRect: () => ({ top }), contains: () => false };
const SECTIONS = { ctx: sec }, state = { ctl: { signal: { aborted: false } } };
const document = { hidden: false, activeElement: summary, querySelectorAll: () => [below] };
const window = { innerHeight: 800, getSelection: () => null, scrollBy: (x, y) => scrolled.push(y) };
const api = async (route) => { asked.push(route); return answer; };
function renderCtx(ctx) { ctxShown = ctxKey(ctx); painted.push('paint'); details.open = false; top += 40; }
(async () => {
  await pollContext();                                    // first answer: painted
  answer = { status: 'ok', chats: [{ context_tokens: 1, age_s: 20 }] };
  await pollContext();                                    // reads the same: left alone
  answer = { status: 'ok', chats: [{ context_tokens: 2, age_s: 20 }] };
  document.hidden = true; await pollContext();            // hidden tab: not even asked
  document.hidden = false; await pollContext();
  answer = { status: 'error' }; await pollContext();      // a failed poll keeps what is shown
  process.stdout.write(JSON.stringify({ painted, scrolled, asked: asked.length, open: details.open }));
})();
'''


def test_an_open_page_updates_by_itself_without_moving_the_reader():
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    js = (Path(__file__).resolve().parents[1] / 'tokenscope' / 'web' / 'app.js').read_text(encoding='utf-8')
    parts = [re.search(pattern, js, re.S | re.M).group(0)
             for pattern in (r'^const ago = .*?$', r'^const ctxKey = .*?$', r'^function steady\(.*?^}\n', r'^async function pollContext\(.*?^}\n')]
    run = subprocess.run([node, '-e', '\n'.join(parts) + POLL], capture_output=True, encoding='utf-8', check=True, timeout=30)
    out = json.loads(run.stdout)
    assert out == dict(painted=['paint', 'focus', 'paint', 'focus'], scrolled=[40, 40], asked=4, open=True)
    assert 'setInterval(pollContext' in js and "addEventListener('visibilitychange', pollContext)" in js


def context_rule(home, limit=90, **kw):
    (rule,) = gate.evaluate(home, None, dict(max_context_pct=limit), NOW, **kw)
    return rule


@pytest.mark.parametrize('agent', AGENTS)
def test_check_judges_the_reading_context_gives(where, capsys, agent):
    tmp_path, home = where
    profile = agent(tmp_path, home, NOW - 120)  # the chat at 97%, then a subagent at 6%
    breach = context_rule(home)
    assert (breach['status'], breach['observed']) == ('breach', 97)  # the subagent's call does not satisfy it
    assert f'profile {profile}, session {sources.sid8(CHAT)}' in breach['reason']
    assert context_rule(home, 100)['status'] == 'ok'
    assert main(['check', '--home', str(home), '--max-context-pct', '90', '--strict']) == 1
    old = context_rule(home, 100, context_max_age_h=0.001)
    assert old['status'] == 'unknown' and 'older than' in old['reason']


@pytest.mark.parametrize('tokens, status, observed', [(128_600, 'breach', 80.38), (128_001, 'breach', 80.01), (128_000, 'ok', 80), (127_999, 'ok', 80)])
def test_check_compares_the_exact_share_with_the_limit(where, monkeypatch, tokens, status, observed):
    tmp_path, home = where
    monkeypatch.setattr(gate.summary, 'context_chats', lambda *a, **k: [dict(
        age_s=60, context_tokens=tokens, cap=160_000, pct=round(100 * tokens / 160_000), profile='p', session='s')])
    rule = context_rule(home, 80)
    assert (rule['status'], rule['observed']) == (status, observed)


@pytest.mark.parametrize('agent', AGENTS)
def test_check_never_passes_an_old_reading(where, capsys, agent):
    tmp_path, home = where
    agent(tmp_path, home, NOW - 8 * 3600)
    assert context_rule(home, 100)['status'] == 'unknown'
    assert main(['check', '--home', str(home), '--max-context-pct', '100', '--strict']) == 4


def test_a_damaged_transcript_is_an_unread_chat_and_not_a_subagents(where, capsys):
    tmp_path, home = where
    claude(tmp_path, home, NOW - 600)
    (tmp_path / 'claude' / 'projects' / 'proj' / f'{CHAT}.jsonl').write_bytes(b'\0 damaged \xff' * 99)
    assert main(['context', '--home', str(home)]) == 0
    assert 'no main chat call to read' in (out := capsys.readouterr().out) and "no call could be read from the session's transcript" in out
    rule = context_rule(home, 100)
    assert rule['status'] == 'unknown' and 'agent:claude-code' in rule['reason']


def test_a_subagent_cannot_trip_check(where, monkeypatch):
    tmp_path, home = where
    monkeypatch.setattr(sys.modules[__name__], 'MAIN', 16_000)
    monkeypatch.setattr(sys.modules[__name__], 'SUB', 159_000)
    for n, agent in enumerate(AGENTS):
        agent(tmp_path, home, NOW - 600 + n)
    rule = context_rule(home, 50)
    assert (rule['status'], rule['observed']) == ('ok', 10)


def test_check_judges_the_fullest_chat_and_is_not_ok_beside_an_unread_one(where):
    tmp_path, home = where
    codex(tmp_path, home, NOW - 300)  # 97%, older
    record(home, 'opencode', CHAT, 1_000, NOW - 30)
    rule = context_rule(home, 100)  # opencode has no session record here
    assert rule['status'] == 'unknown' and rule['observed'] == 97 and 'agent:opencode' in rule['reason']
    assert context_rule(home, 90)['status'] == 'breach'


def test_a_missing_transcript_is_not_searched_for_on_every_poll(where, monkeypatch):
    tmp_path, home = where
    record(home, 'claude-code', CHAT, MAIN, NOW - 60, event_id='cc-1')
    listed, walk, clock = [], claudecode.transcripts, [1000.0]
    monkeypatch.setattr(claudecode, 'transcripts', lambda *a: listed.append(1) or walk(*a))
    monkeypatch.setattr(claudecode.time, 'monotonic', lambda: clock[0])
    for _ in range(3):
        assert dd.context(home, now=NOW)['chats'] == []
    assert len(listed) == 1
    lines(tmp_path / 'claude' / 'projects' / 'proj' / f'{CHAT}.jsonl', [])  # it appears later
    clock[0] += claudecode.GONE_S + 1
    assert claudecode.main_calls(claudecode.default_dir(), CHAT) == set()
