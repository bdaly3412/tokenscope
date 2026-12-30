"""Claims between sets of tasks when part of the record is missing (#122; docs/measurement.md, "Tasks").

Rows go through the real writer into SQLite and reports come from the CLI. A call is uncached prompt tokens only unless a test
says otherwise, so it costs 1 unit per token.
"""
import json
import time

import pytest
from test_measurement_integrity import Ledger, cli, usage
from test_outcome_integrity import results, state

from tokenscope import claims, compress

DAY = 86400
NOW = time.time()
T0 = NOW - 6.5 * DAY


class World:
    def __init__(self, home):
        self.home, self.calls, self.sessions, self.tasks, self.files = home, [], {}, [], {}

    def call(self, profile, sid, t, units, model='m', kind='main'):
        self.calls.append((profile, sid, t, units, model, kind))

    def session(self, profile, sid, start, parent=None):
        self.sessions.setdefault(profile, []).append((sid, parent, start, '/w/proj'))

    def task(self, id_, passed, sid, side=None):
        o = dict(id=id_, passed=passed, **({} if sid is None else dict(session_id=sid)))
        (self.tasks if side is None else self.files.setdefault(side, [])).append(o)

    def build(self):
        ledgers = {}
        for profile, sid, t, units, model, kind in self.calls:
            led = ledgers.setdefault(profile, Ledger(self.home, profile))
            led.ok(sid, t, usage(units))
            payload = led.rows[-1][1]
            payload['model'] = model
            if kind == 'auxiliary':
                led.rows[-1] = ('post_auxiliary_call', payload)
        for led in ledgers.values():
            led.write()
        for profile, rows in self.sessions.items():
            state(self.home, rows, profile)
        for side, tasks in self.files.items():
            results(self.home / f'{side}.jsonl', tasks)
        if self.tasks:
            d = self.home / 'tokenscope'
            d.mkdir(parents=True, exist_ok=True)
            (d / 'outcomes.jsonl').write_text(''.join(json.dumps(dict(t, recorded_at=NOW - 60)) + '\n' for t in self.tasks))
        return self

    def pair(self, capsys):
        return cli(capsys, 'outcomes', '--results', self.home / 'cur.jsonl', '--baseline', self.home / 'base.jsonl',
                   '--home', self.home, '--json')

    def outcomes(self, capsys, *args):
        return cli(capsys, 'outcomes', '--home', self.home, *args, '--json')

    def rule(self, capsys, name):
        d = cli(capsys, 'optimise', '--source', 'hermes', '--all', '--home', self.home, '--json')
        return [f for f in d['findings'] if f['rule'] == name]


def paired(home, cur, base=1000, n=4, drop=()):
    """A warm-up session, n baseline tasks, a day later n current tasks: one session each, everything recorded."""
    w, t0 = World(home), NOW - 3 * DAY
    w.session('default', 'warm', t0)
    w.call('default', 'warm', t0, 10)
    for i in range(n):
        for side, off, units in (('base', DAY, base), ('cur', 2 * DAY, cur)):
            t, sid = t0 + off + i * 600, f'{side}{i}'
            w.session('default', sid, t - 5)
            if sid not in drop:
                w.call('default', sid, t, units + i)
            w.task(f't{i}', True, sid, side)
    return w


def cur_time(i):
    return NOW - DAY + i * 600


def direction(w, capsys):
    return w.build().pair(capsys)['baseline']['direction']


@pytest.mark.parametrize('cur, expected', [(100, 'lower'), (9000, 'higher')])
def test_complete_data_with_a_few_sessions_still_claims(tmp_path, capsys, cur, expected):
    assert direction(paired(tmp_path, cur), capsys) == expected


# --- delegated children and shared ids ----------------------------------------------------------------------------------

def with_children(home):
    w = paired(home, 100)
    for i in range(4):
        w.session('default', f'kid{i}', cur_time(i) + 29, parent=f'cur{i}')
        w.call('default', f'kid{i}', cur_time(i) + 30, 5000)
    return w


