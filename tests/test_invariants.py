"""Rules that hold for every report, whatever it is about (#202; CONTRIBUTING.md, "Rules every report keeps").

1. No call vanishes: the recorded calls are the calls in the report plus the calls it says it left out, and why.
2. Reading the same files again changes nothing, before and after rows expire.
3. Every surface gives the same answer for the same agent and window.
4. Every agent is treated alike: the same work gives the same result, or a stated reason why not.
5. "Not checked" is never "none".
6. A count of rows is never more than the rows.
7. Different things stay different: folders with the same name, sessions with the same id.
8. A call dated later than the clock is in no period: no surface gives it another place than a call without a date.

Each test asks every surface in `synthetic_homes.SURFACES`: every command of the parser, MCP tool and dashboard route. A new one
is therefore tested from its first day. If a rule cannot hold for it, it needs a line, with the reason, in the table of that rule.

The homes are made from a seed, which a failure names. TOKENSCOPE_INVARIANT_SEEDS=N adds N larger random homes."""
import json
import os
import re
from dataclasses import replace

import pytest
import synthetic_homes as homes
from synthetic_homes import AGENTS, DAY, INGESTED, NOW, SURFACES, Home, scenario, with_trouble

EXTRA = int(os.environ.get('TOKENSCOPE_INVARIANT_SEEDS', '0'))  # read here: conftest.py clears it for the tests themselves
SEEDS = [1, *range(100, 100 + EXTRA)]


def work(seed):
    """Seed 1 is the small home every pull request checks. The others are larger and differ in shape."""
    return scenario(seed) if seed == 1 else scenario(seed, sessions=3 + seed % 6, calls=6 + seed % 13, days=2 + seed % 5)


# Not a report of recorded calls. Everything else in SURFACES is.
_TASKS = 'about tasks the user recorded with their results, none of which a home of plain calls has'
_WRITES = 'records or changes something, reports nothing'
_SERVES = 'a server; what it answers is asked directly'
NOT_REPORTS = {f'cli {name}': why for why, names in {
    _TASKS: ('outcomes', 'counterfactual', 'route simulate', 'route recommend', 'experiment list', 'experiment report', 'eval compare', 'eval list',
             'compress-experiment plan', 'compress-experiment report', 'compress-experiment list', 'task show'),
    _WRITES: ('handoff', 'demo', 'experiment start', 'experiment decide', 'experiment link', 'experiment stop', 'task define', 'task bind', 'task unbind', 'outcome record',
              'outcome run', 'outcome set-profile', 'record', 'eval run', 'compress-experiment run', 'ingest otlp', 'ingest claude-code', 'ingest codex', 'ingest opencode',
              'init', 'hook'),
    _SERVES: ('otlp-receiver', 'dashboard', 'mcp'),
    'settings': ('alert',),
    'the rows of one task or session as they are stored': ('context inspect', 'task inspect', 'task export'),
    'the same report under its other spelling': ('optimize',),
    'one line about the session that Claude Code names on standard input (tests/test_statusline.py)': ('statusline',),
    'checks a Hermes pilot day against its own rules (tests/test_pilot_check.py)': ('pilot-check',),
}.items() for name in names}
REPORTS = [s for s in SURFACES if s not in NOT_REPORTS]
every_report = pytest.mark.parametrize('surface', REPORTS)
every_seed = pytest.mark.parametrize('seed', SEEDS)


@pytest.fixture(scope='module')
def home(tmp_path_factory):
    """home(name, build): the home `build` makes, made once per worker and only read by the tests that share it."""
    made = {}

    def get(name, build):
        if name not in made:
            made[name] = build(Home(tmp_path_factory.mktemp('home') / 'root'))
        return made[name]
    return get


def everything(seed, trouble=True):
    """Every agent did the same work. With `trouble`, some of its calls are of the kinds that get lost."""
    calls = with_trouble(work(seed), seed) if trouble else work(seed)

    def build(h):
        for agent in AGENTS:
            h.add(agent, calls)
        h.ingest()
        h.calls = calls
        return h
    return build


def shown(h, surface, agent=None):
    """What a surface answers. The dashboard is one page: above every figure it shows whether the calls behind them are all there."""
    doc = h.once(surface, agent)
    return dict(doc, page=h.once('dashboard trust', agent)) if surface.startswith('dashboard ') else doc


def walk(doc, path=''):
    """(path, value) of everything in a document that is not a container, except how many `seconds` it took to make."""
    if isinstance(doc, (dict, list)):
        for k, v in doc.items() if isinstance(doc, dict) else enumerate(doc):
            if k != 'seconds':
                yield from walk(v, f'{path}.{k}' if path else str(k))
    else:
        yield path, doc


# ---- 1. No call vanishes -----------------------------------------------------------------------------------------------

def _sessions(d):
    return sum(s['calls'] for s in d['sessions']) + (d.get('unattributed') or dict(calls=0))['calls']


def _with_left_out(d, calls):
    return calls + d['failed_calls_left_out'] + d['other_attempts_left_out']


