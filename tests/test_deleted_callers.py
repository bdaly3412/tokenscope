"""#272, second part: what reads outcomes beside `outcomes` itself. Deleted calls, and calls that `ingest --since` left out, never make
or reverse a claim of `counterfactual`, `route` or `optimise` R05, and `task show` and `anomalies` say that the record is incomplete.

An uncached prompt token costs one unit times the multiplier of its model."""
import json
import os
import random
from contextlib import closing

import pytest
from test_json_schemas import SCHEMAS, check
from test_outcomes_deleted import compare as outcomes_of
from test_outcomes_deleted import keep
from test_reingest import AGENTS, DAY, START, clock, files, ingest  # noqa: F401 - clock is a fixture

from tokenscope import anomalies, core, counterfactual, outcomes, routing, sdk, sources, tasks
from tokenscope import route_recommend as rr
from tokenscope.cli import main

N, HOUR = 40, 3600
MULT = dict(big=1.0, mid=0.7, x=0.3)
CLAIMS = ('cheaper', 'more expensive')
NAME = 'agent:bot'


def record(clock, home, calls, agent='bot', **more):  # noqa: F811
    """calls: [(time, session id, model, prompt tokens)], each recorded when it was made."""
    for i, (at, sid, model, size) in enumerate(sorted(calls, key=lambda c: (c[0], str(c[1])))):
        clock[0] = at
        sdk.record(dict(agent=agent, event_id=f'{agent}-{sid}-{at}-{i}', session_id=sid, model=model, outcome='success', started_at=at,
                        ended_at=at + 1, input_tokens=size, output_tokens=0, cached_input_tokens=0, cache_write_tokens=0, **more), home)
    clock[0] = START


# 40 tasks on big. 40 more that big did most of and x ended: x did no task. Once their first calls are gone, x seems to have done them.
OLD = [(START - 13 * DAY, 'first', 'big', 10), *((START - 12 * DAY + i * HOUR / 10, f'h{i}', 'big', 3000) for i in range(N))]
NEW = [(START - 9 * DAY, 'other', 'big', 10), *((START - 5 * DAY + i * HOUR / 10, f'b{i}', 'big', 2000) for i in range(N)),
       *((START - 4 * DAY + i * HOUR / 10, f'h{i}', 'x', 1000) for i in range(N))]


@pytest.fixture
def homes(tmp_path, clock, monkeypatch):  # noqa: F811
    """`all`: every call is stored. `cut`: those of over 7 days ago have expired. `late`: those were never made."""
    out = {}
    for name, days, calls in (('all', 60, OLD + NEW), ('cut', 7, OLD + NEW), ('late', 60, NEW)):
        keep(monkeypatch, days)
        out[name] = tmp_path / name
        record(clock, out[name], calls)
    keep(monkeypatch, 60)
    return out


def results(tmp_path, sides='bh', n=N):
    path = tmp_path / 'r.jsonl'
    path.write_text(''.join(json.dumps(dict(id=f'{s}{i}', passed=True, session_id=f'{s}{i}')) + '\n' for s in sides for i in range(n)), encoding='utf-8')
    return path


def said(capsys, *args):
    """(the JSON, the text without the data line)."""
    args = [str(a) for a in args]
    assert main([*args, '--json']) == 0
    d = json.loads(capsys.readouterr().out)
    assert main(args) == 0
    return d, capsys.readouterr().out.split('\n', 1)[1]


def test_counterfactual_does_not_credit_a_model_with_the_end_of_a_task(tmp_path, capsys, homes):
    r = results(tmp_path)
    of = lambda name: said(capsys, 'counterfactual', '--home', homes[name], '--results', r, '--to', 'x', '--multipliers', json.dumps(MULT), '--quality-target', '0.8')
    whole, text = of('all')
    assert whole['targets'][0]['verdict'].startswith('cost only') and whole['tasks_with_deleted_calls'] == 0 and 'deleted' not in text
    late = of('late')[0]
    assert late['targets'][0]['verdict'].startswith('cheaper') and late['cheapest_meeting_target'] == 'x'  # what the calls that are left say
    d, text = of('cut')
    (b,) = d['targets']
    assert not b['verdict'].startswith(CLAIMS) and d['cheapest_meeting_target'] is None and b['quality']['meets_target'] == 'no evidence'
    assert d['tasks_with_deleted_calls'] == d['tasks_without_a_known_model'] == N and b['target_tasks'] == 0
    assert b['actual']['lower_bound'] is True and b['actual']['tasks_with_deleted_calls'] == N and b['cost']['change_vs_actual_pct'] == [None] * 3
    assert f'{N} tasks: calls of their sessions were, or may have been, deleted' in text and 'actual at least' in text


