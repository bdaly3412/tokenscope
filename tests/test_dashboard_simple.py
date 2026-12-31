"""The simpler standalone dashboard: honest 'not assessed' states, the context warning, plain findings, the agent picker."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_anomalies import NOW as A_NOW, home_of
from test_v2 import NOW, call, make_home
from tokenscope import anomalies, dashboard_data as dd, webdash

WEB = Path(__file__).resolve().parents[1] / 'tokenscope' / 'web'


# ---- unusual activity: zero is only shown when something was scored ----

def test_short_history_is_insufficient_not_zero(tmp_path):
    d = dd.anomalies_report(home_of(tmp_path, oldest=5), days=14, now=A_NOW)
    assert d['summary']['metrics_scored'] == 0 and d['summary']['days_flagged'] is None
    assert d['assessment']['days'] == 'insufficient_history'  # "0 unusual days" would be false comfort


def test_long_quiet_history_is_assessed_zero(tmp_path):
    d = dd.anomalies_report(home_of(tmp_path, oldest=30), days=14, now=A_NOW)
    assert d['summary']['metrics_scored'] > 0 and d['summary']['days_flagged'] == 0
    assert d['assessment']['days'] == 'assessed'


@pytest.mark.parametrize('s, want', [
    ((None, 0, None), dict(days='insufficient_history', sessions='nothing_to_assess')),
    ((None, 4, None), dict(days='insufficient_history', sessions='insufficient_history')),
    ((0, 4, 1), dict(days='assessed', sessions='assessed')),
])
def test_assessment_states(s, want):
    days, sessions, unusual = s
    assert dd.assessment(dict(days=dict(of=9, unusual=days), sessions=dict(of=sessions, unusual=unusual))) == want


def test_every_surface_agrees_on_what_was_judged(tmp_path):
    """Sessions that are all alike have no score, but they are judged: equal to a flat baseline. The text ended with "unscored 7",
    and the dashboard's JSON and detail said that there was not enough history."""
    def ask(name, sessions):
        home = tmp_path / name
        for i in range(sessions):
            for k in range(4):
                call(home / 'tokenscope' / 'ledger.sqlite3', 100 * i + k, f's{i}', NOW - 86400 * 2 + k, NOW - 86400 * 2 + k + 1, 1000)
        return dd.anomalies_report(home, days=14, now=NOW)
    alike, few = ask('alike', 9), ask('few', 3)
    s = alike['judged']['sessions']
    assert s['judged'] == s['of'] == 9 and s['unusual'] == 0 and alike['summary']['sessions_unscored'] == 9
    assert alike['assessment']['sessions'] == 'assessed'
    text = anomalies.render(alike)
    assert f"none of the {s['of']} sessions judged is unusual" in text and '(unscored' not in text and 'judged without one' in text
    s = few['judged']['sessions']
    assert s['judged'] == 0 and list(s['not_judged'])[0].startswith('not enough') and few['assessment']['sessions'] == 'insufficient_history'
    assert 'no session could be judged' in anomalies.render(few)
    for d in (alike, few):
        said = _node_eval('judgedLine', ['judgedLine'], f'judgedLine({json.dumps(d)}, String)')
        assert f"{d['judged']['sessions']['judged']} of {d['judged']['sessions']['of']} sessions" in said


def _node_eval(fn_name, src_names, expr):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    js = (WEB / 'app.js').read_text(encoding='utf-8')
    parts = []
    for name in src_names:  # pull top-level function declarations out of the module, no DOM needed
        m = re.search(rf'^function {name}\(.*?^}}\n', js, re.S | re.M)
        assert m, name
        parts.append(m.group(0))
    prog = '\n'.join(parts) + f'\nprocess.stdout.write(JSON.stringify({expr}));'
    # node writes UTF-8; decode it as such (Windows runners default to a legacy code page)
    run = subprocess.run([node, '-e', prog], capture_output=True, encoding='utf-8', check=True, timeout=30)
    return json.loads(run.stdout)