def _each_session(d):
    """Those of every session, and once for each ledger the calls that name none."""
    found = [x['session'] for x in d['sessions'].values()]
    return sum(s['calls'] for s in found) + sum({s['profile']: s['calls_without_session'] for s in found}.values())


def _by_profile(d):
    """The answers of `explain_session` with the ledger name the other surfaces use. No profile here is a second Hermes one."""
    return dict(sessions={i: dict(session=dict(x['session'], profile='default' if x['session']['agent'] == 'hermes' else f"agent:{x['session']['agent']}",
                                               cache_rebuilds=x['session']['rebuilds']['count'], cache_write_unknown_calls=x['session']['rebuilds']['unknown_calls']))
                          for i, x in d['sessions'].items()})


# surface -> the calls it accounts for: those it shows and those it says it left out. Without an entry: `calls` at the top.
COUNT = {
    'cli stats': lambda d: d['requests'],
    'cli doctor': lambda d: d['measurement_health']['observed_rows'],
    'cli projects': lambda d: d['total']['calls'],
    'cli sessions': _sessions, 'dashboard sessions': _sessions, 'mcp expensive_sessions': _sessions,
    'cli session': _each_session, 'mcp explain_session': lambda d: _each_session(_by_profile(d)),
    'cli trend': lambda d: sum(b['calls'] or 0 for b in d['buckets']),
    'dashboard trend': lambda d: sum(b['calls'] or 0 for b in d['buckets']),
    'cli latency': lambda d: d['total']['calls'] + d['total']['other_attempts'] + d['total']['failed_attempts']['attempts'] + (
        d.get('auxiliary_calls_left_out') or 0),
    'cli profile': lambda d: _with_left_out(d, d['calls']),
    'cli optimise': lambda d: _with_left_out(d['coverage'], d['coverage']['calls']),
    'cli history': lambda d: sum(x['calls'] or 0 for x in d['daily']),
    'cli health': lambda d: sum(x['observed_rows'] for x in d['ledgers']),
    'cli export': lambda d: len(d['rows']),
    'cli report': lambda d: next(v for k, v in d['headline'].items() if k.startswith('recorded calls')),
    'cli share': lambda d: sum(d['ledger_rows'].values()),
    'dashboard overview': lambda d: d['week']['calls'],
    'dashboard trust': lambda d: d['data_trust']['calls'],
    'dashboard health': lambda d: sum(int(n) for title, _ in d['sections'] for n in re.findall(r': (\d+) calls', title)),
    'mcp usage_summary': lambda d: d['totals']['calls'],
    'mcp cache_efficiency': lambda d: d['totals']['calls'],
    'mcp compare_agents': lambda d: sum(a['calls'] for a in d['agents'].values()),
}
# These print no number of calls. They still have to say that calls without a time are in none of their figures.
NO_COUNT = {
    'cli tools': 'counts tool results', 'dashboard tools': 'counts tool results',
    'cli waste': 'lists findings', 'dashboard waste': 'lists findings', 'mcp context_waste': 'lists findings',
    'dashboard optimise': 'lists findings', 'dashboard recommendations': 'lists findings', 'mcp recommendations': 'lists findings',
    'cli windows': 'weighted units per window', 'dashboard windows': 'weighted units per window', 'cli check': 'limits on weighted units',
    'cli budgets': 'limits on weighted units', 'cli whatif': 'simulated units', 'cli cache-sim': 'simulated questions',
    'cli compress-audit': 'compressions', 'cli diagnose': 'units and context sizes',
    'cli composition': 'parts of the prompt; `support` says how many calls it could not place', 'dashboard composition': 'as `cli composition`',
    'cli anomalies': 'scores days', 'dashboard anomalies': 'scores days',
}
ONE_CALL = {
    'cli context': 'the last call of the newest chat', 'dashboard context': 'the last call of each open chat',
    'cli status': 'whether the observer runs', 'cli cachebust': 'pairs of calls that follow each other in one session',
}


def said_undated(doc):
    """The number of calls the document says have no usable start time: a field for them, or a sentence with the number."""
    found = [v for k, v in walk(doc) if 'undated' in k.rsplit('.', 1)[-1] and isinstance(v, int)]
    texts = [v for _, v in walk(doc) if isinstance(v, str) and re.search(r'start time|undated', v)]
    return max([0, *found, *(int(n.replace(',', '')) for t in texts for n in re.findall(r'\b\d[\d,]*\b', t)[:1])])


def expected(h, surface):
    """(calls of the window, calls without a time) that the ledgers behind a surface hold, from the scenario."""
    agents = ('hermes',) if surface.removeprefix('cli ') in homes.ONE_LEDGER else AGENTS
    calls = [c for a in agents for c in homes.possible(h.calls, a) if c.at is not None or a == 'hermes']  # ingest refuses the others
    first = NOW - DAY if surface == 'cli today' else 0
    last = NOW // DAY * DAY if surface == 'cli history' else NOW  # it says that today is left out
    return sum(c.at is not None and first <= c.at < last for c in calls), sum(c.at is None for c in calls)