def test_a_counterfactual_whose_base_lost_calls_gives_no_change(tmp_path, capsys, homes):
    args = ('counterfactual', '--home', homes['cut'], '--results', results(tmp_path, 'h'), '--to', 'mid', '--multipliers', json.dumps(MULT))
    d, text = said(capsys, *args)
    (b,) = d['targets']
    assert b['verdict'].startswith(f'inconclusive: calls of {N} base tasks were, or may have been, deleted') and b['cost']['lower_bound'] is True
    assert 'cost on target is a lower bound' in text and 'deleted' in text.split('cost on target is a lower bound', 1)[1].split('\n')[0]


def test_route_simulate_does_not_verify_a_model_by_the_end_of_a_task(tmp_path, capsys, homes):
    policy = tmp_path / 'p.json'
    policy.write_text(json.dumps(dict(rules=[dict(when=dict(kind='main'), route_to='x')])), encoding='utf-8')
    gates = {}
    for name in homes:
        d, text = said(capsys, 'route', 'simulate', policy, '--home', homes[name], '--results', results(tmp_path), '--multipliers', json.dumps(MULT), '--quality-target', '0.8')
        gates[name] = d['quality']['gate']
        assert d['quality']['tasks_with_deleted_calls'] == (N if name == 'cut' else 0)
        assert (f'{N} tasks: calls of their sessions were, or may have been, deleted' in text) is (name == 'cut')
    assert gates == dict(all='not verified', cut='not verified', late='verified')


def test_route_recommend_does_not_recommend_by_the_end_of_a_task(tmp_path, capsys, homes):
    got = {}
    for name in homes:
        out = tmp_path / f'{name}.json'
        d, _ = said(capsys, 'route', 'recommend', '--home', homes[name], '--results', results(tmp_path), '--multipliers', json.dumps(MULT), '--to', 'x', '--quality-target', '0.8',
                    '--write', out, '--force')
        got[name] = d['recommended'], out.exists()
        assert any('were, or may have been, deleted' in r for r in d['reasons']) is (name == 'cut'), d['reasons']
    assert got == dict(all=(False, False), cut=(False, False), late=(True, True))


class Args:
    quality_target, days, max_candidates, top, token_ratio, no_switch_penalty, profile = 0.7, 14, 40, 5, '0.75,1.25', False, None

    def __init__(self, holdout_days, to=None):
        self.holdout_days, self.to = holdout_days, to


def row(sid, at, model='x', size=100, n=0):
    return dict(profile=NAME, event_id=f'{sid}-{n}', kind='main', session_id=sid, started_at=at, ended_at=at + 1, model=model, outcome='success',
                input_tokens=size, cached_input_tokens=0, cache_write_tokens=0, output_tokens=0, aux_task=None)


def noted(until=0, **sessions):
    return outcomes.Deleted({NAME: ({core.digest(s): (*span, 1) for s, span in sessions.items()}, until)})


def test_a_task_that_may_straddle_the_cut_counts_in_the_holdout_only_against_a_model():
    cut, rows = 100 * DAY, [row('old', 0), row('early', 90 * DAY), row('late', 105 * DAY)]
    split = lambda passed, deleted: [[t['id'] for t in part] for part in rr._split_tasks(
        [outcomes._task(s, passed, s) for s in ('early', 'late')], rows, {}, {}, None, cut, None, deleted)]
    both, no_late, no_early = [['early'], ['late']], [['early'], []], [[], ['late']]
    for deleted, accepted in ((None, both), (noted(), both), (noted(other=(1, 2)), both),
                              (noted(late=(99 * DAY, 99 * DAY)), no_late), (noted(late=(101 * DAY, 102 * DAY)), both),
                              (noted(until=99 * DAY), no_late),  # which calls went is not known
                              (noted(early=(80 * DAY, 81 * DAY)), both), (noted(early=(80 * DAY, 101 * DAY)), no_early)):
        assert split(True, deleted) == accepted and split(False, deleted) == both


