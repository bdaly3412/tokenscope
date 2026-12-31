"""One problem is the same problem everywhere (#277). `optimise` groups the findings; the command line, the HTML report, the MCP
server, the standalone dashboard and both Hermes tabs show what it made: the same ids, order and members for the same scope."""
import copy
import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from synthetic_homes import INGESTED, NOW, Call, Home, scenario
from synthetic_homes import Page as Report
from test_dashboard_page import Tree
from test_hermes_tabs import nodes, text
from test_hermes_tabs import show as show_tab
from test_optimise import groups_of as built

from tokenscope import dashboard_data as dd
from tokenscope import demo, webdash
from tokenscope import optimise as op

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'tokenscope' / 'web'
ADVICE = 'Narrow the output of this tool with offsets and result limits.'
LARGE = 'Output of {name} takes up a lot of context'


def about(rule, name, sessions=(), *, action=ADVICE, value=1_000, level='observed', qualifier='upper_bound', share=0.05, **scope):
    """A finding of `rule` about tool `name`."""
    return op.finding(rule, [rule, name], category='tool_output', title=f'{rule} {name}', status='investigate', level=level,
                      scope=dict(source='hermes', tool=name, **scope), observation=dict(n=1),
                      impact=dict(metric='estimated_context_exposure_tokens', value=value, qualifier=qualifier, share_of_window_input=share,
                                  basis='fixture'),
                      action=action, reason='fixture reason', tradeoffs=[f'risk of {name}'], verification=dict(method='m', automatic=False),
                      limitations=[f'limit of {name}'], inspect=['tokenscope tools'], sessions=sessions)


def groups_of(*fs):
    return built(*copy.deepcopy(fs))  # `build` finishes the findings it is given in place


def payload(*fs, days=7):
    """What the dashboard route answers when the rules found `fs`."""
    return json.loads(json.dumps(dd.problems_payload(groups_of(*fs), days)))


# ---- the rule of the engine ----

def test_two_tools_with_one_advice_are_one_problem_even_without_shared_sessions():
    a, b = about('R01', 'read_file', ['s1', 's2']), about('R01', 'mcp:docs', ['s3'])
    d = groups_of(a, b)
    g, = d['groups']
    assert g['findings'] == [a['id'], b['id']] and g['advice'] == [dict(action=ADVICE, findings=[a['id'], b['id']])]
    assert g['members'] == [dict(id=b['id'], relation='independent', shared_sessions=0)]  # the advice is all that is claimed
    assert not any('coincidence' in x for x in g['alternative_explanations']) and g['mechanism_status'] == 'hypothesis'
    assert g['impact']['value'] == 1_000 and 'not added' in g['note']
    assert f"Also: {b['id']} R01 mcp:docs (same advice as the one before; sizes not added)" in op.render(d)


def test_another_advice_or_another_rule_stays_its_own_problem():
    first = about('R01', 'a', ['s1', 's2'])
    for other in (about('R01', 'b', ['s3'], action='Something else.'), about('R15', 'b', ['s3']),
                  about('R04', 'b', ['s3'], association='idle')):
        assert len(groups_of(first, other)['groups']) == 2, other['id']


def test_the_same_advice_is_stronger_than_sessions_alone_and_weaker_than_a_declared_relation():
    large, idle = about('R01', 'a', ['s1', 's2', 's3']), about('R04', 'x', ['s8', 's9'], association='idle')
    both = about('R01', 'b', ['s8'])  # the advice of the first problem, a session of the second
    d = groups_of(large, idle, both)
    assert [g['findings'] for g in d['groups']] == [[large['id'], both['id']], [idle['id']]]
    growing = about('R03', 'g', ['s4', 's5'], action='Find what rewrites the history.')
    tied = about('R01', 'c', ['s4'])  # R01 and R03 are declared as related
    d = groups_of(large, growing, tied)
    assert [g['findings'] for g in d['groups']] == [[large['id']], [growing['id'], tied['id']]]
    assert d['groups'][1]['members'][0]['relation'] == 'likely_associated'