@every_seed
@every_report
def test_1_every_recorded_call_is_in_the_report_or_said_to_be_left_out(home, seed, surface):
    if surface in ONE_CALL:
        return
    h = home(f'trouble {seed}', everything(seed))
    docs = [shown(h, surface, a) for a in (AGENTS if surface == 'dashboard sessions' else [None])]  # it lists the ten heaviest, of how many
    dated, undated = expected(h, surface)
    count = dated if surface in NO_COUNT else sum(map(COUNT.get(surface, lambda d: d['calls']), docs))
    said = sum(map(said_undated, docs))
    assert count in (dated, dated + undated), f'{surface} accounts for {count} of {dated} calls (seed {seed})'
    assert count == dated + undated or said == undated, (
        f'{surface} leaves out {undated} call(s) without a start time and says {said} (seed {seed})')


@pytest.mark.parametrize('agent', INGESTED)
def test_1_an_ingest_accounts_for_every_call_in_the_files(tmp_path, agent):
    calls = homes.possible(with_trouble(work(1), 1), agent)
    said = Home(tmp_path / 'root').add(agent, calls).ingest(agent)[agent]
    assert said['calls'] + sum(said['skipped'].values()) == len(calls), said


def history(h, days=180):
    """{day: its line in `history --daily`}."""
    return {d['day']: d for d in h.ask('cli history', days=days)['daily']}


@pytest.mark.parametrize('days', [2, 9, 40])
@pytest.mark.parametrize('agent', AGENTS)
def test_1_a_call_that_arrives_late_is_counted_or_its_day_says_so(tmp_path, agent, days):
    """Six calls are read on their day and two more of that day `days` days later, when its rows have expired (7 days) or its
    history is closed (35 days), and the agent has deleted the first files. The two are fewer than were counted before: that must
    not hide them."""
    calls = scenario(3, sessions=1, calls=8, days=1)
    h = Home(tmp_path / 'root').add(agent, calls[2:])
    h.ingest()
    for step in [d for d in (1, 8, 9, 37, 40) if d <= days]:  # as in daily use: expired rows go, old days are closed
        h.now = NOW + step * DAY
        h.ingest()
    h.now = NOW + days * DAY
    before = history(h)
    assert sum(d['calls'] or 0 for d in before.values()) == 6
    if agent != 'hermes':
        lose(h, agent, 'missing')
    h.add(agent, [replace(c, session='late') for c in calls[:2]])
    skipped = h.ingest().get(agent, {}).get('skipped', {})
    h.ingest()
    after = history(h)
    counted = sum(d['calls'] or 0 for d in after.values())
    marked = any(after[k]['partly_recorded'] != before[k]['partly_recorded'] for k in after)
    assert counted == 8 or marked or sum(skipped.values()) >= 2, (
        f'2 {agent} calls came {days} days late: the history counts {counted} of 8, marks no day, and the ingest says {skipped}')


# ---- 2. Reading again changes nothing ----------------------------------------------------------------------------------

READ_AGAIN = re.compile(r'last_successful_ingestion_at|duplicate|\.bytes$')  # when and how it was read, not what was recorded


@pytest.mark.parametrize('agent', INGESTED)
def test_2_reading_the_same_files_again_changes_no_report(tmp_path, agent):
    """Now, when the rows have expired (7 days) and when the days of the history are closed (35 days)."""
    h = Home(tmp_path / 'root').add(agent, scenario(2, sessions=2))
    wrong = []
    for days in (0, 8, 28):
        h.forward(days)
        h.ingest()
        first = {s: dict(walk(h.ask(s, days=90))) for s in REPORTS}
        h.ingest()
        for s in REPORTS:
            a, b = first[s], dict(walk(h.ask(s, days=90)))
            changed = [k for k in {**a, **b} if a.get(k) != b.get(k) and not READ_AGAIN.search(k)]
            if changed:
                k = min(changed, key=lambda k: (not k.endswith('calls'), len(k)))
                wrong.append(f'{(h.now - NOW) / DAY:.0f} days on, {s} {k}: {a.get(k)} -> {b.get(k)}')
    assert not wrong, f'{len(wrong)} answers changed when the same {agent} files were read again:\n' + '\n'.join(wrong[:8])


@pytest.mark.parametrize('agent', INGESTED)
def test_2_the_history_of_a_day_stays_when_its_rows_expire(tmp_path, agent):
    h = Home(tmp_path / 'root').add(agent, scenario(2, sessions=2))
    h.ingest()
    seen = []
    for days in (1, 7, 7, 20, 1):  # up to day 36; on the first day today's calls would not be in it yet
        h.forward(days)
        for _ in range(2):
            h.ingest()
            seen.append(sum(d['calls'] or 0 for d in history(h).values()))
    assert set(seen) == {12}, seen