@pytest.mark.parametrize('begun', [7, 3.5])  # days ago: before the cut and after it
def test_a_task_that_lost_calls_does_not_hide_that_the_holdout_contradicts(begun):
    """x did 40 tasks well before the cut and failed 9 of 10 after it. 30 more were begun on big and ended on x."""
    rows = [row('old', START - 40 * DAY, 'big')] + [row(f'g{i}', START - 9 * DAY + i, 'big', 9000) for i in range(20)]
    rows += [row(f't{i}', START - 8 * DAY + i) for i in range(40)] + [row(f'f{i}', START - 2 * DAY + i) for i in range(10)]
    rows += [row(f'g{i}', START - DAY + i, 'big', 9000, 1) for i in range(20)] + [row(f'h{i}', START - DAY + i) for i in range(30)]
    done = [outcomes._task(f'{s}{i}', s != 'f' or i == 0, f'{s}{i}') for s, n in (('t', 40), ('f', 10), ('h', 30)) for i in range(n)]
    early = [row(f'h{i}', START - begun * DAY + i, 'big', 9000, 1) for i in range(30)]
    of = lambda rows, deleted: rr.recommend(rows, {}, MULT, done, Args(4, ['x']), START, deleted=deleted)
    assert of(rows + early, None)['recommended'] is False
    d = of(rows, noted(**{f'h{i}': (START - begun * DAY + i,) * 2 for i in range(30)}))
    assert d['recommended'] is False and any('contradict' in r for r in d['reasons'])


def test_a_target_that_lost_its_evidence_does_not_lead_the_search_to_another():
    """The policy is chosen as if nothing were missing, as with known gaps."""
    rows = [row('old', START - 40 * DAY, 'big')] + [row(f'g{i}', START - 3 * DAY + i, 'big', 9000) for i in range(20)]
    rows += [row(f'{m}{i}', START - 2 * DAY + i, m) for m in ('mid', 'x') for i in range(40)]
    done = [outcomes._task(f'{m}{i}', True, f'{m}{i}') for m in ('mid', 'x') for i in range(40)]
    of = lambda deleted: rr.recommend(rows, {}, MULT, done, Args(None, ['mid', 'x']), START, deleted=deleted)
    assert of(None)['recommended'] and of(None)['admissible_targets'] == ['mid', 'x']
    d = of(noted(**{f'x{i}': (START - 9 * DAY, START - 8 * DAY) for i in range(40)}))
    assert d['admissible_targets'] == ['mid'] and d['recommended'] is False
    assert any(r.startswith('x: the recorded quality does not clear the target') and 'deleted' in r and '--to' in r for r in d['reasons'])


def test_the_first_call_that_is_left_is_not_taken_for_the_first_of_its_session():
    """The rule moves first calls. That one read its prompt from the cache, so moving it saves nothing; the second would save much."""
    rows = [dict(row('s', START - 8 * DAY, 'big', 9000), cached_input_tokens=8900), row('s', START - DAY, 'big', 1000, 1)]
    policy = routing.parse_policy(dict(rules=[dict(when=dict(kind='main', call_index_lt=1), route_to='x')]))
    of = lambda rows, **kw: routing.simulate(rows, {}, MULT, policy, **kw)
    assert of(rows)['saving_established'] is False and of(rows[1:])['saving_established'] is True
    for deleted in (noted(s=(START - 8 * DAY,) * 2), noted(until=START - 8 * DAY)):
        d = of(rows[1:], deleted=deleted)
        assert (d['saving_established'], d['calls_of_unknown_position'], d['change_pct']) == (False, 1, [None] * 3)
    assert of(rows, deleted=noted(other=(1, 2))) == of(rows)
    rows += [row('t', START - DAY, 'big', 1000)]
    assert of(rows[1:], deleted=noted(s=(START - 8 * DAY,) * 2))['calls_priced'] == 1  # only the session that lost calls


def test_optimise_gives_the_deleted_calls_to_the_counterfactual(homes, capsys, monkeypatch):
    seen, real = {}, counterfactual.compare
    for name, home in homes.items():
        outcomes.store_path(home).parent.mkdir(exist_ok=True)
        outcomes.store_path(home).write_text(''.join(json.dumps(dict(id=f'{s}{i}', passed=True, session_id=f'{s}{i}', recorded_at=START - 60)) + '\n'
                                                     for s in 'bh' for i in range(N)), encoding='utf-8')
        (home / 'tokenscope' / 'limits.json').write_text(json.dumps(dict(multipliers=MULT)), encoding='utf-8')
        monkeypatch.setattr(counterfactual, 'compare', lambda *a, name=name, **k: seen.setdefault(name, real(*a, **k)))
        assert main(['optimise', '--home', str(home), '--json']) == 0
        text = capsys.readouterr().out
        assert ('could be cheaper per verified success' in text) is (name == 'late')
    assert {k: d['tasks_with_deleted_calls'] for k, d in seen.items()} == dict(all=0, cut=N, late=0)