def test_an_advice_stands_in_one_problem_and_the_relation_to_its_first_finding_stays_what_it_is():
    """Two tools with large results were in two problems, with the same sentence in both: each shared sessions with another finding."""
    idle = about('R04', 'x', ['s1', 's2', 's3'], qualifier='observed', association='idle', action='Batch related work.')
    children = about('R06', 'y', ['s7', 's8'], qualifier='observed', action='Compare both ways of working.')
    a, b = about('R01', 'a', ['s1', 's2']), about('R01', 'b', ['s8'])
    d = groups_of(idle, children, a, b)
    assert [g['findings'] for g in d['groups']] == [[idle['id'], a['id'], b['id']], [children['id']]]
    assert [m['relation'] for m in d['groups'][0]['members']] == ['shared_observation', 'independent']
    note = payload(idle, children, a, b)['problems'][0]['note']
    assert 'share sessions or ask for the same change' in note and 'does not show a shared cause' in note


def test_members_with_one_advice_stand_together_and_the_rest_keep_their_rank():
    s = ['s1', 's2', 's3', 's4']
    idle = about('R04', 'x', s, qualifier='observed', association='idle', action='Batch related work.')
    a, b = about('R01', 'a', s[:3]), about('R01', 'b', s[:1])
    unusual = about('R08', 'u', s[:2], action='Open the flagged sessions.')
    d = groups_of(idle, b, unusual, a)
    g, = d['groups']
    assert g['findings'] == [idle['id'], a['id'], b['id'], unusual['id']] == [g['primary'], *(m['id'] for m in g['members'])]
    assert [x['findings'] for x in g['advice']] == [[idle['id']], [a['id'], b['id']], [unusual['id']]]
    assert [f['id'] for f in d['findings']] == [idle['id'], a['id'], unusual['id'], b['id']]  # findings[] keeps the rank


# ---- what the pages get ----

def test_a_row_names_each_tool_and_each_keeps_its_own_size_mark_risk_limits_and_id():
    a, b = about('R01', 'read_file', ['s1', 's2'], value=49_000), about('R01', '$& {name}', ['s1'], value=472_000, level='inferred')
    d = payload(a, b)
    p, = d['problems']
    assert p['parts'] == [dict(action=ADVICE, findings=[a['id'], b['id']], headline=LARGE.replace('{name}', 'read_file and $& {name}'))]
    assert 'does not show a shared cause' in p['note'] and 'do not add' in p['note']
    one, two = d['findings']
    assert (one['relation'], one['relation_text'], two['relation'], two['relation_text']) == \
        ('primary', '', 'shared_observation', 'shares sessions only, same advice as the one before')
    for f, size, name in ((one, '49.0K', 'read_file'), (two, '472.0K', '$& {name}')):
        assert size in f['impact'] and f['risk'] == f'risk of {name}' and f['limitations'] == [f'limit of {name}'] and f['problem'] == p['id']
    assert one['evidence_level'] == 'observed' and two['evidence_level'] == 'inferred'
    many = payload(*(about('R01', f't{n}', ['s1'], share=0.9 - n / 10) for n in range(5)))['problems'][0]['parts'][0]
    assert many['headline'] == LARGE.replace('{name}', 't0, t1 and 3 more')
    alone = payload(a)
    assert alone['problems'][0]['note'] == '' and alone['findings'][0]['relation_text'] == ''


def test_the_limit_counts_problems_and_a_large_problem_keeps_every_id():
    wide = [about('R01', f'tool-{n:02}', ['s0']) for n in range(30)]
    alone = [about('R04', f'p{n}', [f'x{n}'], action=f'Advice {n}.', association='idle', share=0.01) for n in range(7)]
    d = payload(*wide, *alone)
    assert (d['total'], d['total_problems'], len(d['problems'])) == (37, 8, 5)
    big = next(p for p in d['problems'] if len(p['findings']) == 30)
    shown = [f['id'] for f in d['findings'] if f['problem'] == big['id']]
    assert shown == big['findings'][:dd.MAX_DETAILS] and len(big['members']) == 29  # every id, the details of the first
    assert len(d['findings']) == dd.MAX_DETAILS + 4


# ---- every surface ----

def written(tmp_path, *agents, calls):
    home = Home(tmp_path / 'root')
    for agent in agents:
        home.add(agent, calls)
    if set(agents) & set(INGESTED):
        home.ingest()
    return home