@pytest.mark.parametrize('agent', INGESTED)
def test_2_a_call_in_two_files_is_one_call(tmp_path, agent):
    """A resumed transcript, an archived rollout and the database of a second release channel repeat what was there."""
    calls = scenario(2, sessions=2)
    h = Home(tmp_path / 'root').add(agent, calls)
    h.ingest()
    before = h.ask('cli models')
    h.add(agent, calls, copy='-copy')
    h.ingest()
    assert (h.rows(f'agent:{agent}'), h.ask('cli models')) == (len(calls), before)


def test_2_a_hook_that_runs_twice_records_one_call(tmp_path):
    calls = scenario(2, sessions=2)
    h = Home(tmp_path / 'root').add('hermes', calls)
    before = h.ask('cli models')
    assert (h.add('hermes', calls).rows(), h.ask('cli models')) == (len(calls), before)


# ---- 3. Every surface agrees -------------------------------------------------------------------------------------------

def _waste(findings):
    return {f['kind']: (f['count'], f['tokens']) for f in findings}


def _largest_tool(d):
    return max(((t['reread_tokens'], t['calls'], t['result_tokens']) for t in d['tools']), default=None)


def _rules(d):
    return sorted(f['id'] for f in d['findings'])


def _entries(d):
    """What a list of sessions says of each: the same figures wherever it is shown."""
    keep = ('session', 'profile', 'model', 'calls', 'failed_calls', 'weighted', 'weighted_bounds', 'weighted_unknown_rows', 'peak_prompt_tokens',
            'first_call', 'last_call', 'cache_rebuilds', 'cache_write_unknown_calls', 'delegated')
    return sorted(({k: s[k] for k in keep} for s in d['sessions']), key=lambda s: (s['profile'], s['session']))


def _html(label):
    return lambda d: next(v for k, v in d['headline'].items() if re.search(label, k))


def _days(d):
    return [(x['day'], x['metrics']['calls']['value']) for x in d['days']]


def _parts(d):
    return [(s['source'], s['sessions'], s['components'], s['unexplained'], s['largest_request']) for s in d['sources']]


# fact -> surface -> how to read it there. Every surface that shows the fact must show the same one.
FACTS = {
    'calls': {
        **{s: COUNT.get(s, lambda d: d['calls']) for s in (
            'cli models', 'cli week', 'cli projects', 'cli sessions', 'cli session', 'cli trend', 'cli latency', 'cli profile', 'cli optimise', 'cli export',
            'cli report', 'mcp usage_summary', 'mcp cache_efficiency', 'mcp expensive_sessions', 'dashboard overview', 'dashboard models',
            'dashboard sessions', 'dashboard trend', 'dashboard trust')},
        'mcp compare_agents': lambda d, agent: d['agents'][agent]['calls'] if agent else sum(a['calls'] for a in d['agents'].values())},
    'calls of the last 24 hours': {'cli today': lambda d: d['calls'], 'dashboard overview': lambda d: d['today']['calls']},
    'weighted units': {
        'cli models': lambda d: d['weighted'], 'cli week': lambda d: d['weighted'], 'cli projects': lambda d: d['total']['weighted'],
        'cli trend': lambda d: sum(b['weighted'] or 0 for b in d['buckets']), 'cli profile': lambda d: d['weighted'],
        'cli optimise': lambda d: d['observed']['weighted_units'], 'cli check': lambda d: d['rules'][0]['observed'],
        'cli windows': lambda d: d['routes']['anthropic']['week']['used'], 'cli report': _html('^weighted units'),
        'dashboard overview': lambda d: d['week']['weighted'], 'dashboard models': lambda d: d['weighted'],
        'dashboard trend': lambda d: sum(b['weighted'] or 0 for b in d['buckets']),
        'dashboard windows': lambda d: d['routes']['anthropic']['week']['used'], 'mcp usage_summary': lambda d: d['totals']['weighted']},
    'calls of unknown usage': {
        'cli models': lambda d: d['weighted_unknown_rows'], 'cli week': lambda d: d['unknown_usage_calls'],
        'cli projects': lambda d: d['total']['unknown_usage_rows'], 'cli report': _html('unknown usage'),
        'cli optimise': lambda d: d['coverage']['unknown_usage_calls'] + d['coverage']['unknown_usage_calls_left_out'],
        'dashboard overview': lambda d: d['week']['unknown_usage_calls'], 'dashboard models': lambda d: d['weighted_unknown_rows'],
        'dashboard trust': lambda d: d['data_trust']['unknown_usage_calls'], 'mcp usage_summary': lambda d: d['totals']['unknown_usage_calls']},
    'usage of each session': {
        'cli sessions': _entries, 'dashboard sessions': _entries, 'cli session': lambda d: _entries(dict(sessions=[x['session'] for x in d['sessions'].values()])),
        'mcp explain_session': lambda d: _entries(dict(sessions=[x['session'] for x in _by_profile(d)['sessions'].values()]))},
    'tool results': {
        'cli tools': lambda d: d['tool_results'], 'cli profile': lambda d: d['consumers']['tool_results'],
        'cli optimise': lambda d: d['coverage']['tool_results'], 'dashboard tools': lambda d: d['tool_results']},
    'largest tool': {
        'cli tools': _largest_tool, 'cli week': _largest_tool, 'cli profile': lambda d: _largest_tool(d['consumers']), 'dashboard tools': _largest_tool},
    'waste': {
        'cli waste': lambda d: _waste(d['findings']), 'cli week': lambda d: _waste(d['waste']), 'cli profile': lambda d: _waste(d['waste']['findings']),
        'dashboard waste': lambda d: _waste(d['findings']), 'mcp context_waste': lambda d: _waste(d['findings'])},
    'recommendations': {
        'cli optimise': _rules, 'dashboard optimise': _rules, 'mcp recommendations': _rules,
        'cli report': lambda d: sorted(r[-1].split()[-1] for k, rows in d['tables'].items() if 'findings' in k for r in rows[1:])},
    'kinds of waste with advice': {
        'cli waste': lambda d: sorted({f['kind'] for f in d['findings']} - {'unreferenced_large_results_heuristic'}),
        'dashboard recommendations': lambda d: sorted({r['kind'] for r in d['recommendations']} - {'tool_reread', 'model_concentration'})},
    'size of the newest chat': {
        'cli context': lambda d: d['context_tokens'], 'dashboard context': lambda d: d['context_tokens'],
        'mcp context_waste': lambda d: (d['context'] or dict(context_tokens=None))['context_tokens']},
    'parts of the prompt': {'cli composition': _parts, 'dashboard composition': _parts},
    'unusual days': {'cli anomalies': _days, 'dashboard anomalies': _days},
}
# Shown in one place only, so there is nothing to compare. A surface in neither table fails the test below.
ONLY_HERE = {
    **dict.fromkeys(('cli stats', 'cli status', 'cli doctor', 'cli diagnose', 'cli cachebust'), 'one ledger, over all time'),
    'cli health': 'every ledger, over all time', 'dashboard health': 'the lines of `cli health`',
    'cli history': 'whole days, today left out', 'cli compress-audit': 'compressions',
    'cli whatif': 'a simulation', 'cli cache-sim': 'a simulation', 'cli budgets': 'limits to copy',
    'cli share': 'the counts of `optimise` without names',
}