# ---- task show, anomalies ----------------------------------------------------------------------------------------------

def show(home, task='T'):
    r = tasks.report(home, task)
    assert check(SCHEMAS / 'task.json', json.loads(json.dumps(r))) == []
    return r['total']['weighted'], r['total']['weighted_bounds'], r['total']['lower_bound'], ' '.join(r['incomplete']), tasks.render(r)


def test_task_show_says_at_least_when_calls_of_its_session_were_deleted(homes):
    for home in homes.values():
        tasks.bind('T', NAME, 'h0', home=home)
        tasks.bind('B', NAME, 'b30', home=home)
        assert show(home, 'B')[1:4] == ([2000, 2000], False, '')
    assert show(homes['all'])[:4] == (4000, [4000, 4000], False, '')
    cost, bounds, lower, why, text = show(homes['cut'])
    assert (cost, bounds, lower) == (1000, [1000, None], True) and 'were, or may have been, deleted' in why
    assert 'at least 1,000' in text and 'may be incomplete' in text


def test_a_part_of_a_session_is_whole_when_only_calls_outside_it_were_deleted(homes):
    home = homes['cut']
    tasks.bind('after', NAME, 'h1', START - 5 * DAY, START, home=home)
    tasks.bind('across', NAME, 'h2', START - 12.5 * DAY, START, home=home)
    assert show(home, 'after')[1:4] == ([1000, 1000], False, '') and show(home, 'across')[1:3] == ([1000, None], True)


@pytest.mark.parametrize('sid', ['s1', None])
def test_a_task_that_events_name_knows_that_its_calls_were_deleted(tmp_path, clock, monkeypatch, sid):  # noqa: F811
    """A task_id on the event is the only tie; the calls that went had another session, or none."""
    for days in (60, 7):
        keep(monkeypatch, days)
        home = tmp_path / str(days)
        record(clock, home, [(START - 13 * DAY, 'first', 'big', 1)])
        record(clock, home, [(START - 12 * DAY, sid, 'big', 3000)], task_id='T')
        record(clock, home, [(START - 11 * DAY, 'gone', 'big', 3000)], task_id='other')
        record(clock, home, [(START - 9 * DAY + i, 'more', 'big', 1) for i in range(3)])
        record(clock, home, [(START - 5 * DAY, 'fill', 'big', 1)])
        for task in ('T', 'U'):
            record(clock, home, [(START - DAY, f's-{task}', 'big', 1000)], task_id=task)
        assert show(home, 'U')[1:4] == ([1000, 1000], False, '')
        got = show(home)
        assert got[:3] == ((4000, [4000, 4000], False) if days == 60 else (1000, [1000, None], True)), got
        assert ('deleted' in got[3]) is (days == 7)


def test_anomalies_does_not_place_a_task_on_the_day_of_the_calls_that_are_left(tmp_path, clock, monkeypatch, capsys):  # noqa: F811
    """20 tasks began on a quiet day. Only their last calls are left, on the day that is flagged."""
    steady = [(START - d * DAY + i, f'd{d}-{i}', 'big', 1000 + 10 * (d % 5)) for d in range(1, 24) for i in range(10)]
    late = [(START - DAY + 100 + i, f'q{i}', 'big', 20_000) for i in range(20)]
    early = [(START - 20 * DAY + i, f'q{i}', 'big', 500) for i in range(20)]
    path = tmp_path / 'r.jsonl'
    path.write_text(''.join(json.dumps(dict(id=s, passed=s[0] == 'd', session_id=s)) + '\n' for s in
                            [f'q{i}' for i in range(20)] + [f'd{d}-{i}' for d in range(2, 12) for i in range(10)]), encoding='utf-8')
    got = {}
    for name, days, calls in (('late', 60, steady + late), ('all', 60, steady + late + early), ('cut', 15, steady + late + early)):
        keep(monkeypatch, days)
        record(clock, tmp_path / name, calls)
        args = ['anomalies', '--home', str(tmp_path / name), '--days', '3', '--outcomes', str(path)]
        assert main([*args, '--json']) in (0, 1)
        d = json.loads(capsys.readouterr().out)
        (q,) = [x['quality'] for x in d['days'] if 'quality' in x]
        got[name] = q['verdict']
        main(args)
        text = capsys.readouterr().out
        assert d['outcomes']['tasks_with_deleted_calls'] == (20 if name == 'cut' else 0)
        assert ('20 with calls that were, or may have been, deleted' in text) is (name == 'cut')
    assert got['late'] == 'pass rate lower than baseline' and got['all'] != got['late'] and got['cut'] == 'record incomplete', got