def test_the_heading_of_the_timeline_names_a_leader_only_when_there_is_one():
    def title(days, agents, **more):
        buckets = [dict(day=f'd{i}', covered=True, calls=1 if w else 0, weighted=w, **more) for i, w in enumerate(days)]
        return _node_eval('timelineTitle', ['upper', 'titleOf', 'leadClause', 'timelineTitle'],
                          f'timelineTitle({json.dumps(buckets)}, {json.dumps(agents)}, (x) => x, (x) => x, false)')
    days, unknown = [5, 9, 3, 1], dict(weighted_unknown_rows=1)
    assert title(days, [['bot', 67], ['b', 33]]) == 'bot accounts for 67% of the usage, and d1 was the heaviest day'
    assert title(days, [['bot', 67], ['b', 33]], **unknown) == 'bot accounts for 67% of the known usage, and the most was on d1'
    assert title(days, [['a', 25]] * 4) == 'The usage is split about evenly between 4 agents, and d1 was the heaviest day'
    assert title(days, [['a', 41], ['b', 39], ['c', 20]]) == 'a and b lead with about 40% of the usage each, and d1 was the heaviest day'
    assert title(days, [['a', 50], ['b', 50], ['c', None]], **unknown).startswith('a and b lead with about 50% of the known usage each')
    assert title(days, [['a', 9], ['b', 0]]).startswith('a accounts for nearly all of the usage')
    assert title(days, [['bot', 9]]) == 'D1 was the heaviest day' and title(days, [['bot', 9]], **unknown) == 'The most known usage was on d1'
    assert title([1, 9], [['bot', 9]]) == 'Today is the heaviest day' and title([0, 9, 0], [['bot', 9]]) == 'All usage was on d1'
    # days within 2% of the top are as heavy as each other
    assert title([100, 99, 5], [['bot', 9]]) == 'D0 and d1 were the heaviest days'
    assert title([100, 99, 5], [['bot', 9]], **unknown) == 'The most known usage was on d0 and on d1'
    assert title([100, 99, 99, 5], [['bot', 9]]) == 'The 3 heaviest days were about level'
    assert title([100, 99, 99, 0], [['bot', 9]]) == 'The 3 days with calls were about level'


def test_the_change_figure_names_agents_only_where_that_says_more():
    def why(uncovered, agents, days=14):
        got = _node_eval('changeFigure', ['changeFigure'], f'changeFigure({json.dumps(dict(uncovered_profiles=uncovered))}, null, {days}, (x) => x, {agents})')
        assert (got['pct'], got['head']) == (None, 'Too early')
        return got['why']
    assert why(['a', 'b'], 2) == why(['a'], 1) == why([], 3) == 'to compare: the 14 days before are not all recorded'
    assert why(['a', 'b'], 3).endswith('recorded for a, b') and why(list('abcd'), 5, 1).endswith('the 24 hours before are not all recorded for 4 of the agents')


def test_half_of_an_axis_label_is_a_label_without_rounding():
    top = lambda v: _node_eval('nice', ['nice'], f'nice({v})')  # noqa: E731
    assert [top(v) for v in (2.4e6, 1.1e6, 90)] == [3e6, 2e6, 100]


def test_a_model_with_half_of_the_usage_does_not_carry_most_of_it():
    def head(share):
        return dd.plain(_finding(rule='R05', scope=dict(model='model-a'), impact=dict(metric='weighted_units', value=9, qualifier='observed', share_of_window_weighted=share)), 7)['headline']
    assert head(0.501) == 'model-a carries about half of the usage' and head(0.66) == 'model-a carries most of the usage'
    assert dd.plain(_finding(scope=dict(profiles=['a', 'b'])), 7)['about'] == ['a', 'b']
    counted = dd.plain(_finding(rule='R10', scope={}, impact=dict(metric='joined_tasks', value=0, qualifier='observed')), 7)
    assert counted['size'] is None and counted['observation'].startswith('0 recorded outcomes')  # a count is not a size


def test_page_line_never_says_zero_when_nothing_was_scored():
    unscored = dict(summary=dict(days_flagged=0, sessions_flagged=0), assessment=dict(days='insufficient_history', sessions='insufficient_history'))
    lead, assessed, _ = _node_eval('anomalyLine', ['anomalyLine'], f'anomalyLine({json.dumps(unscored)})')
    assert lead == 'Not enough history yet to assess unusual activity' and not assessed and '0' not in lead
    partly = dict(summary=dict(days_flagged=0, sessions_flagged=0), assessment=dict(days='insufficient_history', sessions='assessed'))
    lead, assessed, sub = _node_eval('anomalyLine', ['anomalyLine'], f'anomalyLine({json.dumps(partly)})')
    assert lead == '0 unusual sessions' and assessed and 'days' in sub and 'unusual day' not in lead
    scored = dict(summary=dict(days_flagged=2, sessions_flagged=1), assessment=dict(days='assessed', sessions='assessed'))
    assert _node_eval('anomalyLine', ['anomalyLine'], f'anomalyLine({json.dumps(scored)})')[0] == '2 unusual days \u00b7 1 unusual session'