def test_3_every_report_is_compared_with_another_or_says_why_not():
    compared = {s for surfaces in FACTS.values() for s in surfaces}
    assert (sorted(set(REPORTS) - compared - set(ONLY_HERE)), sorted(compared & set(ONLY_HERE))) == ([], [])


@every_seed
@pytest.mark.parametrize('agent', [None, *AGENTS])
@pytest.mark.parametrize('fact', FACTS)
def test_3_every_surface_gives_the_same_answer(home, seed, agent, fact):
    h = home(f'trouble {seed}', everything(seed))
    answers = {}
    for surface, read in FACTS[fact].items():
        if surface == 'dashboard sessions' and agent is None:
            continue  # it lists the ten heaviest, and says of how many
        doc = h.once(surface, agent)
        try:
            answer = read(doc, agent) if surface == 'mcp compare_agents' else read(doc)
        except (KeyError, StopIteration):
            answer = f"no answer {doc.get('issues', '')}"
        if fact == 'weighted units' and isinstance(answer, (int, float)):  # sums of rounded days, and one float
            answer = next((a for a in answers if isinstance(a, int) and abs(a - answer) <= 8), round(answer))
        answers.setdefault(answer if isinstance(answer, (int, str)) else json.dumps(answer), []).append(surface)
    assert len(answers) == 1, f'{fact} of {agent or "all agents"} (seed {seed}): ' + '; '.join(f"{', '.join(s)}: {a}" for a, s in answers.items())


# ---- 4. Every agent is treated alike -----------------------------------------------------------------------------------

_NAMES = re.compile(r'agent:(?:claude-code|codex|opencode)|\b(?:claude-code|codex|opencode|hermes|default)\b')


def plain(doc):
    """A document without names: what is left is its numbers, its fields and how many entries its lists have."""
    if isinstance(doc, dict):
        return {_NAMES.sub('@', str(k)): plain(v) for k, v in doc.items()}
    if isinstance(doc, list):
        return sorted((plain(x) for x in doc), key=lambda x: json.dumps(x, sort_keys=True))
    return '*' if isinstance(doc, str) else doc


