"""The standalone page itself: tokenscope/web/app.js runs under Node on what the server really answers, for homes that are
hard to show. tests/dashboard_dom.js stands in for the browser; how the page looks is not tested here (DESIGN.md)."""
import copy
import json
import re
import runpy
import shutil
import subprocess
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tokenscope import dashboard_data, demo, sdk, webdash

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'tokenscope' / 'web'
DAY = 86400
VOID = {'meta', 'link', 'input', 'br', 'path'}
LONG = 'nightly-dependency-upgrade-robot-eu-west'  # 40 characters
STEPS = ['scroll', 'open', 'use', 'refresh', 'scroll', 'menu']
SECTIONS = ('sec-head', 'sec-ctx', 'sec-trend', 'sec-look', 'sec-context', 'sec-sessions', 'sec-change', 'sec-usage')


class Tree(HTMLParser):
    def __init__(self):
        super().__init__()
        self.at = [['#root', {}, []]]

    def handle_starttag(self, tag, attrs):
        node = [tag, {k: v or '' for k, v in attrs}, []]
        self.at[-1][2].append(node)
        if tag not in VOID:
            self.at.append(node)

    def handle_endtag(self, tag):
        if tag not in VOID:
            assert self.at.pop()[0] == tag

    def handle_data(self, data):
        self.at[-1][2].append(data)


@pytest.fixture(autouse=True)
def no_real_agent_files(tmp_path, monkeypatch):
    for var in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR', 'HERMES_HOME'):
        monkeypatch.setenv(var, str(tmp_path / 'none'))


_answers = {}


def answers(home, days):
    """What the server answers for this home. Most tests change something in the same answers, so they are computed again only when a file of
    the home changed, or after 30 s: they hold ages."""
    def files():
        return sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in Path(home).rglob('*') if p.is_file())
    key = str(home), days
    if key not in _answers or time.monotonic() - _answers[key][0] > 30 or _answers[key][1] != files():
        began, payloads = time.monotonic(), runpy.run_path(str(ROOT / 'scripts' / 'preview_dashboard.py'))['payloads'](home, days)
        _answers[key] = began, files(), payloads
    return copy.deepcopy(_answers[key][2])


def show(home, days, steps=STEPS, change=None, width=900, query=''):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    payloads = answers(home, days)
    if change:
        change(payloads)
    tree = Tree()
    tree.feed((WEB / 'index.html').read_text(encoding='utf-8'))
    given = dict(tree=tree.at[0], script=(WEB / 'app.js').read_text(encoding='utf-8'), payloads=payloads, width=width,
                 query=f'?token=secret&days={days}{query}', steps=steps)
    run = subprocess.run([node, str(ROOT / 'tests' / 'dashboard_dom.js')], input=json.dumps(given), capture_output=True,
                         encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout)
    assert out['errors'] == []
    for step, texts in out['texts'].items():
        for name, text in texts.items():
            assert not re.search(r'undefined|NaN|\[object|\bnull\b|Infinity', text), (step, name, text[:900])
    return out


def event(agent, n, age, session='s', size=20_000, **more):
    at = time.time() - age
    return dict(dict(agent=agent, event_id=f'{agent}-{session}-{n}', session_id=session, model='model-1', outcome='success',
                     started_at=at, ended_at=at + 1, input_tokens=size, output_tokens=200, cached_input_tokens=size - 1000,
                     cache_write_tokens=900), **more)


def home_of(tmp_path, events):
    written, rejected = sdk.record_many(events, tmp_path)
    assert written == len(events) and not rejected
    return tmp_path


def complete(out, step='menu'):
    """Every section was drawn and none of them failed."""
    texts = out['texts'][step]
    assert texts['busy'] == ''
    for name in SECTIONS:
        assert texts[name].strip() and 'could not be loaded' not in texts[name] and 'unexpected data shape' not in texts[name], name
    return texts