# ---- ingest --since ----------------------------------------------------------------------------------------------------

SINCE = ('--since', '10')


def early_and_late():
    times = {'other': [START - 30 * DAY]}
    times |= {f'b{i}': [START - 5 * DAY - 7 * i - k for k in (1, 0)] for i in range(12)}
    return times | {f'c{i}': [*(START - 20 * DAY - 7 * i - k for k in (3, 2, 1)), START - 4 * DAY - 7 * i] for i in range(12)}


@pytest.mark.parametrize('agent', AGENTS)
def test_a_first_ingest_with_since_says_which_tasks_it_cut(tmp_path, capsys, clock, agent):  # noqa: F811
    root, home = files(agent, tmp_path / 'files', early_and_late()), tmp_path / 'h'
    ingest(capsys, agent, root, tmp_path / 'all')
    whole, _ = outcomes_of(capsys, tmp_path, tmp_path / 'all')
    assert whole['baseline']['direction'] == 'higher' and whole['tasks_with_deleted_calls'] == 0
    for _ in range(2):
        assert ingest(capsys, agent, root, home, *SINCE)['skipped']['before_since'] == 37
        d, text = outcomes_of(capsys, tmp_path, home)
        assert (d['baseline']['direction'], d['tasks_with_deleted_calls'], d['weighted_per_success_bounds'][1]) == (None, 12, None)
        assert d['baseline']['tasks_with_deleted_calls'] == 12 and '--since' in text  # none of the baseline
    ingest(capsys, agent, root, home, '--since', '25')  # long enough for these tasks
    assert outcomes_of(capsys, tmp_path, home)[0]['tasks_with_deleted_calls'] == 0
    for args in ((), SINCE):  # all files are read: the answer is the whole one, and a shorter read later leaves it alone
        ingest(capsys, agent, root, home, *args)
        d, _ = outcomes_of(capsys, tmp_path, home)
        assert (d['baseline'], d['tasks_with_deleted_calls'], d['weighted_per_success_bounds']) == (whole['baseline'], 0, whole['weighted_per_success_bounds'])


@pytest.mark.parametrize('agent', ['claude-code', 'codex'])
def test_calls_left_out_stay_noted_when_their_file_is_gone(tmp_path, capsys, clock, agent):  # noqa: F811
    """The first and the last call are stored, those between them never were: the first being there does not show that they are."""
    home, times = tmp_path / 'h', early_and_late()
    ingest(capsys, agent, files(agent, tmp_path / 'files', {k: v[:1] for k, v in times.items()}), home)
    root = files(agent, tmp_path / 'files', times)
    ingest(capsys, agent, root, home, *SINCE)
    assert outcomes_of(capsys, tmp_path, home)[0]['tasks_with_deleted_calls'] == 12
    for path in root.rglob('*c3.jsonl'):
        os.unlink(path)
    ingest(capsys, agent, root, home)
    assert outcomes_of(capsys, tmp_path, home)[0]['tasks_with_deleted_calls'] == 1


def test_a_call_that_another_source_recorded_is_not_left_out(tmp_path, capsys, clock):  # noqa: F811
    root, home = files('claude-code', tmp_path / 'files', dict(s=[START - 20 * DAY, START - DAY])), tmp_path / 'h'
    sdk.record_many([dict(agent='claude-code', event_id='live', request_id='s-r0', session_id='s', model='m', outcome='success',
                          started_at=START - 20 * DAY + 1, input_tokens=100, output_tokens=5)], home)
    ingest(capsys, 'claude-code', root, home, *SINCE)
    assert outcomes.Deleted.load(home).of('agent:claude-code', 's') is None


# ---- any loss ----------------------------------------------------------------------------------------------------------