# Why an agent may differ from Hermes: (agents, fields by path, entries of a list by content, the reason, which the user is told).
ALLOWED = [
    (('claude-code', 'codex'), r'duration|latency|ended_at|last_completion_at|idle|by_cause|gap_s|flagged_sessions|rank$', r'idle_gap|1 idle rebuild|\bR04\b',
     'no request end is recorded, so the length of a gap is unknown, and with it what ranks before the rest (`idle_gap_rebuilds_unknown`, capability `total_duration`)'),
    (('claude-code',), r'^one_m_below_160k', None, 'transcripts do not name the 1M-context variant: `unknown` in `whatif`'),
    (('claude-code',), r'reasoning', None, 'transcripts do not report reasoning tokens apart: counted as not reported'),
    (('codex',), r'^tasks|turn_id', None, 'Codex names the turn of a call, the others only its session'),
    (('codex',), r'\.read_again\.', r'repeated_file_reads|\bR02\b', 'Codex has no whole-file read tool (`capabilities`; `read_again.reason` in `session`)'),
    (INGESTED, r'last_successful_ingestion_at|brought_up_to_date_at|^updates$|rows_sampled|capabilities\.@\.reasons|^notes|\.bytes$', None,
     'how the rows came here, when an ingest last read the files (Hermes has none to read), and the reasons themselves'),
    (INGESTED, r'prompt_start', None, 'Hermes does not record what a session starts with (`support.prompt_start.reason`)'),
    (('codex', 'opencode'), r'capture\.(sessions|missing_tokens)', None,
     'only these two keep a total of their own to compare the calls with; the others are always `not_checked` (docs/measurement.md)'),
    (INGESTED, r'limits\.retention_seconds$', None, 'calls read from an agent\'s files are kept for 90 days, others for 7 (docs/sdk.md)'),
    (INGESTED, r'^calls_not_read', None, 'only Hermes keeps messages that `cache-sim` reads, and it says which calls it did not read'),
    (INGESTED, r'(^|\.)main$', None, 'the main chat is the one of the default Hermes profile'),
]


def without(doc, agent, path=''):
    """The document less what `ALLOWED` lets differ for this agent."""
    rules = [(fields, entries) for agents, fields, entries, _ in ALLOWED if agent in agents]
    if isinstance(doc, dict):
        paths = {k: f'{path}.{_NAMES.sub("@", str(k))}'.lstrip('.') for k in doc}
        return {k: without(v, agent, paths[k]) for k, v in doc.items() if not any(f and re.search(f, paths[k]) for f, _ in rules)}
    if isinstance(doc, list):
        return [without(x, agent, path) for x in doc if not any(e and re.search(e, json.dumps(x)) for _, e in rules)]
    return doc


def difference(a, b):
    """The paths at which two plain documents differ, with both values."""
    x, y = dict(walk(a)), dict(walk(b))
    return [f'{k}: {x.get(k, "nothing")} and {y.get(k, "nothing")}' for k in {**x, **y} if x.get(k, '') != y.get(k, '')]


@every_seed
@every_report
def test_4_the_same_work_gives_the_same_report_for_every_agent(home, seed, surface):
    h = home(f'clean {seed}', everything(seed, trouble=False))
    if surface == 'mcp compare_agents':
        docs = {a: h.once(surface)['agents'].get(a, {}) for a in AGENTS}
    else:
        docs = {a: h.once(surface, a) for a in AGENTS}
    wrong = {a: difference(plain(without(docs['hermes'], a)), plain(without(docs[a], a))) for a in INGESTED}
    assert not any(wrong.values()), f'{surface} (seed {seed}), Hermes and the same work of ' + '; '.join(
        f"{a}: {len(d)} fields differ, {', '.join(d[:3])}" for a, d in wrong.items() if d)


# ---- 5. "Not checked" is never "none" ----------------------------------------------------------------------------------

SAYS = re.compile(r"(?i)\b(not|no|cannot|could|missing|unread|unreadable|incomplete|partial|unavailable|unknown|insufficient|error)\b")


def shrunk(before, after):
    """Numbers and lists that got smaller, by path. An entry of a list is not followed: another may have taken its place."""
    def sizes(doc, path=''):
        if isinstance(doc, dict):
            for k, v in doc.items():
                if k != 'seconds':
                    yield from sizes(v, f'{path}.{k}' if path else str(k))
        elif isinstance(doc, list):
            yield path + '[]', len(doc)
        elif isinstance(doc, (int, float)) and not isinstance(doc, bool):
            yield path, doc
    if set(after) == {'said'} != set(before):
        return ['no answer at all']
    a, b = dict(sizes(before)), dict(sizes(after))
    return [f'{k}: {v} -> {b[k]}' for k, v in a.items() if k in b and abs(b[k]) < abs(v)]


def new_words(before, after):
    """What the second document says is missing and the first did not, in a sentence or in a field for it (`unreadable_ledgers`,
    `unmatched_sessions`). The label of a session without a project alone says nothing about, say, tool results."""
    old = set(walk(before))
    new = [(k, v) for k, v in walk(after) if (k, v) not in old and not str(v).startswith('unmatched')]
    return [(k, v) for k, v in new if v is None and k.startswith('ledger_rows')  # `share`: the rows of this ledger are unknown
            or v and (re.search('unread|missing|incomplete|not_read|not_checked|unmatched', k) or isinstance(v, str) and SAYS.search(v))]


def lose(h, agent, how):
    """The agent's own records are gone or cannot be read. Its ledger is still there."""
    path = {'hermes': h.home / 'state.db', 'opencode': h.dirs['opencode'] / 'opencode.db'}.get(agent) or h.dirs[agent]
    for file in [path] if path.is_file() else sorted(path.rglob('*.jsonl')):
        if how == 'missing':
            file.unlink()
        else:
            file.write_bytes(b'\0 not what it was \xff' * 400)