def test_a_child_id_listed_by_another_profile_stays_with_its_owner(tmp_path, capsys):
    w = with_children(tmp_path)
    for i in range(4):
        w.session('coder', f'kid{i}', T0)
    assert direction(w, capsys) == 'higher'


def test_parents_that_still_conflict_give_no_claim(tmp_path, capsys):
    w = paired(tmp_path, 100)
    for i in range(4):  # two profiles delegated a child with this id, to different parents, and both called
        w.session('default', f'kid{i}', cur_time(i) + 29, parent=f'cur{i}')
        w.session('coder', f'kid{i}', cur_time(i) + 29, parent=f'other{i}')
        w.call('default', f'kid{i}', cur_time(i) + 30, 5000)
        w.call('coder', f'kid{i}', cur_time(i) + 30, 5000)
    w.build()
    b = w.pair(capsys)['baseline']
    assert b['direction'] is None and b['difference_bounds'][1] is None


def test_a_child_whose_parent_cannot_be_told_is_added_to_neither(tmp_path, capsys):
    w = paired(tmp_path, 100)
    for i in range(4):  # the calls are in a third profile's ledger, and two state.db files name different parents
        w.session('default', f'kid{i}', cur_time(i) + 29, parent=f'cur{i}')
        w.session('coder', f'kid{i}', cur_time(i) + 29, parent=f'other{i}')
        w.call('py', f'kid{i}', cur_time(i) + 30, 5000)
    w.build()
    d = w.pair(capsys)
    assert d['baseline']['direction'] is None and d['weighted_per_success_bounds'][1] is None
    assert d['total_weighted'] == 406  # the tasks' own calls only


@pytest.mark.parametrize('erased', [False, True])
def test_an_id_two_state_dbs_list_stays_shared_without_the_other_profiles_calls(tmp_path, capsys, erased):
    w = paired(tmp_path, 100)
    w.call('coder', 'x', NOW - DAY, 1)
    w.session('coder', 'cur3', NOW - 2.5 * DAY)
    if not erased:
        w.call('coder', 'cur3', NOW - 2.5 * DAY, 900_000)
    assert direction(w, capsys) is None


@pytest.mark.parametrize('erased', [False, True])
def test_the_start_of_another_profiles_session_is_not_borrowed(tmp_path, capsys, erased):
    """cur0 began before the record. Without its own start row, a later session of another profile with the same id says
    nothing about when it began."""
    w, t0 = World(tmp_path), NOW - 3 * DAY
    w.call('default', 'warm', t0, 10)
    for i in range(4):
        for side, off, units in (('cur', 60, 100), ('base', DAY, 1000)):
            sid, t = f'{side}{i}', t0 + off + i * 60
            if not (erased and sid == 'cur0'):
                w.session('default', sid, t0 - 5000 if sid == 'cur0' else t - 2)
            w.call('default', sid, t, units + i)
            w.task(f't{i}', True, sid, side)
    w.session('coder', 'cur0', t0 + 30)
    assert direction(w, capsys) is None


# --- calls that lost their session id -----------------------------------------------------------------------------------

@pytest.mark.parametrize('when', [cur_time(1) + 30, cur_time(3) + 900], ids=['during', 'lost last call'])
def test_a_call_without_a_session_id_withholds_the_direction(tmp_path, capsys, when):
    w = paired(tmp_path, 100)
    w.call('default', None, when, 50_000)
    w.build()
    d = w.pair(capsys)
    assert d['baseline']['direction'] is None and d['lower_bound'] is True
    assert d['weighted_per_success_bounds'][1] is None and d['weighted_per_success_text'].startswith('at least ')


@pytest.mark.parametrize('when, kind', [(cur_time(1) + 30, 'auxiliary'), (NOW - 6 * DAY, 'main')],
                         ids=['auxiliary', 'long before the tasks'])
def test_calls_without_a_session_id_that_cannot_be_a_tasks_do_not_block(tmp_path, capsys, when, kind):
    w = paired(tmp_path, 100)
    w.call('default', None, when, 50_000, kind=kind)
    assert direction(w, capsys) == 'lower'


