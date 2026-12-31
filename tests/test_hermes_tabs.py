"""Both Hermes tabs run under Node on what the server really answers for a synthetic home. tests/hermes_tabs.js stands in
for React and the hosts. How a tab looks is not tested here; tests/test_dashboard_render.py does that on a real host."""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tokenscope import dashboard_data as dd
from tokenscope import demo

ROOT = Path(__file__).resolve().parents[1]
TABS = {'web': 'dashboard/dist/index.js', 'desktop': 'desktop/plugin.js'}
DAY = 86400
REFRESH = 'Refresh all sections'


@pytest.fixture(autouse=True)
def no_real_agent_files(tmp_path, monkeypatch):
    for var in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR', 'HERMES_HOME'):
        monkeypatch.setenv(var, str(tmp_path / 'none'))


@pytest.fixture(scope='module')
def demo_home(tmp_path_factory):
    home = tmp_path_factory.mktemp('tabs') / 'demo'
    assert demo.run(type('A', (), dict(out=str(home), seed=7, days=16, anchor='now', now=None, force=False))()) in (0, None)
    return home


@pytest.fixture(scope='module')
def answers(demo_home):
    """What the routes answer for the default profile of the demo."""
    only = ['default']
    scope = dict(mode='profile', profile='default', combined_available=False)
    got = dict(overview=dd.overview(demo_home, only), context=dd.context(demo_home, only), trust=dd.data_trust(demo_home, only),
               windows=dd.windows(demo_home, only), tools=dd.tools(demo_home, only), waste=dd.waste(demo_home, only),
               optimise=dd.optimise(demo_home, only), recommendations=dd.recommendations(demo_home, only),
               health=dd.data_health(demo_home, only, shared=False), trend=dd.trend(demo_home, only, detail=True))
    return {k: {'status': 'ok', 'scope': scope, **v} for k, v in got.items()}


def show(tab, payloads, steps=()):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    given = dict(tab=tab, script=(ROOT / TABS[tab]).read_text(encoding='utf-8'), payloads=payloads, steps=list(steps))
    run = subprocess.run([node, str(ROOT / 'tests' / 'hermes_tabs.js')], input=json.dumps(given), capture_output=True, encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout)
    for step, got in out['shown'].items():
        assert not re.search(r'undefined|NaN|\[object|\bnull\b|Infinity', got['text']), (step, got['text'][:900])
    return out


def nodes(tree):
    for n in tree:
        if not isinstance(n, str):
            yield n
            yield from nodes(n['kids'])


def text(n):
    return n if isinstance(n, str) else ''.join(map(text, n['kids']))


both = pytest.mark.parametrize('tab', TABS)


@both
def test_a_failed_refresh_says_that_the_numbers_are_old(tab, answers):
    """The web tab went on showing the earlier numbers as if Refresh had worked."""
    out = show(tab, answers, ['down', REFRESH])
    before, after = out['shown']['open'], out['shown'][REFRESH]
    assert 'Showing older data' not in before['text']
    for name, said in after['sections'].items():
        assert 'Showing older data for profile default, refresh failed.' in said, name
    assert '221' not in before['text'] or '221' in after['text']  # the numbers themselves stay


@both
def test_partly_unknown_usage_is_a_lower_bound(tab, answers):
    """The desktop tab showed it as the whole usage, and its shares as shares of everything."""
    week = {**answers['overview']['week'], 'weighted': 2_200_000, 'unknown_usage_calls': 55, 'share_basis': 'known usage'}
    said = show(tab, {**answers, 'overview': {**answers['overview'], 'week': week}})['shown']['open']['sections']['ts-usage']
    assert 'at least 2.2M' in said and 'Shares are of known usage: 55 calls did not report theirs.' in said


@both
def test_no_sentence_of_the_server_is_cut(tab, answers):
    """The desktop tab cut every text at 120 characters: the end of the advice, and that a size is an upper bound."""
    long = 'Find what rewrites the history (pruning, injected context, history edits) and change one of them. ' * 3 + 'Then compare.'
    first = {**answers['optimise']['findings'][0], 'action': long}
    said = show(tab, {**answers, 'optimise': {**answers['optimise'], 'findings': [first]}})['shown']['open']['sections']
    assert long in said['ts-opt']
    assert len(answers['tools']['note']) > 120 and answers['tools']['note'] in said['ts-tools']


def test_the_reset_of_the_web_tab_leaves_the_padding_of_a_notice():
    """`.ts-page :is(p, ...)` outranked `.ts-note`, so the words of a notice touched its border."""
    css = (ROOT / 'dashboard' / 'dist' / 'style.css').read_text(encoding='utf-8')
    assert re.search(r'^:where\(\.ts-page\) :is\(h1, h2, h3, p,', css, re.M) and not re.search(r'^\.ts-page :is\(h1, h2, h3, p,', css, re.M)


# ---- findings with the same advice ----

@both
def test_findings_with_the_same_advice_are_one_row(tab, answers):
    fs = answers['optimise']['findings']
    large = [f for f in fs if f['rule'] == 'R01']
    assert len(large) > 1 and len({f['action'] for f in large}) == 1  # the demo has several tools with large results
    shown = show(tab, answers)['shown']['open']
    rows = next(n for n in nodes(shown['tree']) if 'ts-opt' in n['attrs'].get('className', ''))['kids']
    assert len(rows) == len(fs) - len(large) + 1
    row = next(text(r) for r in rows if 'Output of ' in text(r))
    assert row.count('Consider: ') == 1 and row.count(large[0]['action']) == 1
    for f in large:  # nothing of a finding is lost: its size, its scope and the command that explains it
        assert f['impact'] in row and f['scope'] in row and f['id'] in row and f['plain']['about'][0] in row
    assert 'These share sessions' in row and 'do not add their sizes' in row
    assert [text(r['kids'][0]) for r in rows] == [str(i + 1) for i in range(len(rows))]


@both
def test_only_the_same_advice_of_the_same_rule_is_joined_and_each_keeps_its_own_mark(tab, answers):
    f = next(f for f in answers['optimise']['findings'] if f['rule'] == 'R01')
    plain = {**f['plain'], 'pattern': 'Output of {name} takes up a lot of context'}
    seen = {**f, 'id': 'a', 'overlaps_with': [], 'plain': {**plain, 'about': ['one'], 'measured': True}}
    guess = {**f, 'id': 'b', 'overlaps_with': ['z'], 'plain': {**plain, 'about': ['$& two'], 'measured': False}}
    other = {**f, 'id': 'c', 'overlaps_with': [], 'action': 'Something else.', 'title': 'On its own', 'plain': {**plain, 'about': ['three']}}
    old = [{k: v for k, v in {**f, 'id': i, 'overlaps_with': [], 'title': 'No plain text ' + i}.items() if k != 'plain'} for i in 'de']
    shown = show(tab, {**answers, 'optimise': {**answers['optimise'], 'findings': [seen, guess, other, *old], 'total': 7}})['shown']['open']
    rows = next(n for n in nodes(shown['tree']) if 'ts-opt' in n['attrs'].get('className', ''))['kids']
    assert len(rows) == 4 and 'Output of one and $& two takes up' in text(rows[0]) and 'On its own' in text(rows[1])
    marks = [n['attrs']['data-kind'] for n in nodes([rows[0]]) if n['attrs'].get('className') == 'ts-conf']
    assert marks == ['measured', 'estimate']
    assert 'Shares sessions with z; do not add' in text(rows[0]) and 'do not add' not in text(rows[1])
    assert '2 more: run tokenscope optimise --all' in shown['sections']['ts-opt']  # findings, not rows