def demo_home(tmp_path, days, seed=7):
    home = Home(tmp_path / 'root')
    with home.world():
        assert demo.run(type('A', (), dict(out=str(home.home), seed=seed, days=days, anchor='now', now=NOW - 60, force=False))()) in (0, None)
    (home.home / 'tokenscope' / 'outcomes.jsonl').unlink()  # the dashboard never reads it: with it the scopes would differ
    return home


def large(session, start, *tools):
    """Three results over 20K estimated tokens of each tool, one after the other, in one session."""
    return [Call(0, session, NOW - start + 60 * i, tool=(what, None, 100_000)) for i, what in enumerate(t for t in tools for _ in range(3))]


def numbered(*sessions):
    return [replace(c, n=i, fresh=1000, read=5000, write=0, out=50) for i, c in enumerate(c for s in sessions for c in s)]


HOMES = {
    'demo': lambda t: demo_home(t, 5),
    'two tools, one advice': lambda t: demo_home(t, 16),
    'one advice of two problems': lambda t: demo_home(t, 30),
    'several agents': lambda t: written(t, 'hermes', *INGESTED, calls=scenario(3, sessions=5, calls=9)),
    'one finding': lambda t: written(t, 'hermes', calls=[replace(numbered([Call(0, 'a', NOW - 9000)])[0], out=None)]),
    'no calls': lambda t: written(t, 'hermes', calls=[]),
    'ties': lambda t: written(t, 'hermes', calls=numbered(large('a', 9000, 'shell', 'search'), large('b', 5000, 'search', 'shell'))),
    'one advice, other sessions': lambda t: written(t, 'hermes', calls=numbered(large('a', 9000, 'shell'), large('b', 5000, 'search'))),
    'more than five': lambda t: written(t, 'hermes', calls=scenario(1)),
}


def crowd(s):
    """A rule that finds more problems than any surface shows, one of them with more findings than a page shows in full."""
    return [*(about('R01', f'tool-{n:02}', ['z'], qualifier='observed') for n in range(12)),
            *(about('R09', f'p{n}', [f'x{n}'], action=f'Advice {n}.', qualifier='observed') for n in range(6))]


def is_for(name, doc, sizes):
    """That a home has what it is there for: else it would compare nothing."""
    parts = [a['findings'] for g in doc['groups'] for a in g['advice']]
    value = {f['id']: f['impact']['value'] for f in doc['findings']}
    return {'demo': lambda: sizes[0] >= 4 and len(sizes) > 1,
            'two tools, one advice': lambda: any(len(p) > 1 for p in parts),
            'one advice of two problems': lambda: any(len(p) > 1 for p in parts) and all(
                any(rule in {i[:3] for i in f['overlaps_with']} for f in doc['findings'] if f['rule'] == 'R01') for rule in ('R04', 'R06')),
            'several agents': lambda: sum(sizes) > 1 and len(doc['profiles']) == 4,
            'one finding': lambda: sizes == [1],
            'no calls': lambda: sizes == [],
            'ties': lambda: any(len(p) > 1 and len({value[i] for i in p}) == 1 for p in parts),
            'one advice, other sessions': lambda: any(m['relation'] == 'independent' for g in doc['groups'] for m in g['members']),
            'more than five': lambda: len(doc['groups']) > 5 and max(sizes) > dd.MAX_DETAILS}[name]()


def standalone(answers):
    tree = Tree()
    tree.feed((WEB / 'index.html').read_text(encoding='utf-8'))
    given = dict(tree=tree.at[0], script=(WEB / 'app.js').read_text(encoding='utf-8'), width=900, query='?token=t&days=7', steps=['open'],
                 payloads={r: answers.get(r, dict(status='error', issues=['not asked for here'])) for r in ('sources', *webdash.ROUTES)})
    run = subprocess.run([shutil.which('node'), str(ROOT / 'tests' / 'dashboard_dom.js')], input=json.dumps(given), capture_output=True,
                         encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout)
    said = out['texts']['open']['sec-look']
    assert said.strip() and 'could not be loaded' not in said and not re.search(r'undefined|NaN|\[object|\bnull\b', said), said
    return out['problems']


def tab_rows(tab, answer):
    tree = show_tab(tab, {'optimise': answer})['shown']['open']['tree']
    rows = next((n['kids'] for n in nodes(tree) if 'ts-opt' in n['attrs'].get('className', '')), [])
    return [re.findall(r'--explain ([RG]\d*-\w{6})', text(r)) for r in rows]


