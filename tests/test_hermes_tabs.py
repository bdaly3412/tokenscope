"""Both Hermes tabs run under Node on what the server really answers for a synthetic home. tests/hermes_tabs.js stands in
for React and the hosts. How a tab looks is not tested here; tests/test_dashboard_render.py does that on a real host."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tokenscope import dashboard_data as dd
from tokenscope import demo

ROOT = Path(__file__).resolve().parents[1]
TABS = {'web': 'dashboard/dist/index.js', 'desktop': 'desktop/plugin.js'}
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
    week = {**answers['overview']['week'], 'weighted': 2_200_000, 'weighted_bounds': [2_200_000, None], 'unknown_usage_calls': 55, 'share_basis': 'known usage'}
    said = show(tab, {**answers, 'overview': {**answers['overview'], 'week': week}})['shown']['open']['sections']['ts-usage']
    assert 'at least 2.2M' in said and 'Shares are of known usage: 55 calls did not report theirs.' in said


@both
def test_incomplete_calls_count_what_they_did_report(tab, answers):
    """Where no call reports all of its usage, the tabs said "unknown" and `tokenscope week` said how much it was at least."""
    week = {**answers['overview']['week'], 'weighted': None, 'weighted_bounds': [1_147_134, 1_352_023], 'change_pct': None, 'unknown_usage_calls': 72}
    day = bucket(3, {'default': (12, None, 12)}, weighted_bounds=[187_556, 221_331])
    day['agents']['default']['weighted_bounds'] = [187_556, 221_331]
    trend = dict(answers['trend'], days=1, buckets=[day])
    said = show(tab, {**answers, 'overview': {**answers['overview'], 'week': week}, 'trend': trend})['shown']['open']
    assert 'at least 1.1M' in said['sections']['ts-usage'] and 'at least 187.6K' in said['text']


@both
def test_a_window_with_incomplete_calls_says_what_the_command_says(tab, answers):
    """The tabs said "at least 879.4K" of a week that `tokenscope windows` and their own Usage section gave as at least 906,848."""
    w = dict(used=879_404, unknown_usage_calls=8, lower_bound=True, used_bounds=[906_848, None], peak_in_data=906_848, peak_lower_bound=True,
             limit=1_000_000, pct_of_peak='unknown', pct_of_limit=87.9, background_budget_pct=117.3)
    of = lambda **more: show(tab, {**answers, 'windows': {**answers['windows'], 'routes': {'r': {'week': {**w, **more}}}}})['shown']['open']['sections']['ts-win']  # noqa: E731
    said = of()
    assert 'at least 906.8K of 1M (at least 90%)' in said and '879' not in said
    # it said "background work may use up to 117%" of a figure that is what was used
    assert '25% is reserved for interactive use; use so far is at least 120% of the rest, which is for background work.' in said
    assert 'at least 906.8K of 1' in of(used=None, lower_bound=False, used_bounds=[906_848, 990_000], pct_of_limit='unknown', background_budget_pct='unknown')


@both
def test_no_sentence_of_the_server_is_cut(tab, answers):
    """The desktop tab cut every text at 120 characters: the end of the advice, and that a size is an upper bound."""
    long = 'Find what rewrites the history (pruning, injected context, history edits) and change one of them. ' * 3 + 'Then compare.'
    first, *rest = answers['optimise']['findings']
    said = show(tab, {**answers, 'optimise': {**answers['optimise'], 'findings': [{**first, 'action': long}, *rest]}})['shown']['open']['sections']
    assert long in said['ts-opt']
    assert len(answers['tools']['note']) > 120 and answers['tools']['note'] in said['ts-tools']


def test_the_reset_of_the_web_tab_leaves_the_padding_of_a_notice():
    """`.ts-page :is(p, ...)` outranked `.ts-note`, so the words of a notice touched its border."""
    css = (ROOT / 'dashboard' / 'dist' / 'style.css').read_text(encoding='utf-8')
    assert re.search(r'^:where\(\.ts-page\) :is\(h1, h2, h3, p,', css, re.M) and not re.search(r'^\.ts-page :is\(h1, h2, h3, p,', css, re.M)


# ---- problems: the server groups, the tab draws ----

def rows_of(shown):
    return next(n for n in nodes(shown['tree']) if 'ts-opt' in n['attrs'].get('className', ''))['kids']


@both
def test_a_problem_shows_every_finding_with_its_own_size_scope_and_id(tab, answers):
    d = answers['optimise']
    large = [f for f in d['findings'] if f['rule'] == 'R01']
    assert len(large) > 1 and len({f['action'] for f in large}) == 1  # the demo has several tools with large results
    shown = show(tab, answers)['shown']['open']
    rows = rows_of(shown)
    assert len(rows) == len(d['problems']) < len(d['findings'])
    row = next(text(r) for r in rows if 'Output of ' in text(r))
    assert row.count(large[0]['action']) == 1  # two tools, one advice
    for p, r in zip(d['problems'], map(text, rows)):  # nothing of a finding is lost: its size, its scope and the command that explains it
        for f in (f for f in d['findings'] if f['problem'] == p['id']):
            assert (f['impact'] or '') in r and f['scope'] in r and f['id'] in r and f['risk'] in r and f['relation_text'] in r
        assert p['note'] in r and r.index(p['findings'][0]) < min([r.index(i) for i in p['findings'][1:]] or [len(r)])
    assert any(p['note'] for p in d['problems'])
    assert [text(r['kids'][0]) for r in rows] == [str(i + 1) for i in range(len(rows))]


@both
def test_each_finding_of_a_row_keeps_its_own_mark_and_the_first_thing_to_do_is_on_top(tab, answers):
    from test_problems import about, payload
    seen, guess = about('R01', 'one', ['s1', 's2'], qualifier='observed'), about('R01', '$& two', ['s1'], level='inferred')
    other = about('R08', 'three', ['s2'], action='Something else.', level='inferred')
    alone = about('R06', 'four', ['s9'], action='On its own.', level='inferred')
    d = {**payload(seen, guess, other, alone), 'total_problems': 4}
    d['findings'][0]['overlaps_with'].append('R99-outside')
    shown = show(tab, {**answers, 'optimise': d})['shown']['open']
    first, last = rows_of(shown)
    said = text(first)
    assert 'Output of one and $& two takes up' in said and said.index('Consider: Narrow') < said.index('Consider: Something else.')
    marks = [n['attrs']['data-kind'] for n in nodes([first]) if n['attrs'].get('className') == 'ts-conf']
    assert marks == ['measured', 'estimate', 'estimate']
    assert 'Shares sessions with R99-outside; do not add' in said and 'do not add' not in text(last) and 'On its own.' in text(last)
    assert '2 more: run tokenscope optimise --top 4' in shown['sections']['ts-opt']  # problems, not findings


@both
def test_a_server_from_before_problems_shows_each_finding_alone(tab, answers):
    d = {k: v for k, v in answers['optimise'].items() if k not in ('problems', 'total_problems')}
    old = [{k: v for k, v in f.items() if k not in ('plain', 'relation_text', 'problem', 'relation')} for f in d['findings']]
    rows = rows_of(show(tab, {**answers, 'optimise': {**d, 'findings': old}})['shown']['open'])
    assert [f['title'] in text(r) and f['id'] in text(r) for f, r in zip(old, rows, strict=True)] == [True] * len(old)


# ---- usage and cache by day ----

def bucket(day, agents=None, **more):
    """A day as breakdown.trend_report writes it. `agents`: {profile: (calls, units or None, calls without usage)}."""
    agents = {k: dict(calls=c, weighted=w, weighted_unknown_rows=u) for k, (c, w, u) in (agents or {}).items()}
    known = [a['weighted'] for a in agents.values() if a['weighted'] is not None]
    calls, unknown = (sum(a[k] for a in agents.values()) for k in ('calls', 'weighted_unknown_rows'))
    cache = dict(read_units=10, rebuilds=0, rebuilt_units=0, rebuilt_tokens=0, unknown_calls=unknown, rebuild_unknown_calls=unknown)
    return {**dict(day=f'2026-12-{day:02d}', covered=True, calls=calls, weighted=sum(known) if known or not calls else None,
                   weighted_unknown_rows=unknown, agents=agents, cache=cache), **more}


def not_recorded(day, *names):
    return dict(day=f'2026-12-{day:02d}', covered=False, calls=None, weighted=None, weighted_unknown_rows=None, **({'unrecorded_profiles': list(names)} if names else {}))


def days_of(tab, answers, buckets, combined=(), **more):
    scope = dict(mode='combined', profile=None, profiles=list(combined), combined_available=True) if combined else answers['trend']['scope']
    shown = show(tab, {**answers, 'trend': {'status': 'ok', 'scope': scope, 'days': len(buckets), 'buckets': buckets, **more}})['shown']['open']
    section = next(n for n in nodes(shown['tree']) if n['attrs'].get('aria-labelledby') == 'ts-days')
    table = [[text(c) for c in row['kids']] for row in nodes([section]) if row['tag'] == 'tr']
    lanes = {text(n['kids'][0]['kids'][0]): [[(m['kids'][0]['attrs']['data-kind'], m['kids'][0]['attrs']['data-part']) for m in side['kids']] for side in n['kids'][1]['kids']]
             for n in nodes([section]) if n['attrs'].get('className') == 'ts-lane'}
    return text(section), table, lanes, section


@both
def test_every_state_of_a_day_has_its_own_mark_and_words(tab, answers):
    bs = [not_recorded(1), bucket(2), bucket(3, {'default': (4, None, 4)}, cache=dict(read_units=0, rebuilds=None, rebuilt_units=None, rebuilt_tokens=None, unknown_calls=4, rebuild_unknown_calls=4)),
          bucket(4, {'default': (5, 900, 2)}), bucket(5, {'default': (6, 1200, 0)}),
          bucket(6, {'default': (7, 800, 0)}, cache=dict(read_units=70, rebuilds=2, rebuilt_units=125, rebuilt_tokens=100, unknown_calls=0, rebuild_unknown_calls=0))]
    said, table, lanes, section = days_of(tab, answers, bs)
    assert table[0] == ['Day', 'Calls', 'Weighted units', 'Read from cache', 'Rebuilt', 'Rebuilds']
    assert table[1] == ['1 Dec'] + ['not recorded'] * 5 and table[2] == ['2 Dec'] + ['no calls'] * 5
    assert table[3] == ['3 Dec', '4', 'not reported', 'not reported', 'not reported', 'not reported']
    assert table[4] == ['4 Dec', '5', 'at least 900', 'at least 10', 'none reported', 'none reported']
    assert table[5] == ['5 Dec', '6', '1,200', '10', '0', '0'] and table[6] == ['6 Dec (today)', '7', '800', '70', '125', '2']
    assert lanes['default'] == [[('gap', False), ('none', False), ('unknown', False), ('known', True), ('known', False), ('known', False)]]
    assert [k for k, _ in lanes['Cache'][1]] == ['gap', 'none', 'unknown', 'known', 'known', 'known']
    for words in ('at least this much', 'did not report it', 'not recorded, so unknown', 'at least 2.9K'):
        assert words in said, words
    # without a pointer or colour: the marks are one labelled picture, the values a table in a frame that takes focus
    assert all('table' in n['attrs']['aria-label'] for n in nodes([section]) if n['attrs'].get('role') == 'img')
    assert next(n for n in nodes([section]) if n['attrs'].get('className') == 'ts-scroll')['attrs']['tabIndex'] == 0


@both
def test_a_provider_that_never_reports_writes_has_unknown_rebuilds(tab, answers):
    silent = dict(read_units=50, rebuilds=None, rebuilt_units=None, rebuilt_tokens=None, unknown_calls=0, rebuild_unknown_calls=3)
    said, table, lanes, _ = days_of(tab, answers, [bucket(d, {'default': (3, 100, 0)}, cache=silent) for d in (5, 6)])
    assert table[1][-3:] == ['50', 'not reported', 'not reported'] and 'Rebuilt not reported' in said
    assert lanes['Cache'][1][0][0] == 'unknown'


@both
def test_combined_days_have_a_row_for_each_profile(tab, answers):
    bs = [not_recorded(1, 'beta'), bucket(2, {'alpha': (1, 100, 0)}, unrecorded_profiles=['beta']), bucket(3, {'alpha': (1, 100, 0), 'beta': (2, 5000, 0)})]
    said, table, lanes, _ = days_of(tab, answers, bs, combined=('alpha', 'beta', 'gamma'))
    assert list(lanes)[:3] == ['beta', 'alpha', 'Cache']  # the most used first
    # alpha was recorded on the first day and had no calls; only beta is unknown there, and the total with it
    assert [k for k, _ in lanes['alpha'][0]] == ['none', 'known', 'known'] and [k for k, _ in lanes['beta'][0]] == ['gap', 'gap', 'known']
    assert table[1][1:5] == ['not recorded', 'not recorded', 'not recorded', 'no calls']
    assert table[2][1:5] == ['at least 1', 'at least 100', 'not recorded', '100'] and table[3][1:5] == ['3', '5,100', '5,000', '100']
    assert 'All profiles share one scale.' in said and 'No recorded calls from gamma.' in said
    many = [bucket(d, {f'p{i}': (1, 100 - i, 0) for i in range(9)}) for d in (1, 2)]
    said, table, lanes, _ = days_of(tab, answers, many, combined=[f'p{i}' for i in range(9)])
    assert list(lanes)[:5] == ['p0', 'p1', 'p2', 'p3', '5 other profiles'] and table[1][3:8] == ['100', '99', '98', '97', '470']


@both
def test_days_without_calls_say_which_kind_they_are(tab, answers):
    said = lambda bs, **more: days_of(tab, answers, bs, **more)[0]  # noqa: E731
    assert 'Nothing is recorded for the last 2 UTC days.' in said([not_recorded(1), not_recorded(2)])
    assert 'No model calls recorded in the last 2 UTC days. One of these days is not recorded, so the use there is unknown.' in said([not_recorded(1), bucket(2)])
    assert '2 of these days are not recorded' in said([not_recorded(1), not_recorded(2), bucket(3)])
    assert 'not recorded' not in said([bucket(1), bucket(2)])
    assert 'The ledger of beta could not be read' in said([bucket(1), bucket(2)], unreadable_ledgers=['beta'])
    lost = said([bucket(1, {'alpha': (1, 100, 0)}), bucket(2, {'alpha': (1, 100, 0)})], combined=('alpha', 'beta'), unreadable_ledgers=['beta'])
    assert 'could not be read' in lost and 'at least 1' in lost and 'No recorded calls from beta' not in lost


@both
def test_an_older_backend_without_the_daily_split_still_shows_the_total(tab, answers):
    """The desktop half is copied apart from the backend, so the two can differ in version."""
    old = [{k: v for k, v in bucket(d, {'default': (3, 700, 0)}).items() if k not in ('agents', 'cache')} for d in (1, 2)]
    said, table, lanes, _ = days_of(tab, answers, old)
    assert table[0] == ['Day', 'Calls', 'Weighted units'] and table[1] == ['1 Dec', '3', '700'] and 'Cache' not in lanes


def test_both_tabs_say_the_same_thing(answers):
    web, desktop = (show(tab, answers)['shown']['open']['sections'] for tab in TABS)
    assert list(web) == list(desktop) and web == desktop


@both
def test_a_ledger_that_cannot_be_read_is_not_an_empty_one(tab, answers, tmp_path):
    """Usage said that no calls were recorded, and waste, windows and advice that there was nothing."""
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    db.parent.mkdir()
    db.write_bytes(b'not a database' * 500)
    only = ['default']
    lost = dict(overview=dd.overview(tmp_path, only), waste=dd.waste(tmp_path, only), windows=dd.windows(tmp_path, only),
                recommendations=dd.recommendations(tmp_path, only), trend=dd.trend(tmp_path, only, detail=True))
    said = show(tab, {**answers, **{k: {**answers[k], **v} for k, v in lost.items()}})['shown']['open']['sections']
    for name in ('ts-usage', 'ts-waste', 'ts-win', 'ts-first', 'ts-days'):
        assert 'The ledger of default could not be read' in said[name], (name, said[name])
        assert not re.search(r'No model calls|No waste|No routes|Nothing', said[name]), (name, said[name])
