"""Random ledgers and cohorts through the real writer and the CLI, against totals kept by hand (docs/measurement.md, "Tasks").

`World` keeps every call as (cost, or None when nothing was reported) and works out by its own walk down the delegation tree
which calls a task owns. Nothing here calls TokenScope to find an expected value.
"""
import random
import time

import pytest
from test_measurement_integrity import Ledger, cli
from test_outcome_integrity import results, state

COUNTERS = ('input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens')


class World:
    def __init__(self, seed):
        rng = self.rng = random.Random(seed)
        self.t0 = time.time() - 50 * 3600
        self.calls, self.parents, self.tasks, self.base = [], {}, [], []
        self.clean = seed % 2 == 0  # every task tied by session and every call reported: intervals start as narrow as they get
        self.sessions = [(rng.choice(('default', 'coder')), f's{i}') for i in range(rng.randint(6, 12))]
        for i, (_, sid) in enumerate(self.sessions):
            self.parents[sid] = f's{rng.randrange(i)}' if i and rng.random() < .4 else None  # child may live in the other profile
        for profile in ('default', 'coder'):  # covers both profiles before any task starts
            self.call(profile, 'before', 0)
            self.call(profile, 'twice', rng.uniform(1, 30))  # one id in two profiles
        for profile, sid in self.sessions:
            for _ in range(rng.randint(1, 5)):  # a resumed session: its calls lie anywhere in the period
                self.call(profile, sid, rng.uniform(1, 40), rng.choice(('ok', 'ok', 'ok', 'aux', 'fail', 'retry')))
        for _ in range(rng.randint(0, 3)):
            self.call(rng.choice(('default', 'coder')), None, rng.uniform(1, 40))
        for name, tasks in (('t', self.tasks), ('t', self.base)):
            for i in range(rng.randint(3, 8)):
                kind = 0 if self.clean else rng.random()
                task = dict(id=f'{name}{i}', passed=rng.random() < .7, kind=rng.choice(('test', 'review')), score=rng.choice((.5, 1)))
                if kind < .75:
                    task['session_id'] = rng.choice(self.sessions)[1]
                elif kind < .85:
                    task['session_id'] = rng.choice(('gone', 'twice'))
                else:
                    a = rng.uniform(1, 38)
                    task.update(started_at=self.t0 + a * 3600, ended_at=self.t0 + (a + 2) * 3600)
                tasks.append(task)

    def call(self, profile, sid, hour, how='ok'):
        rng, how = self.rng, 'ok' if self.clean and how in ('fail', 'retry') else how
        uncached, read, write, out = (rng.choice((0, rng.randint(1, 500))) * 20 for _ in range(4))
        use = dict(input_tokens=uncached, cache_read_tokens=read, cache_write_tokens=write, output_tokens=out)
        known = how in ('ok', 'aux') and (self.clean or rng.random() < .97)
        n = len(self.calls)
        base = dict(profile=profile, sid=sid, at=self.t0 + hour * 3600, n=n, id=f'r{n}', model=rng.choice(('big', 'small')))
        if how == 'retry':  # a failed attempt and its answer share the logical request
            self.calls.append(dict(base, how='fail', use=None))
            how, known = 'ok', True
        self.calls.append(dict(base, how=how, use=use if known else None))

    def write(self, home):
        for profile in ('default', 'coder'):
            led = Ledger(home, profile)
            for c in self.calls:
                if c['profile'] == profile:
                    p = dict(api_request_id=c['id'], session_id=c['sid'], started_at=c['at'], ended_at=c['at'] + 1 + (c['how'] == 'ok'), provider='p', model=c['model'])
                    if c['how'] == 'fail':
                        led.rows.append(('api_request_error', dict(p, error_type='Timeout')))
                    else:
                        use = c['use'] and {k: v for k, v in c['use'].items() if v is not None}
                        led.rows.append(('post_auxiliary_call' if c['how'] == 'aux' else 'post_api_request', dict(p, aux_task='title', usage=use)))
            led.write()
        state(home, [(sid, parent, self.t0 + 1800) for sid, parent in self.parents.items()])

    def owned(self, tasks):
        """Indexes of the calls the tasks own by session (each task's session and everything delegated below it) and by time."""
        def below(sid):
            return {sid}.union(*(below(c) for c, p in self.parents.items() if p == sid))
        by_session, by_time = set(), set()
        for t in tasks:
            if t.get('session_id') in self.parents:
                ids = below(t['session_id'])
                by_session |= {i for i, c in enumerate(self.calls) if c['sid'] in ids}
            elif 'started_at' in t:
                by_time |= {i for i, c in enumerate(self.calls) if t['started_at'] <= c['at'] <= t['ended_at']}
        return by_session, by_time - by_session

    def cost(self, indexes):
        """(units of the calls that reported all counters, or None if there are calls and none did; how many did not)."""
        uses = [self.calls[i]['use'] for i in indexes]
        known = [u for u in uses if u and None not in u.values()]
        total = sum(u['input_tokens'] + u['cache_read_tokens'] / 10 + u['cache_write_tokens'] * 5 / 4 + u['output_tokens'] * 5 for u in known)
        return None if uses and not known else round(total, 2), len(uses) - len(known)


def run(world, tmp_path, name, capsys, *args):
    home = tmp_path / name
    world.write(home)
    files = [results(tmp_path / f'{name}-{k}.jsonl', ts) for k, ts in (('cur', world.tasks), ('base', world.base))]
    return cli(capsys, 'outcomes', '--results', files[0], '--baseline', files[1], '--home', home, '--resamples', 40, *args, '--json')