def _claims(home, done, holdout):
    """What `counterfactual` claims now, and a function that asks `route recommend` about some targets."""
    rows, meta, deleted = sources.load_attempts(home), sources.load_sessions(home), outcomes.Deleted.load(home)
    d = counterfactual.compare(done, rows, meta, MULT, quality_target=0.7, resamples=60, deleted=deleted)
    out = {('cheapest', d['cheapest_meeting_target'])} - {('cheapest', None)}
    for b in d['targets']:
        q = b['quality'] or {}
        out |= {(b['target'], c) for c in CLAIMS if b['verdict'].startswith(c)}
        out |= {(b['target'], c) for c in ('pass rate lower', 'pass rate higher') if q.get('verdict', '').startswith(c)}
        out |= {(b['target'], c) for c in ('meets', 'below') if q.get('meets_target') == c}

    def recommend(to):
        try:
            return rr.recommend(rows, meta, MULT, done, Args(holdout, to), START, deleted=deleted)
        except counterfactual.InputError:  # no calls are left in one of the periods
            return dict(recommended=False)
    return out, recommend


def test_no_loss_of_calls_creates_or_reverses_a_claim(tmp_path, clock, monkeypatch):  # noqa: F811
    """Random ledgers. Everything from before a random time goes, or a random part of it, in one or several steps."""
    keep(monkeypatch, 400)
    counted = dict(claimed=0, lost=0, recommended=0, withheld=0)
    for seed in range(40):
        rng, home = random.Random(seed), tmp_path / str(seed)
        good = {m: rng.choice((0.3, 0.9, 1)) for m in MULT}
        events, done = [(START - 20 * DAY, 'old', 'big', 10)], []
        events += [(START - rng.uniform(0.2, 13) * DAY, f'g{i}', 'big', 5000) for i in range(12)]
        for i in range(rng.randint(40, 90)):
            ends, days = rng.choice(('big', 'x', 'x', 'mid')), sorted((rng.uniform(0.2, 13) for _ in range(rng.choice((1, 1, 2)))), reverse=True)
            for k, day in enumerate(days):  # the last call may be on another model than the one before it
                final = k == len(days) - 1
                events.append((START - day * DAY, f's{i}', ends if final else rng.choice(('big', ends)), rng.choice((500, 1000)) * (1 if final else 5)))
            done.append(outcomes._task(f't{i}', rng.random() < (0.4 if len(days) > 1 and rng.random() < 0.3 else good[ends]), f's{i}'))
        assert sdk.record_many([dict(agent='bot', event_id=f'e{n}', session_id=sid, model=model, outcome='success', started_at=at, input_tokens=size,
                                     output_tokens=0, cached_input_tokens=0, cache_write_tokens=0) for n, (at, sid, model, size) in enumerate(events)], home)[1] == []
        holdout = rng.choice((None, 4))
        first, before = _claims(home, done, holdout)
        counted['claimed'] += bool(first)
        yes = before(None)['recommended']
        for _ in range(3):
            cut, part = START - rng.choice((rng.uniform(0, 13), rng.uniform(10, 13), 3.9)) * DAY, rng.choice((1, 0.5, 0.1))
            with closing(core.connect_writer(sdk.ledger_path(home, 'bot'))) as db, core.writer_transaction(db):
                ids = db.execute('SELECT event_id FROM requests WHERE started_at < ?', (cut,)).fetchall()
                core.prune(db, [i for i in ids if rng.random() < part])
            now, after = _claims(home, done, holdout)
            assert now <= first, (seed, now - first)
            counted['lost'] += now < first
            d = after(None)
            counted['recommended'] += d['recommended']
            counted['withheld'] += yes and not d['recommended']
            if d['recommended']:  # the search may meet another policy in what is left; what it claims of its targets must have held
                to = sorted({r['route_to'] for r in d['policy']['rules']})
                assert before(to)['recommended'], (seed, to, before(to)['reasons'])
    assert min(counted.values()) >= 3, counted  # the test has something to say


def test_nothing_changes_for_a_ledger_that_deleted_nothing(homes):
    for name in ('all', 'late'):
        home = homes[name]
        rows, meta, deleted = sources.load_attempts(home), sources.load_sessions(home), outcomes.Deleted.load(home)
        done = [outcomes._task(f'{s}{i}', True, f'{s}{i}') for s in 'bh' for i in range(N)]
        assert deleted.ledgers == {}
        assert counterfactual.compare(done, rows, meta, MULT, deleted=deleted) == counterfactual.compare(done, rows, meta, MULT)
        assert rr.recommend(rows, meta, MULT, done, Args(None), START, deleted=deleted) == rr.recommend(rows, meta, MULT, done, Args(None), START)
        got = [anomalies.report(rows, meta, START, 3, MULT, covered_from=START - 20 * DAY, tasks=done, deleted=d) for d in (deleted, None)]
        assert got[0] == got[1]