@pytest.fixture(scope='module')
def demo_home(tmp_path_factory):
    home = tmp_path_factory.mktemp('page') / 'demo'
    assert demo.run(type('A', (), dict(out=str(home), seed=7, days=16, anchor='now', now=None, force=False))()) in (0, None)
    return home


@pytest.mark.parametrize('days, width', [(1, 300), (14, 900), (90, 300)])
def test_every_section_and_control_works_on_demo_data(demo_home, days, width):
    out = show(demo_home, days, width=width)
    texts = complete(out)
    assert 'tokens in' in texts['sec-head'] and 'Usage by agent' in texts['sec-trend'] and 'Before and after' in texts['sec-change']
    assert out['labelled'] == []  # each menu, and each button without words, has a name
    assert out['url'] == f'?days={days}'  # the token leaves the address bar
    assert all(a['token'] == 'secret' for a in out['asked'])


def test_slow_answers_are_asked_for_only_when_somebody_looks(demo_home):
    out = show(demo_home, 14)
    assert not {'tools', 'health', 'composition', 'waste', 'windows'} & set(out['askedAtStart'])
    assert len(out['askedAtStart']) == len(set(out['askedAtStart']))  # and each of the others once
    assert {'tools', 'health', 'composition'} <= {a['route'] for a in out['asked']}
    assert {a['route'] for a in out['asked']} <= {'sources', 'update', *webdash.ROUTES}
    assert 'Which agents recorded calls lately' in out['texts']['open']['sec-data']
    assert 'The largest prompt, opened' in out['texts']['scroll']['sec-context']