@pytest.mark.parametrize('seed', range(40))
def test_use_is_conserved_and_agrees_with_hand_kept_totals(seed, tmp_path, capsys):
    w = World(seed)
    use = run(w, tmp_path, 'h', capsys)['use']
    by_session, by_time = w.owned(w.tasks + w.base)
    everything = set(range(len(w.calls)))
    for part, mine in (('total', everything), ('tied', by_session | by_time), ('tied_by_time_only', by_time),
                       ('not_tied', everything - by_session - by_time)):
        known, unknown = w.cost(mine)
        assert (use[part]['calls'], use[part]['unknown_usage_calls']) == (len(mine), unknown), part
        assert use[part]['weighted'] == (None if known is None else pytest.approx(known, abs=.011)), part
    assert use['total']['calls'] == use['tied']['calls'] + use['not_tied']['calls']


def test_a_tasks_cohort_total_counts_each_call_once(tmp_path, capsys):
    for seed in range(20):
        w = World(1000 + seed)
        d = run(w, tmp_path, f'h{seed}', capsys)
        by_session, by_time = w.owned(w.tasks)
        known, _ = w.cost(by_session | by_time)
        assert d['total_weighted'] == (None if known is None else pytest.approx(known, abs=.011))
        assert d['attempts'] == len(by_session | by_time)
        assert d['answered_responses'] == sum(w.calls[i]['how'] != 'fail' for i in by_session | by_time)


def intervals(d, path=()):
    """Every interval in the report by its path; groups by their name. None = no interval is given."""
    if isinstance(d, dict):
        for k, v in d.items():
            if k.endswith(('_bounds', 'ci95', 'wilson95')):
                yield (*path, k), v
            else:
                yield from intervals(v, (*path, k))
    elif path and path[-1] == 'groups':
        for g in d:
            if g['group'] not in ('unjoined', 'unknown usage'):  # these hold what could not be placed, so they grow
                yield from intervals(g, (*path, g['group']))


def erase(world, rng):
    """Blank one usage block or counter, or cut one task's link. The calls and tasks themselves stay."""
    how = rng.random()
    reported = [c for c in world.calls if c['use']]
    if how < .3 and reported:
        rng.choice(reported)['use'] = None
    elif how < .6 and reported:
        c = rng.choice(reported)
        c['use'] = dict(c['use'], **{rng.choice(COUNTERS): None})
    else:
        t = rng.choice(world.tasks + world.base)
        for k in ('session_id', 'started_at', 'ended_at'):
            t.pop(k, None)


@pytest.mark.parametrize('by', ['model', 'profile', 'kind'])
def test_erasing_evidence_only_widens_what_is_reported(by, tmp_path, capsys):
    """Every interval still contains the old one, no direction appears or turns, and the use still adds up."""
    widened, rng = 0, random.Random(by)
    for seed in range(25):
        w = World(5000 + seed)
        old = run(w, tmp_path, f'{seed}-0', capsys, '--group-by', by)
        for step in range(1, 4):
            erase(w, rng)
            new = run(w, tmp_path, f'{seed}-{step}', capsys, '--group-by', by)
            after = dict(intervals(new))
            for path, was in intervals(old):
                now = after.get(path)
                if was is None:
                    assert now is None or 'group_by' in path, path  # evidence that is gone cannot give an interval
                elif now is not None:
                    assert now[0] is None or was[0] is not None and now[0] <= was[0] + 1e-9, (path, was, now)
                    assert now[1] is None or was[1] is not None and now[1] >= was[1] - 1e-9, (path, was, now)
                    widened += now != was
            assert new['baseline']['direction'] in (None, old['baseline']['direction'])
            u = new['use']
            assert u['total']['calls'] == u['tied']['calls'] + u['not_tied']['calls'] == len(w.calls)
            assert u['total']['weighted'] == pytest.approx((u['tied']['weighted'] or 0) + (u['not_tied']['weighted'] or 0), abs=.02)
            old = new
    assert widened > 100  # otherwise nothing was tested


def test_erasing_evidence_never_creates_or_turns_a_direction(tmp_path, capsys):
    """Two arms of 12 tasks, 1,000 units each against 550 to 1,000: some worlds show a direction, and losing evidence only removes it."""
    rng, seen = random.Random(9), []
    for n in range(40):
        w = World(0)
        w.calls, w.parents, w.tasks, w.base = w.calls[:2], {}, [], []
        after = rng.choice((550, 850, 950, 1000))
        for i in range(12):
            for arm, tasks, size in (('b', w.base, 1000), ('c', w.tasks, after)):
                w.parents[f'{arm}{i}'] = None
                w.call('default', f'{arm}{i}', 2 + i)
                w.calls[-1].update(how='ok', use=dict.fromkeys(COUNTERS, 0) | dict(input_tokens=rng.randint(size - 200, size + 200)))
                tasks.append(dict(id=f't{i}', passed=rng.random() < .9, session_id=f'{arm}{i}'))
        was = run(w, tmp_path, f'{n}-0', capsys)['baseline']['direction']
        for step in range(1, 4):
            erase(w, rng)
            now = run(w, tmp_path, f'{n}-{step}', capsys)['baseline']['direction']
            assert now in (None, was)
            seen.append((was, now))
            was = now
    assert {('lower', 'lower'), ('lower', None), (None, None)} <= set(seen)  # both outcomes were exercised