LOST = [('hermes', 'missing'), ('claude-code', 'missing'), ('claude-code', 'unreadable'), ('codex', 'unreadable'), ('opencode', 'unreadable')]
if EXTRA:
    LOST = [(a, how) for a in AGENTS for how in ('missing', 'unreadable')]


@pytest.mark.parametrize('agent,how', LOST)
@every_report
def test_5_a_report_says_when_it_could_not_read_a_source(home, surface, agent, how):
    def build(h):
        lose(everything(1, trouble=False)(h), agent, how)
        return h
    before = home('clean 1', everything(1, trouble=False)).once(surface)
    after = home(f'{agent} {how}', build).once(surface)
    less = shrunk(before, after)
    assert not less or new_words(before, after), f'the records of {agent} are {how}; {surface} shows less and does not say why: {", ".join(less[:4])}'


@every_report
def test_5_a_report_says_when_a_ledger_could_not_be_read(home, surface):
    def build(h):
        everything(1, trouble=False)(h)
        for name in ('default', 'agent:codex'):
            path = h.ledger(name)
            for extra in ('-wal', '-shm'):
                path.with_name(path.name + extra).unlink(missing_ok=True)
            path.write_bytes(b'not a database' * 400)
        return h
    before = shown(home('clean 1', everything(1, trouble=False)), surface)
    try:
        after = shown(home('damaged ledgers', build), surface)
    except AssertionError as refused:  # the command failed, and said why on standard error
        assert SAYS.search(refused.args[0][2])
        return
    less = shrunk(before, after)
    assert not less or new_words(before, after), f'two ledgers cannot be read; {surface} shows less and does not say why: {", ".join(less[:4])}'


@pytest.mark.parametrize('agent', AGENTS)
@pytest.mark.parametrize('surface', [s for s in REPORTS if s.startswith('cli ') and any(
    '--source' in a.option_strings for a in homes.COMMANDS[s[4:]]._actions)])
def test_5_a_report_says_which_sources_it_was_not_asked_to_read(home, surface, agent):
    """`--source` has a default. A report on an agent whose data the default leaves out must not look like an empty one."""
    h = home('clean 1', everything(1, trouble=False))
    asked, default = h.once(surface, agent), h.ask(surface, agent, source='')
    less = shrunk(asked, default)
    assert not less or new_words(asked, default), f'{surface} --profile {agent} without --source shows less and does not say why: {", ".join(less[:4])}'


@pytest.mark.parametrize('agent', AGENTS)
def test_5_calls_that_an_agent_never_records_are_not_called_complete(home, agent):
    """What an agent never records, `health` lists as a capability it lacks. No report may then say `no_known_gaps` and leave it at
    that: `capture`, beside it, has to say that whether every call was recorded is not checked (docs/measurement.md)."""
    h = home('clean 1', everything(1, trouble=False))
    can = h.once('cli health', agent)['capabilities'][agent]
    lacks = [k for k in ('token_usage', 'failed_calls') if can[k] == 'unavailable' or f'{k}: a lower bound' in can.get('reasons', '')]
    trust = {s: h.once(s, agent).get('data_trust', {}) for s in REPORTS}
    calm = [s for s, t in trust.items() if t.get('state') == 'no_known_gaps' and not re.search('not_checked|known_gap', json.dumps(t.get('capture')))]
    assert not (lacks and calm), f'{agent} never records all of {lacks}, but `data_trust` is no_known_gaps and no more in {", ".join(calm)}'


# ---- 6. A count of rows is never more than the rows --------------------------------------------------------------------

ROWS = re.compile(r'(^|[._])(rows|calls|requests)$')


@every_seed
@every_report
def test_6_no_count_of_rows_is_more_than_the_rows(home, seed, surface):
    """Four agents recorded the same work, so every call has a possible duplicate in three other ledgers."""
    h = home(f'clean {seed}', everything(seed, trouble=False))
    rows = sum(h.ledgers().values())
    more = [f'{k} = {v}' for k, v in walk(h.once(surface)) if ROWS.search(k) and isinstance(v, (int, float)) and v > rows]
    assert not more, f'{surface}: the ledgers hold {rows} rows (seed {seed}), but {", ".join(more[:4])}'


# ---- 7. Different things stay different --------------------------------------------------------------------------------

def mixed(change=lambda part, c: {}, ingested=INGESTED, subagents=False, priced=False, named=False):
    """Three pieces of work, two in the default profile and one in another. `change` gives two of them the same name for something.
    With `subagents`, each piece is the work of the subagents of one session. With `priced`, the models have prices, only the
    state.db says which model a session used (with `named`, the calls do too), and the last piece used the other one."""
    other = {'model-a': 'model-b', 'model-b': 'model-a'}

    def build(h):
        parts = [[replace(c, session=f's{i}-{c.session}', cwd=f'/work/{i}/{"abc"[i]}-project', n=c.n + 100 * i, at=c.at + i)
                  for c in scenario(4 + i, sessions=2)] for i in range(3)]
        parts = [[replace(c, **change(i, c)) for c in part] for i, part in enumerate(parts)]
        if subagents:
            parts = [[replace(c, parent=f'{c.session[:2]}-parent') for c in part] for part in parts]
        if priced:
            parts = [[replace(c, named=named, model=other[c.model] if i == 2 else c.model) for c in part] for i, part in enumerate(parts)]
            (h.home / 'tokenscope').mkdir()
            (h.home / 'tokenscope' / 'limits.json').write_text('{"multipliers": {"model-a": 5, "model-b": 0.5}}', encoding='utf-8')
        h.add('hermes', parts[0] + parts[1]).add('hermes', parts[2], profile='second')
        for agent in ingested:
            h.add(agent, sum(parts, []))
        h.ingest()
        return h
    return build