# --- who is compared ----------------------------------------------------------------------------------------------------

def test_a_task_in_one_set_only_withholds_the_direction(tmp_path, capsys):
    w = paired(tmp_path, 100)
    w.session('default', 'bx', cur_time(5) - DAY - 5)
    w.call('default', 'bx', cur_time(5) - DAY, 1000)
    w.task('tx', True, 'bx', 'base')
    w.build()
    b = w.pair(capsys)['baseline']
    assert b['unpaired_tasks'] == [1, 0] and b['direction'] is None and b['ci95'] is None


def test_one_pair_gives_no_direction(tmp_path, capsys):
    assert direction(paired(tmp_path, 990, n=1), capsys) is None


def test_tasks_that_share_calls_are_one_unit(tmp_path, capsys):
    w = World(tmp_path)
    w.session('default', 'warm', NOW - 3 * DAY)
    w.call('default', 'warm', NOW - 3 * DAY, 10)
    for side, off, units in (('base', 2 * DAY, 1000), ('cur', DAY, 100)):
        w.session('default', side, NOW - off - 1)
        w.call('default', side, NOW - off, units)
        for i in range(12):
            w.task(f't{i}', True, side, side)
    assert direction(w, capsys) is None


def test_one_unit_on_either_side_is_no_claim():
    one, two = [(100, 100, 1)], [(1, 1, 1)] * 2
    assert claims.worst_case(one, two) is None and claims.worst_case([(100, 100, 1)] * 2, two[:1]) is None
    assert claims.cheaper([(100, 100, 1)] * 2, two)


# --- at least ------------------------------------------------------------------------------------------------------------

def test_a_cost_without_an_upper_end_is_at_least_everywhere(tmp_path, capsys):
    w = World(tmp_path)
    for i in range(3):  # no recorded start, first seen as the record begins: may have begun before it
        w.call('default', f's{i}', NOW - DAY + i * 60, 1000)
        w.task(f's{i}', True, f's{i}')
    w.build()
    d = w.outcomes(capsys, '--group-by', 'kind')
    assert d['weighted_per_success_bounds'] == [1000, None] and d['lower_bound'] is True
    g, = d['group_by']['groups']
    assert g['lower_bound'] is True and g['weighted_per_success_text'].startswith('at least 1,000')


# --- partly recorded tasks place no group -------------------------------------------------------------------------------

def big(w, i, profile, child_profile, model='m', child_model='m', units=900_000):
    """A rejected task: large calls before the record in its own session, a small delegated child after it."""
    start = T0 - 3000 + i * 10
    w.session(profile, f'big{i}', start)
    w.call(profile, f'big{i}', start + 5, units, model)
    w.session(child_profile, f'bigkid{i}', T0 + 500 + i, parent=f'big{i}')
    w.call(child_profile, f'bigkid{i}', T0 + 501 + i, 500, child_model)
    w.task(f'big{i}', False, f'big{i}')


def forget(w):
    """Delete every call before the record's start, as retention does."""
    w.calls = [c for c in w.calls if c[2] >= T0]
    return w


def profiles(home, migrated):
    w = World(home)
    for p, units in (('px', 1000), ('pz', 3000)):
        w.call(p, 'w' + p, T0 - DAY, 10)
        w.call(p, 'v' + p, T0 + 5, 10)
        for i in range(20):
            t = T0 + DAY + i * 900
            w.session(p, f'{p}{i}', t - 2)
            w.call(p, f'{p}{i}', t, units + i * 10)
            w.task(f'{p}{i}', True, f'{p}{i}')
    if migrated:
        w.call('py', 'wy', T0 + 1, 10)
        big(w, 0, 'px', 'py')
        forget(w)
    return w.build()


def test_r10_fires_on_complete_data(tmp_path, capsys):
    f, = profiles(tmp_path, False).rule(capsys, 'R10')
    assert f['title'] == 'pz uses more per verified success than px'