@pytest.mark.parametrize('name', HOMES)
def test_every_surface_shows_the_same_problems(name, tmp_path, monkeypatch):
    if name == 'more than five':
        monkeypatch.setattr(op, 'RULES', (*op.RULES, crowd))
    home = HOMES[name](tmp_path)
    # every surface with the same scope: all agents, 7 days, and no --claude-dir, which would be another one
    scope = ('--home', home.home, '--days', 7)
    doc = home.json('optimise', *scope, '--source', 'all', '--json')
    want = [(g['id'], g['findings']) for g in doc['groups'][:5]]
    found = {f['id']: f for f in doc['findings']}
    assert is_for(name, doc, [len(ids) for _, ids in want]), doc['groups']

    page = home.ask('dashboard optimise')
    for d in (page, home.ask('mcp recommendations')):
        assert [(p['id'], p['findings']) for p in d['problems']] == want
        assert [p['members'] for p in d['problems']] == [g['members'] for g in doc['groups'][:5]]
        assert (d['total'], d['total_problems']) == (len(doc['findings']), len(doc['groups']))
        details = [i for _, ids in want for i in ids[:dd.MAX_DETAILS]]
        assert [f['id'] for f in d['findings']] == details
        assert [(f['problem'], f['relation'], f['evidence_level']) for f in d['findings']] == \
            [(found[i]['group'], found[i]['group_relation'], found[i]['evidence_level']) for i in details]

    said = home.cli('optimise', *scope, '--source', 'all')
    blocks = [(re.search(r'G-\w{6}', b)[0], re.findall(r'^  Also: (\S+)', b, re.M)) for b in said.split('\nPROBLEM ')[1:]]
    assert blocks == [(g, ids[1:]) for g, ids in want]

    rows = [r for caption, table in Report(home.cli('report', *scope, '--stdout')).data['tables'].items() if 'problems' in str(caption) for r in table[1:]]
    assert [(r[0], r[-1].split()[-1]) for r in rows] == [(n, i) for n, (_, ids) in enumerate(want, 1) for i in ids]

    if not shutil.which('node'):
        pytest.skip('node not installed: the pages were not run')
    # a page names the ids it shows in full, then the problem itself when it holds more
    drawn = [[*ids[:dd.MAX_DETAILS], *([g] if len(ids) > dd.MAX_DETAILS else [])] for g, ids in want]
    routes = ('sources', 'recommendations', 'overview')
    assert standalone(dict({r: home.ask(f'dashboard {r}') for r in routes}, optimise=page)) == drawn
    for tab in ('web', 'desktop'):
        assert tab_rows(tab, dict(page, scope=dict(mode='profile', profile='default', combined_available=False))) == drawn, tab


def test_the_report_hides_the_project_of_every_finding_of_a_problem(tmp_path, monkeypatch):
    def rule(s):
        return [dict(about('R16', n, [f's{n}'], project='secret-app'), title=f'Usage changed (secret-app / {n})') for n in 'ab']
    monkeypatch.setattr(op, 'RULES', (rule,))
    home = written(tmp_path, 'hermes', calls=scenario(1))
    part = home.cli('report', '--home', home.home, '--stdout').split('<h2>Recommendations</h2>')[1].split('<h2>')[0]
    assert part.count('project hidden') == 2 and 'secret-app' not in part
    assert 'As above' in part and 'Same advice' in part and 'Main finding' in part


def test_mcp_stays_within_its_size_and_scrubs_every_title(tmp_path, monkeypatch):
    path = '/home/alice/secret/src/app.py'
    monkeypatch.setattr(op, 'RULES', (lambda s: [about('R01', f'{path}-{p}-{n} ' + 'x' * 200, [f's{p}'], action=f'{p} ' + 'long advice ' * 40)
                                                 for p in range(9) for n in range(40)],))
    d = written(tmp_path, 'hermes', calls=scenario(1)).ask('mcp recommendations')
    assert len(d['problems']) == 5 and 'alice' not in json.dumps(d) and re.search(r'and 3\d more', d['said'])
    assert {f['problem'] for f in d['findings']} == {p['id'] for p in d['problems']}  # fewer details, and some of each