def test_eight_agents_with_long_names(tmp_path):
    agents = [LONG] + [f'{LONG[:36]}-{n:03}' for n in range(7)]
    events = [event(a, n, d * DAY + 90 * n + 60, f's{d}', 30_000 * (i + 1) // 4) for i, a in enumerate(agents) for d in range(5) for n in range(3)]
    out = show(home_of(tmp_path, events), 7)
    texts = complete(out)
    for agent in agents:
        assert agent in texts['sec-trend'] and any(agent in line for line in out['agents'])
    assert '2 more agents' in texts['sec-trend'] and 'the 7 days before are not all recorded' in texts['sec-head']


def test_usage_that_nobody_reported_is_never_a_zero(tmp_path):
    blank = dict(input_tokens=None, output_tokens=None, cached_input_tokens=None, cache_write_tokens=None)
    out = show(home_of(tmp_path, [event('bot', n, d * DAY + 60 + n, f's{d}', **blank) for d in range(4) for n in range(3)]), 7)
    texts = complete(out)
    assert texts['sec-head'].startswith('Tokens not reported') and 'Calls were recorded, but not their usage' in texts['sec-trend']
    assert 'None of them reported usage' in texts['sec-trend'] and 'none with known usage' in texts['sec-sessions']
    assert not re.search(r'\b0 (weighted )?units|\b0 tokens', ' '.join(texts.values()))


def test_partial_days_and_a_day_of_zero_usage(tmp_path):
    zero = dict(input_tokens=0, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0)
    events = [event('bot', n, d * DAY + 60 + n, f's{d}') for d in (0, 3) for n in range(3)] + [event('bot', 1, 5 * DAY, 'z', **zero)]
    events.append(event('bot', 9, 3 * DAY + 40, 's3', input_tokens=None))
    texts = complete(show(home_of(tmp_path, events), 7))
    assert 'at least' in texts['sec-head'] and 'a lower bound: some usage is missing' in texts['sec-trend']
    assert 'not recorded, so unknown' in texts['sec-trend'] and 'This data is partial' in texts['sec-data']


def test_incomplete_calls_count_what_they_did_report(tmp_path):
    """An agent that never reports its cache writes, as some Codex builds: the reports say "at least", from what the calls do
    say. The page said that all reported their usage, then that none did, and that nobody reported what was read from cache."""
    home = home_of(tmp_path, [event('codex', n, d * DAY + 90 * n + 60, f's{d}', cache_write_tokens=None) for d in range(4) for n in range(3)])
    texts = complete(show(home, 7))
    each = 1000 + 19_000 // 10 + 200 * 5  # whatever was written to the cache is at least new input
    models = dashboard_data.models(home, None, 7)
    assert (models['weighted'], models['weighted_bounds'][0]) == (None, 12 * each)
    trend, sessions = texts['sec-trend'], texts['sec-sessions']
    assert 'none with a full usage report' in texts['sec-head'] and 'Calls were recorded, but not their usage' not in trend
    assert f'at least {3 * each / 1000:.0f}K weighted units' in trend and 'None of them reported all of their usage' in trend
    assert '\u2265 47K' in trend and 'No call here reported what it read' not in trend and re.search(r'read\s*23K', trend), trend
    assert '\u2265 12K' in sessions and 'none with known usage' not in sessions
    assert 'at least 47K' in texts['sec-usage'] and 'add nothing' not in texts['sec-usage']


def test_the_day_panel_says_what_was_not_judged_and_why(tmp_path):
    """Today has no baseline entry, so the panel said "Could not be judged." and no more. A day of which only the number of calls was
    judged was "Within the usual range." right under its weighted units."""
    home = home_of(tmp_path, [event('codex', 100 * d + i, d * DAY + 60 + i, session=f's{d}') for d in range(12) for i in range(2)])

    def panel(change=None):
        return show(home, 7, change=change)['texts']['menu']['sec-trend'].split('Against your own baseline')[1]
    assert panel().startswith('Today is judged when it has ended.')

    def moved(got):  # yesterday's entry, under the day the panel shows
        def change(payloads):
            days = payloads['anomalies']['days']
            days[-1].update(day=payloads['trend']['buckets'][-1]['day'], judged=True, metrics=got)
        return change
    usual, unknown = (dict(value=2, baseline_median=2, score=0.1, flagged=False, reason=None),
                      dict(value=None, baseline_median=None, score=None, flagged=False, reason='too uncertain: unknown usage'))
    assert panel(moved(dict(calls=usual))).startswith('Within the usual range.')
    text = panel(moved(dict(weighted_units=unknown, calls=usual)))
    assert text.startswith('Calls within the usual range. Not judged: weighted units (too uncertain: unknown usage).')
    text = panel(moved(dict(weighted_units=unknown, calls=dict(usual, value=40, flagged=True, direction='high'))))
    assert text.startswith('Unusually high calls: 40, usually 2. Not judged: weighted units (too uncertain: unknown usage).')


def test_outcomes_the_page_does_not_read_are_not_said_to_be_missing(demo_home):
    """The demo records 28 outcomes. The page leaves that store out, and said "0 recorded outcomes" and "Record outcomes"."""
    page = ' '.join(complete(show(demo_home, 14)).values())
    assert 'Recorded outcomes are not read here' in page and '`tokenscope outcomes`' not in page
    assert not re.search(r'\b0 (recorded outcomes|verified tasks)|Too few recorded outcomes', page)


def test_two_measures_of_the_same_tool_do_not_share_a_name(demo_home):
    """The parts leave out the call a result first entered in ("Entered once" beside them), the tools and findings count it: 22.0M and
    23.1M of `read_file` were both "sent again"."""
    got = {}
    out = show(demo_home, 14, change=got.update)['texts']['open']
    part = {p['component']: p for s in got['composition']['sources'] for p in s['components']['parts']}['read_file']
    tool = {t['tool']: t for t in got['tools']['tools']}['read_file']
    assert tool['reread_tokens'] == part['est_resent_tokens'] + part['est_tokens']  # every result here was followed by a call
    assert 'Sent again' in out['sec-context'] and 'leaves out the call it first entered in' in out['sec-context']
    assert 'Sent as context (est.)' in str(out) and 'Sent again (est.)' not in str(out)
    assert 'tokens of tool output sent as context' in out['sec-look'] and 'sent again as context' not in out['sec-look']


def test_one_agent_that_records_no_session_files(tmp_path):
    texts = complete(show(home_of(tmp_path, [event('bot', n, 60 + n) for n in range(3)]), 1))
    assert 'SDK agents: not checked' in texts['sec-context'] and 'No context reading' in texts['sec-ctx']
    assert 'at least four full days on record' in texts['sec-change'] and 'Choose one agent' not in texts['sec-change']  # there is only one


def test_calls_that_name_no_session_are_counted_beside_the_sessions(tmp_path):
    texts = complete(show(home_of(tmp_path, [event('bot', n, 60 + n, None if n < 2 else 's') for n in range(5)]), 7))
    assert '2 calls name no session and are not shown here' in texts['sec-sessions']


def test_an_empty_home_says_how_to_begin(tmp_path):
    out = show(tmp_path, 7, steps=[])
    assert 'No usage is recorded yet' in out['texts']['start']['onboarding'] and 'tokenscope init' in out['texts']['start']['onboarding']
    assert out['hidden'] and 'models' not in out['askedAtStart']


def test_a_record_that_cannot_be_read_is_not_an_empty_home(tmp_path):
    (tmp_path / 'tokenscope').mkdir()
    (tmp_path / 'tokenscope' / 'ledger.sqlite3').write_text('not a database', encoding='utf-8')
    text = show(tmp_path, 7, steps=['open', 'open'])['texts']['open']['onboarding']
    assert 'could not be read' in text and 'tokenscope doctor' in text and 'Everything that was checked' in text
    assert 'No usage is recorded' not in text


def test_a_failed_route_costs_its_own_section_only(demo_home):
    def fail(payloads):
        payloads['trend'] = payloads['composition'] = payloads['trust'] = dict(status='error', issues=['TestError'])
    texts = show(demo_home, 14, change=fail)['texts']['menu']
    for name in ('sec-trend', 'sec-change', 'sec-context', 'sec-data'):
        assert 'could not be loaded' in texts[name] and 'Retry' in texts[name], name
    assert 'tokens in' in texts['sec-head'] and 'Session' in texts['sec-sessions'] and texts['busy'] == ''


def test_a_chat_near_its_limit_is_announced(demo_home):
    def fill(payloads):
        chat = payloads['context']['chats'][0]
        chat.update(context_tokens=chat['cap'] - 1000, age_s=60, status='handoff now')
        payloads['context']['attention'] = chat
    texts = complete(show(demo_home, 14, change=fill))
    assert 'needs a hand-off now' in texts['sec-ctx'] and 'fresh chat' in texts['sec-ctx']


def test_the_heading_counts_every_chat_near_its_limit(demo_home):
    def fill(statuses):
        def change(payloads):
            ctx = payloads['context']
            ctx['chats'] = [dict(ctx['chats'][0], profile=f'chat-{i}', age_s=60, status=status) for i, status in enumerate(statuses)]
            ctx['attention'] = ctx['chats'][0]
        return complete(show(demo_home, 14, change=change))['sec-ctx']
    now, soon = 'handoff now', 'handoff soon'
    assert 'chat-0 is close to a hand-off' in fill([soon, 'ok'])
    assert 'chat-0 and chat-1 are close to a hand-off' in fill([soon, soon])
    assert '4 chats are close to a hand-off' in fill([soon] * 4)
    assert 'chat-0 needs a hand-off now, and 2 more are close' in fill([now, soon, soon])
    assert '3 chats need a hand-off now, and 1 more is close' in fill([now] * 3 + [soon])


def test_findings_with_one_advice_are_one_row_that_names_each(demo_home):
    """Two rows said "A tool's output takes up a lot of context" with two sizes, and nothing said which tool."""
    from test_problems import about, payload

    def look(*fs):
        return complete(show(demo_home, 14, change=lambda payloads: payloads['optimise'].update(payload(*fs, days=14))))['sec-look']
    docs, read = about('R01', 'mcp:docs', ['s1', 's2'], value=472_000), about('R01', 'read_file', ['s3'], value=49_000, level='inferred')
    model = about('R05', 'x', ['s9'], model='model-a', action='Record outcomes.', level='inferred')
    model['scope'].pop('tool')
    text = look(model, read, docs)
    assert text.count('takes up a lot of context') == text.count('Output of mcp:docs and read_file') == 1
    advice = docs['recommendation']['action']
    assert text.count(advice) == 1
    first, second = text.index('mcp:docs: up to 472K'), text.index('read_file: up to 49K')
    assert first < text.index('Seen in your data') < second < text.index('Inferred')  # each with its own evidence
    assert 'Same advice as the one before' in text and 'The advice is the same for each. Do not add their sizes.' in text
    assert text.index('Output of') < text.index('model-a carries')  # rows stay in the order of the engine
    text = look(*(about('R01', f'$&{n}', ['s1'], share=0.9 - n / 10) for n in range(5)))  # a name is not a pattern
    assert 'Output of $&0, $&1 and 3 more takes up' in text
    text = look(about('R01', 'a', ['s1']), about('R01', 'b', ['s2'], action='Something else.'),
                about('R03', 'c', ['s3'], profiles=['x', 'o'], action='Another.'))
    assert 'Output of a takes' in text and 'Output of b takes' in text and 'do not add' not in text


def test_a_problem_shows_what_to_do_first_and_then_what_was_found_with_it(demo_home):
    from test_problems import about, payload
    s = ['s1', 's2', 's3', 's4']
    idle = about('R04', 'x', s, qualifier='observed', association='idle', action='Batch related work.')
    fs = [idle, about('R08', 'u', s[:3], action='Open the flagged sessions.'), about('R01', 'docs', s[:2]), about('R02', 'r', s[:1], action='Read once.')]
    text = complete(show(demo_home, 7, change=lambda payloads: payloads['optimise'].update(payload(*fs))))['sec-look']
    at = [text.index(x) for x in ('Batch related work.', 'These findings share sessions, which does not show a shared cause.', 'Open the flagged sessions.',
                                  'Narrow the output', 'Read once.')]
    assert at == sorted(at) and text.count('Shares sessions only') == 3
    for f in fs:
        assert f"tokenscope optimise --explain {f['id']}" in text and f['recommendation']['tradeoffs'][0] in text and f['limitations'][0] in text


def test_a_tie_has_no_winner(tmp_path):
    """Four agents with a quarter each: the first of the list did not use most."""
    def home(name, sizes):
        return home_of(tmp_path / name, [event(a, n, d * DAY + 60 + n, f's{d}', size, model=f'm-{a}') for a, size in sizes.items() for d in range(4) for n in range(2)])
    texts = complete(show(home('level', dict(a=50_000, b=50_000, c=49_000, d=50_000)), 7))
    assert 'usage is split about evenly between 4 agents, and' in texts['sec-trend'] and 'evenly between 4 models' in texts['sec-usage']
    texts = complete(show(home('two', dict(a=50_000, b=51_000)), 7))
    assert 'usage is split about evenly between b and a' in texts['sec-trend'] and 'evenly between m-b and m-a' in texts['sec-usage']
    texts = complete(show(home('one', dict(a=90_000, b=20_000)), 7))
    assert re.search(r'a accounts for \d\d% of the known usage, and', texts['sec-trend']) and re.search(r'm-a accounts for \d\d% of the usage', texts['sec-usage'])


def test_the_day_of_the_first_stored_call_is_said_once(demo_home):
    ids, said = {}, {}
    for case in ('one date', 'none'):
        def change(payloads, case=case):
            ids.update({s['id']: '2026-12-19' for s in payloads['sources']['sources']})
            payloads['optimise']['coverage'].update(retention_limited=True, covered_days=11, requested_days=14)
            payloads['overview']['stored_from'] = ids if case == 'one date' else {}
        said[case] = complete(show(demo_home, 14, change=change))
    assert 'All calls are stored only from 19 Dec, not for all of the last 14 days.' in said['one date']['sec-head']
    assert 'could be looked at' not in said['one date']['sec-look'] and 'About 11 of 14 days could be looked at' in said['none']['sec-look']


def test_names_from_the_data_stay_text(demo_home):
    bad = '<img src=x onerror=alert(1)>'

    def rename(payloads):
        payloads['models']['models'][0]['model'] = payloads['sessions']['sessions'][0]['project'] = bad
        payloads['sources']['sources'][0]['label'] = bad
    out = show(demo_home, 14, ['scroll'], change=rename)
    texts = complete(out, 'scroll')
    assert bad in texts['sec-usage'] and bad in texts['sec-sessions'] and bad in texts['sec-trend'] and 'img' not in out['tags']


def test_a_range_without_calls_names_the_last_one(tmp_path):
    texts = show(home_of(tmp_path, [event('bot', n, 20 * DAY + n) for n in range(3)]), 1)['texts']['start']
    assert texts['sec-head'].startswith('No calls') and 'The last recorded call was on' in texts['sec-head']


def updates(*said, only=False):
    """The answer of /api/sources with these (agent id, state, seconds since the last read or None, note)."""
    def change(payloads):
        have = payloads['sources']
        labels = {s['id']: s['label'] for s in have['sources']}
        have['updates'] = [dict(agent=a, label=labels[a], state=state, note=note, updated_at=None if age is None else time.strftime(
            '%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - age))) for a, state, age, note in said]
        if only:  # no agent that is recorded as it happens
            have['sources'] = [s for s in have['sources'] if s['id'] in {u['agent'] for u in have['updates']}]
    return change


def test_the_page_asks_for_an_update_when_it_opens_and_on_refresh(demo_home):
    out = show(demo_home, 7, steps=['refresh'])
    asked = [(a['route'], a['method'], a['force']) for a in out['asked']]
    assert asked[0] == ('update', 'POST', None) and asked[1][0] == 'sources'  # the ledgers first, then what is in them
    again = asked.index(('update', 'POST', '1'))
    assert again > 1 and asked[again + 1][0] == 'sources' and 'models' in {a[0] for a in asked[again + 2:]}
    assert [a for a in asked if a[1] != 'GET'] == [asked[0], asked[again]]  # nothing else writes


def test_the_bar_is_quiet_when_the_agents_were_brought_up_to_date(tmp_path):
    home = home_of(tmp_path, [event(a, n, 60 + n) for a in ('bot', 'other') for n in range(3)])
    texts = complete(show(home, 7, change=updates(('agent:bot', 'updated', 5, None), ('agent:other', 'current', 1800, None))))
    assert texts['age'] == 'Updated just now' and 'just now' in texts['updates'] and '30 min ago' in texts['updates']
    off = updates(('agent:bot', 'off', 3 * DAY, 'automatic update is off'), ('agent:other', 'off', 9 * DAY, None), only=True)
    assert complete(show(home, 7, change=off))['age'] == 'Updated 3 days ago'  # not the age of the answer
    texts = complete(show(home, 7, change=updates(('agent:bot', 'missing', 9 * DAY, 'its folder was not found'))))
    assert texts['age'] == 'Updated just now' and 'Its folder was not found.' in texts['updates']  # the other is recorded as it happens
    texts = complete(show(home, 7))
    assert texts['age'] == 'Updated just now' and 'recorded as they happen' in texts['updates']


def test_an_agent_that_could_not_be_brought_up_to_date_is_named(tmp_path):
    home = home_of(tmp_path, [event(a, n, 60 + n) for a in ('bot', 'other') for n in range(3)])
    fine, late = ('agent:other', 'current', 5, None), ('agent:bot', 'unlinked', None, 'run `tokenscope ingest bot` once')
    texts = complete(show(home, 7, change=updates(fine, late)))
    assert texts['age'].endswith('bot not up to date') and 'Updated' not in texts['age']
    assert 'time unknown' in texts['updates'] and 'Run tokenscope ingest bot once.' in texts['updates']
    texts = complete(show(home, 7, change=updates(('agent:other', 'busy', 5, 'x'), late)))
    assert texts['age'] == '2 agents not up to date'
    assert complete(show(home, 7, change=updates(fine, ('agent:bot', 'running', 90, 'x'))))['age'] == 'Still reading new files'
    assert complete(show(home, 7, query='&source=agent:other', change=updates(fine, late)))['age'] == 'Updated just now'  # not in scope


@pytest.mark.docs
def test_the_colours_of_the_page_are_the_ones_in_the_standard():
    m = runpy.run_path(str(ROOT / 'scripts' / 'design_tokens.py'))
    table = m['tokens'](m['DESIGN'].read_text(encoding='utf-8'))
    light, dark = re.findall(r':root \{(.*?)\}', (WEB / 'app.css').read_text(encoding='utf-8'), re.S)
    for theme, block in enumerate((light, dark)):
        have = dict(re.findall(r'(--[\w-]+): (#[0-9a-f]{6})', block))
        assert {k: v[theme].lower() for k, v in table.items()} == {k: have.get(k) for k in table}


def test_rebuilds_of_an_agent_that_never_reports_writes_are_not_drawn_as_none(tmp_path):
    """Codex sends 0 cache writes with every answer (#213): the page may not show that as "no rebuild"."""
    silent = [event('codex', n, d * DAY + 90 * n + 60, f's{d}', 90_000, cache_write_tokens=0) for d in range(4) for n in range(3)]
    texts = complete(show(home_of(tmp_path / 'one', silent), 7))
    trend = texts['sec-trend']
    assert 'Rebuilds are unknown: no call here reported what it wrote' in trend and 'below the cache line: rebuilds not reported' in trend
    assert re.search(r'rebuilt\s*not reported', trend) and re.search(r'Rebuilds\s*not reported', trend), trend
    assert re.search(r'Rebuilds\s*not reported', texts['sec-sessions']) and 'writes not reported' in texts['sec-sessions']
    assert not re.search(r'Rebuilds\s*(none|0)', trend + texts['sec-sessions']) and '0 written to it' not in texts['sec-sessions']
    # beside an agent that reports them, the count is a lower bound and says whose calls are missing from it
    mixed = silent + [event('bot', n, 90 * n + 60, 'b', 90_000, cached_input_tokens=0, cache_write_tokens=40_000) for n in range(2)]
    trend = complete(show(home_of(tmp_path / 'two', mixed), 7))['sec-trend']
    assert '12 calls did not report what they wrote, so rebuilds may be missing' in trend and 'at least 2 (80K tokens)' in trend
    assert 'Rebuilds are unknown' not in trend


def test_a_chart_is_one_picture_with_a_name(demo_home):
    """Read out shape by shape, the three lanes were 98 unnamed graphics between two headings."""
    out = show(demo_home, 14, ['scroll'])
    names = [name for tag, name in out['pictures']]
    assert out['loose'] == 0 and len(names) == 4 and all(names)
    assert 'The table under the lanes has the values' in names[0] and 'listed in the day panel' in names[2] and 'Use the call menu' in names[3]


def test_the_keyboard_keeps_its_place(demo_home):
    """A button that disables itself, or is replaced by the answer to it, sent the keyboard back to the top of the page."""
    disabled, said, day = show(demo_home, 14, ['lastDay'])['held'][0]
    assert disabled is False and said == 'true' and day == 13

    def fail(payloads):
        payloads['trend'] = dict(status='error', issues=['TestError'])
    assert show(demo_home, 14, ['retry'], change=fail)['held'] == [True]


def test_headings_do_not_skip_a_level_and_name_the_total(demo_home):
    heads = show(demo_home, 14, ['scroll'])['headings']
    levels = [int(tag[1]) for tag, _ in heads]
    assert levels[0] == 1 and levels.count(1) == 1 and all(b - a <= 1 for a, b in zip(levels, levels[1:]))
    assert re.search(r'\dM tokens in the last 14 days', heads[0][1])
    assert ['H3', 'By agent'] in heads  # the day panel is not a part of the lane before it


def test_the_last_section_is_marked_at_the_end_of_the_page(demo_home):
    assert show(demo_home, 14, ['scroll'])['current'] and show(demo_home, 14, ['scroll', 'bottom'])['current'] == ['Tools']


def test_the_lead_points_to_the_first_finding_that_has_evidence(demo_home):
    from test_problems import about, payload

    def only(*found):
        def change(payloads):
            payloads['optimise'].update(payload(*found, days=14))
            payloads['recommendations']['recommendations'] = []
        return complete(show(demo_home, 14, change=change))['first']
    strong, weak = about('R05', 'x', ['s9'], model='model-a'), about('R10', 'x', level='insufficient_evidence', action='Record outcomes.')
    strong['scope'].pop('tool')
    assert only(strong, weak) == 'Look at first: model-a carries most of the usage, and 1 more'
    assert only(strong).endswith('most of the usage') and only(weak) == only() == ''

    def fail(payloads):
        payloads['optimise'] = dict(status='error', issues=['TestError'])
    assert show(demo_home, 14, change=fail)['texts']['menu']['first'] == ''


def test_a_session_row_says_whose_it_is_in_words(demo_home):
    row = show(demo_home, 14)['texts']['start']['sec-sessions']
    assert re.search(r'[0-9a-f]{8}[\d.KM]+coder, [\w-]+', row)


def test_a_day_nobody_chose_is_not_shown_as_a_change(demo_home):
    out = show(demo_home, 14, ['scroll', 'use'])['texts']
    assert 'Until you choose' in out['scroll']['sec-change'] and 'Until you choose' not in out['use']['sec-change']


def test_the_unit_is_explained_where_it_is_first_used(demo_home):
    trend = show(demo_home, 14)['texts']['start']['sec-trend']
    assert 'a new input token counts 1, one read from cache 0.1, an output token 5.' in trend

    def without(payloads):
        del payloads['models']['weights']
    assert 'a new input token' not in show(demo_home, 14, change=without)['texts']['start']['sec-trend']


def test_paper_says_what_was_chosen_and_what_was_not_read(demo_home):
    texts = show(demo_home, 14, ['print', 'scroll'])['texts']
    assert re.match(r'All agents, the last 14 days\. Printed \d+ \w+, \d\d:\d\d UTC', texts['print']['printed'])
    assert 'had not been read for this range' in texts['print']['sec-context'] and 'had not been read' not in texts['scroll']['sec-context']


def test_marks_survive_paper_and_forced_colours():
    """A browser drops backgrounds on paper, and shadows and SVG colours do not follow the reader's own palette."""
    css = (WEB / 'app.css').read_text(encoding='utf-8')
    paper, forced = css.split('@media print')[1], css.split('@media (forced-colors: active)')[1].split('@media print')[0]
    assert '@media screen and (prefers-color-scheme: dark)' in css and 'color-scheme: light' in paper  # dark is for screens
    exact = re.search(r'([^\n{]*)\{ print-color-adjust: exact', paper).group(1)
    assert {'.dot', '.sq', '.mt', '.hb', '.sbar', '.wbar'} <= set(re.split(r',\s*', exact.strip()))
    assert 'svg text' in forced and '.band' in forced and '[aria-pressed=true]' in forced and 'outline' in forced


def test_the_first_paint_keeps_room_for_what_the_script_adds():
    """The footer was painted at the top of an empty page and then pushed off the screen."""
    css = (WEB / 'app.css').read_text(encoding='utf-8')
    room = css.split('@media (scripting: enabled)')[1].split('\n}')[0]
    for name in ('sec-head', 'sec-ctx', 'sec-data', 'sec-trend', 'days'):
        assert f'#{name}:empty {{ min-height' in room, name