# ---- context status: a warning only for a live chat past a threshold, always with its measurement time ----

def test_context_attention_and_measured_time(tmp_path):
    home = make_home(tmp_path)
    call(home / 'tokenscope' / 'ledger.sqlite3', 9, 'hub', NOW - 5, NOW - 4, 125_000)  # hub chat over the soon threshold
    c = dd.context(home, now=NOW)
    assert c['attention']['status'] == 'handoff soon' and c['attention']['context_tokens'] == 125_000
    assert all(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', x['measured_at']) for x in c['chats'])


def test_idle_chat_is_never_a_warning(tmp_path):
    chats = [dict(status='idle', context_tokens=155_000), dict(status='ok', context_tokens=10)]
    assert dd.attention(chats) is None
    hot = [dict(status='handoff soon', context_tokens=140_000), dict(status='handoff now', context_tokens=151_000), dict(status='idle', context_tokens=159_000)]
    assert dd.attention(hot)['status'] == 'handoff now'


def test_no_chats_means_no_attention(tmp_path):
    c = dd.context(tmp_path / 'empty', now=NOW)
    assert c['chats'] == [] and c['attention'] is None and c['status'] == 'unknown'


# ---- findings: plain card on top, the engine's evidence kept for the disclosure ----

def _finding(**kw):
    f = dict(rule='R04', status='candidate', title='Large cache writes follow idle gaps', scope=dict(association='idle'),
             impact=dict(metric='cache_write_tokens', value=1_600_000, qualifier='observed', share_of_window_input=0.002),
             evidence_level='observed')
    f.update(kw)
    return f


def test_plain_finding_keeps_numbers_and_evidence_level():
    p = dd.plain(_finding(), 7)
    assert p['headline'] == 'Cache may be rebuilding after idle periods'
    assert p['observation'] == '1.6M cache-write tokens followed idle gaps in the last 7 days (0.2% of input tokens).'
    assert p['measured'] and p['evidence'] == 'Observed in your data'
    inferred = dd.plain(_finding(scope=dict(association='context_rewrite'), evidence_level='inferred',
                                 impact=dict(metric='cache_write_tokens', value=17e6, qualifier='upper_bound', share_of_window_input=0.02)), 1)
    assert inferred['observation'].startswith('up to 17M ') and 'last 1 day ' in inferred['observation']
    assert 'shorter prompt (possibly' in inferred['observation']  # the observed change; the cause stays hedged
    assert not inferred['measured'] and 'not verified' in inferred['evidence']


@pytest.mark.parametrize('metric, qualifier', [('estimated_context_exposure_tokens', 'upper_bound'), ('mean_result_est_tokens', 'estimate')])
def test_an_estimated_size_never_carries_the_measured_mark(metric, qualifier):
    p = dd.plain(_finding(rule='R01', scope={}, impact=dict(metric=metric, value=44e6, qualifier=qualifier)), 14)
    assert not p['measured'] and p['evidence'] == 'Seen in your data, its size is estimated'
    assert p['headline'] == 'Large cache writes follow idle gaps' and p['about'] == []  # no name in the scope: the title of the engine
    named = dd.plain(_finding(rule='R01', scope=dict(source='combined', tool='mcp:docs'), impact=dict(metric=metric, value=44e6, qualifier=qualifier)), 14)
    assert (named['headline'], named['about'], named['size']) == ('Output of mcp:docs takes up a lot of context', ['mcp:docs'], 44e6)
    assert dd.plain(_finding(rule='R12', evidence_level='experimentally_verified', impact=dict(metric='x', value=None, qualifier='experimental')), 7)['measured']


def test_page_routes_for_trust_and_composition(tmp_path):
    home = make_home(tmp_path)
    t = dd.data_trust(home, now=NOW)
    assert t['days'] == 7 and {'state', 'reasons'} <= set(t['data_trust'])
    c = dd.composition(home, now=NOW)
    assert c['days'] == 7 and all(set(s) == {'source', 'profiles', 'sessions', 'components', 'unexplained', 'largest_request', 'support'}
                                  for s in c['sources'])
    assert webdash._label('agent:opencode') == 'OpenCode'


def test_plain_finding_falls_back_and_never_claims_money():
    p = dd.plain(_finding(rule='R99', scope={}, title='Engine title', impact=dict(metric='odd_metric', value=3, qualifier='estimate')), 7)
    assert p['headline'] == 'Engine title' and p['observation'] == 'odd metric: about 3 in the last 7 days.'
    assert dd.plain(_finding(impact=dict(metric='x', value=None, qualifier='observed')), 7)['observation'] is None
    text = json.dumps([dd.PLAIN, dd.OBSERVED, dd.METRIC_WORDS, dd.ORDER_NOTE]).lower()
    assert '$' not in text and 'saving' not in text and 'save ' not in text and 'cost' not in text


def test_optimise_route_adds_plain_and_detail(tmp_path):
    r = dd.optimise(make_home(tmp_path), now=NOW)
    assert r['order'] == dd.ORDER_NOTE
    for f in r['findings']:
        assert {'plain', 'reason', 'tradeoffs', 'cause', 'alternatives', 'title', 'impact', 'action'} <= set(f)


def test_models_explains_weighted_units(tmp_path):
    m = dd.models(make_home(tmp_path), now=NOW)
    assert m['weights'] == dd.DEFAULT_WEIGHTS  # the page builds its formula from this, so it cannot drift from the code
    assert m['model_multipliers'] is False


# ---- the page: a compact picker and disclosures instead of walls ----

def test_page_has_accessible_picker_and_disclosures():
    html = (WEB / 'index.html').read_text(encoding='utf-8')
    js = (WEB / 'app.js').read_text(encoding='utf-8')
    found = re.search(r'<button[^>]*id="agent-btn"[^>]*>', html)
    assert found
    btn = found.group(0)
    assert 'aria-expanded="false"' in btn and 'aria-controls="agent-panel"' in btn
    assert '<label class="pl" for="agent-q">' in html and 'id="sources"' not in html
    order = [html.index(f'id="sec-{name}"') for name in ('head', 'ctx', 'data', 'trend', 'look', 'context', 'sessions', 'change', 'tools')]
    assert order == sorted(order)  # the lead, how far it can be trusted, the days, then what to do about them
    for text in ('All agents', 'Show all (', 'Why it is listed', 'more model', 'Exact values by day', 'Compare with', 'How this is read'):
        assert text in js, text
    assert 'not a price, a bill or a saving' in html
    assert "type: 'radio'" in js  # single choice, like the single `source` the server accepts
    assert "e.key === 'Escape'" in js and "e.key === 'ArrowDown'" in js
    assert "addEventListener('change'" not in js  # arrowing through the radios must not apply (and refresh) each one


def test_page_line_without_assessment_field_derives_it_like_the_server():
    old = dict(summary=dict(days_flagged=0, sessions_flagged=0, metrics_scored=0, sessions_considered=3, sessions_unscored=3))
    lead, assessed, _ = _node_eval('anomalyLine', ['anomalyLine'], f'anomalyLine({json.dumps(old)})')
    assert not assessed and '0' not in lead


@pytest.mark.parametrize('name', ['dashboard/dist/index.js', 'desktop/plugin.js'])
def test_the_hermes_tabs_do_not_call_an_estimated_size_measured(name):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    js = (WEB.parents[1] / name).read_text(encoding='utf-8')
    parts = [re.search(rf'^ *const {const} = .*$', js, re.M).group(0) for const in ('OPT_LEVEL', 'sizeMeasured', 'optLevel')]
    given = [dict(evidence_level='observed', plain=dict(measured=False)), dict(evidence_level='observed', plain=dict(measured=True)),
             dict(evidence_level='inferred', plain=dict(measured=False)), dict(evidence_level='observed')]
    prog = '\n'.join(parts) + f'\nprocess.stdout.write(JSON.stringify({json.dumps(given)}.map((f) => [sizeMeasured(f), optLevel(f)])));'
    run = subprocess.run([node, '-e', prog], capture_output=True, encoding='utf-8', check=True, timeout=30)
    assert json.loads(run.stdout) == [[False, 'Observed, its size is estimated'], [True, 'Observed'],
                                      [False, 'Inferred, cause not verified'], [True, 'Observed']]
    assert 'sizeMeasured(f) ? "measured"' in js