def test_a_partly_recorded_task_places_no_profile_group(tmp_path, capsys):
    w = profiles(tmp_path, True)
    assert w.rule(capsys, 'R10') == []
    g = w.outcomes(capsys, '--group-by', 'profile')['group_by']
    assert g['unplaced_tasks'] == 1 and {x['group'] for x in g['groups']} == {'px', 'pz', 'unknown usage'}
    for x in g['groups']:
        assert x['weighted_per_success_ci95'] is None and x['lower_bound'] is True
    out = [line for line in _text(capsys, w, '--group-by', 'profile').splitlines() if line.startswith('  p')]
    assert len(out) == 2 and all('per success at least ' in line for line in out)


def _text(capsys, w, *args):
    from tokenscope.cli import main
    assert main(['outcomes', '--home', str(w.home), *args]) == 0
    return capsys.readouterr().out


def stratum(home, migrated=False, orphan=False):
    w = World(home)
    w.call('px', 'w', T0 - DAY, 10)
    w.call('px', 'v', T0 + 5, 10)
    for i in range(70):
        t = T0 + DAY / 4 + i * 6000
        w.session('px', f's{i}', t - 2)
        w.call('px', f's{i}', t, (300 if migrated == (i < 35) else 1000) + i)
        w.task(f's{i}', True, f's{i}')
    if orphan:
        w.task('noid', True, None)
    if migrated:
        w.call('py', 'wy', T0 + 1, 10)
        for i in range(3):
            big(w, i, 'px', 'py')
        forget(w)
    return w.build()


def test_r16_compares_complete_data(tmp_path, capsys):
    f, = stratum(tmp_path).rule(capsys, 'R16')
    assert f['observation']['direction'] == 'lower'


def test_r16_is_silent_when_a_task_is_partly_recorded(tmp_path, capsys):
    assert [f['id'] for f in stratum(tmp_path, migrated=True).rule(capsys, 'R16') if 'direction' in f['observation']] == []


def test_r16_says_why_one_unplaced_task_silences_every_stratum(tmp_path, capsys):
    f, = stratum(tmp_path, orphan=True).rule(capsys, 'R16')
    assert 'too few comparable' not in f['title'] and 'cannot be placed' in f['title']
    assert f['recommendation']['reason'].startswith('1 task ')


def test_counterfactual_does_not_drop_a_partly_recorded_task_from_a_model(tmp_path, capsys):
    w = World(tmp_path)
    w.call('default', 'w', T0 - DAY, 10)
    w.call('default', 'v', T0 + 5, 10)
    for i in range(40):
        for model, off in (('alpha', 0), ('beta', 300)):
            t = T0 + DAY + i * 900 + off
            w.session('default', f'{model}{i}', t - 2)
            w.call('default', f'{model}{i}', t, 3000 + i, model)
            w.task(f'{model}{i}', True, f'{model}{i}')
    for i in range(12):
        big(w, i, 'default', 'default', 'beta', 'gamma', 30_000)
    forget(w).build()
    d = cli(capsys, 'counterfactual', '--from', 'alpha', '--to', 'beta', '--home', w.home, '--json',
            '--multipliers', json.dumps(dict(alpha=1, beta=.6, gamma=1)))
    assert d['tasks_without_a_known_model'] == 12 and d['targets'][0]['verdict'].startswith('inconclusive')


@pytest.mark.parametrize('failures_first', [True, False])
def test_compression_audit_time_grows_with_the_ledger_not_its_square(failures_first):
    def row(t, **kw):
        return dict({'profile': 'default', 'session_id': 's', 'started_at': float(t), 'aux_task': None, 'outcome': 'failed',
                     'kind': 'main', 'input_tokens': None, 'cached_input_tokens': None, 'cache_write_tokens': None}, **kw)
    n = 30_000
    failed = [row(i if failures_first else n + i) for i in range(n)]
    squeezed = [row(n + i if failures_first else i, kind='auxiliary', aux_task='compression', outcome='success') for i in range(n)]
    began = time.perf_counter()
    events = compress.events(failed + squeezed)
    assert len(events) == n and time.perf_counter() - began < 5