SAME = {
    'folder name': lambda i, c: dict(cwd=f'/work/{i}/project') if i < 2 else {},
    'folder name but for its case': lambda i, c: dict(cwd=f'/work/{("project", "Project")[i]}') if i < 2 else {},
    'session id in two profiles': lambda i, c: dict(session=f's0-session-4-{c.session[-1]}') if i == 2 else {},
}
for what in ('session id of subagents in two profiles', 'session id of models with a price in two profiles'):
    SAME[what] = SAME['session id in two profiles']
if os.name == 'nt':
    del SAME['folder name but for its case']  # one folder there


@pytest.mark.parametrize('same', SAME)
@every_report
def test_7_a_shared_name_changes_no_number(home, surface, same):
    """The numbers of a report must not depend on what two different folders or sessions are called."""
    ingested = () if same.startswith('session') else INGESTED  # they have no profiles: there, one id is one session
    subagents, priced = 'subagents' in same, 'price' in same
    different = home(f'different {ingested} {subagents} {priced}', mixed(ingested=ingested, subagents=subagents, priced=priced))
    alike = home(same, mixed(SAME[same], ingested, subagents, priced))
    if surface == 'mcp explain_session' and same.startswith('session'):  # it may not name a profile, so it refuses to choose and gives no number
        twice = [d for d in alike.once(surface)['sessions'].values() if d['session'] is None]
        assert twice and all(d['reason'] == '2 sessions have this id' and len(d['candidates']) == 2 for d in twice)
        return
    wrong = difference(plain(different.once(surface)), plain(alike.once(surface)))
    assert not wrong, f'{surface} changes when two things have the same {same}: {", ".join(wrong[:4])}'


# Reports that show what one ledger holds, or keep it that way.
AS_RECORDED = {
    **dict.fromkeys(('cli doctor', 'cli diagnose', 'cli cachebust'), 'one ledger as it is; `diagnose` takes a state.db with --state-db'),
    'cli export': 'the rows as they are', 'dashboard sessions': 'the calls of a session as they are',
}


@pytest.mark.parametrize('surface', [s for s in REPORTS if s not in AS_RECORDED])
def test_7_it_does_not_matter_whether_the_call_or_the_state_db_names_the_model(home, surface):
    same = 'session id of models with a price in two profiles'
    unnamed, named = home(same, mixed(SAME[same], (), priced=True)), home('named', mixed(SAME[same], (), priced=True, named=True))
    wrong = difference(plain(unnamed.once(surface)), plain(named.once(surface)))
    assert not wrong, f'{surface} depends on who names the model: {", ".join(wrong[:6])}'


def test_7_the_weights_of_a_shared_session_id_are_those_of_its_own_model(home):
    """`optimise` and `profile` lost the price of a model that only the state.db names when two profiles used one session id."""
    same = 'session id of models with a price in two profiles'
    h = home(same, mixed(SAME[same], (), priced=True))
    answers = {s: round(read(h.once(s))) for s, read in FACTS['weighted units'].items() if s not in ('cli windows', 'dashboard windows')}
    assert max(answers.values()) - min(answers.values()) <= 8, answers  # sums of rounded days


@pytest.mark.parametrize('surface', [s for s in REPORTS if s not in ('cli status', 'cli doctor')])  # the newest row as it is stored
def test_8_a_call_from_a_clock_that_was_ahead_is_in_no_period(home, surface):
    """It was the whole of `today`, in no day of `trend`, and `check` said OK without a word about it."""
    def with_one(at):
        return lambda h: h.add('hermes', scenario(1)).add('hermes', [homes.Call(900, 'late', at, fresh=400_000)])
    undated, ahead = home('one undated', with_one(None)).once(surface), home('one ahead', with_one(NOW + 3 * DAY)).once(surface)
    wrong = difference(plain(undated), plain(ahead))
    assert not wrong, f'{surface} places a call that began in three days: {", ".join(wrong[:4])}'


def test_the_tables_name_only_surfaces_that_exist():
    tables = dict(NOT_REPORTS=NOT_REPORTS, COUNT=COUNT, NO_COUNT=NO_COUNT, AS_RECORDED=AS_RECORDED, ONE_CALL=ONE_CALL, ONLY_HERE=ONLY_HERE, **FACTS)
    assert {n: sorted(set(t) - set(SURFACES)) for n, t in tables.items()} == {n: [] for n in tables}
