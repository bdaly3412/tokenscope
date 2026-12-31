"""One finding followed from discovery to its end through the CLI: verified, rejected, no longer holding, cannot tell (#141).

A simulated clock stands in for the days between the commands. Calls go through the real writer into SQLite, and every
state is read back from `optimise --json`, `--explain` and `--status`.
"""
import json
import random
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_json_schemas import SCHEMAS, check
from test_measurement_integrity import Ledger, usage

from tokenscope import evalharness as ev, experiment as ex, findings, optimise as op, outcomes, sources
from tokenscope.cli import main

DAY = 86400
# Two calls per session. BROKEN rewrites the whole prompt on the second call (R04), STEADY reads it from cache.
BROKEN = ((50_000, 0, 50_000), (52_000, 0, 52_000))
STEADY = ((50_000, 0, 50_000), (52_000, 50_000, 2_000))
TRIPLE = ((150_000, 0, 150_000), (152_000, 0, 152_000))


class World:
    def __init__(self, home, monkeypatch, capsys):
        self.home, self.capsys, self.now, self.n = home, capsys, 1_790_000_000.0, 0
        self.store = home / 'experiments.json'
        monkeypatch.setattr(time, 'time', lambda: self.now)
        home.mkdir()
        self.work(BROKEN, n=1, tag='warm', passed=None)  # the first session of a record may be only partly in it
        self.now += 10 * DAY

    def work(self, shape, n=40, days=1.0, tag=None, project='/w/alpha', passed='all', profile='default', session=True, reported=True):
        """n sessions over the next `days`, ending now + days. passed: 'all', a number of accepted tasks, or None (no outcomes)."""
        self.n += 1
        tag, d = tag or f'w{self.n}', self.home if profile == 'default' else self.home / 'profiles' / profile
        d.mkdir(parents=True, exist_ok=True)
        led, rows = Ledger(self.home, profile), []
        led.n = self.n * 10_000
        for i in range(n):
            t = self.now + 60 + i * (days * DAY - 600) / n
            rows.append((f'{tag}-{i}', project, t - 1))
            for k, (inp, read, write) in enumerate(shape):
                led.ok(f'{tag}-{i}' if session else None, t + 20 * k, usage(inp + i % 7, read, write) if reported else None)
        led.write()
        with closing(sqlite3.connect(d / 'state.db')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
            db.executemany('INSERT INTO sessions VALUES (?,NULL,NULL,?,NULL,?)', rows)
        self.now += days * DAY
        if passed is not None:
            with open(outcomes.store_path(self.home), 'a', encoding='utf-8') as f:
                f.writelines(json.dumps(dict(id=s, passed=passed == 'all' or i < passed, session_id=s, recorded_at=self.now)) + '\n'
                             for i, (s, *_) in enumerate(rows))

    def sql(self, statement, *args):
        with closing(sqlite3.connect(self.home / 'tokenscope' / 'ledger.sqlite3')) as db, db:
            db.execute(statement, args)

    def cli(self, *args, code=0):
        self.capsys.readouterr()
        try:
            got = main([str(a) for a in args])
        except SystemExit as e:
            got = e.code
        out = self.capsys.readouterr()
        assert got == code, out
        return out.out + out.err

    def experiment(self, *args, code=0):
        if args[0] == 'start' and '--decide' not in args:  # `tried` works for one day with the change
            args = (*args, '--decide', '1d')
        return self.cli('experiment', '--store', self.store, '--home', self.home, *args, code=code)

    def optimise(self, *args):
        return self.cli('optimise', '--home', self.home, *args)

    def doc(self):
        d = json.loads(self.optimise('--json'))
        problems = check(SCHEMAS / 'recommendations.json', d)
        assert not problems, problems
        return d

    def life(self, fid):
        d = self.doc()
        return next(f for f in d['findings'] + d['lifecycle']['not_in_report'] if f['id'] == fid)['lifecycle']

    def found(self):
        f = next(f for f in self.doc()['findings'] if f['scope'].get('association') == 'unexplained')
        assert f['status'] == 'investigate' and f['lifecycle']['state'] == 'open' and f['lifecycle']['experiments'] == []
        return f

    def run(self, command):
        """The command a report printed, as it is."""
        words = command.split()
        assert words[:2] == ['tokenscope', 'experiment'], command
        return self.experiment(*words[2:])


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    return World(tmp_path / 'home', monkeypatch, capsys)


def tried(world, after=STEADY, passed='all', control=False):
    """Discovery, then an experiment recorded by the printed command, and a day of work with the change."""
    if control:
        world.work(BROKEN, profile='coder', passed=None)
        world.now -= DAY
    world.work(BROKEN)
    f = world.found()
    # with two profiles the finding is about both; only one of them was changed
    world.run(f['lifecycle']['next']['command'].replace(' --profile coder', ''))
    if control:
        world.work(BROKEN, profile='coder', passed=None)
        world.now -= DAY
    world.work(after, passed=passed)
    return f['id']


def verified(world, **kw):
    fid = tried(world, **kw)
    life = world.life(fid)
    assert life['state'] == 'running' and life['experiments'][0]['verdict'] == 'improved', life
    assert life['next']['command'] == f'tokenscope experiment stop {fid.lower()}-1'
    assert 'result recorded' in world.run(life['next']['command'])
    life = world.life(fid)
    assert life['state'] == 'verified'
    return fid, life


# --- discovery to an end state ------------------------------------------------------------------------------------------

def test_discovery_to_a_verified_improvement(world):
    fid, life = verified(world)
    e, = life['experiments']
    assert (e['verdict'], e['quality'], e['outcomes'], e['linked_after_start']) == ('improved', 'held', [40, 40], False)
    assert e['rel'] < -0.4 and e['lever'] == 'stable-prompt-prefix' and life['discovered']['status'] == 'investigate'
    # nothing came after it yet: that is not "still holds"
    assert e['monitoring']['result'] == 'cannot_tell' and 'too little data' in e['monitoring']['reason']
    text = world.optimise('--explain', fid)
    for part in ('1. Found', f'2. Experiment {fid.lower()}-1', 'verdict: improved', 'still holds? cannot tell',
                 'association, not proof', 'Next: Keep the change'):
        assert part in text, part
    assert f'{fid}  verified improvement' in world.optimise('--status')
    # the finding's own status and evidence level do not move: a before/after comparison is not a paired experiment
    f = next(f for f in world.doc()['findings'] if f['id'] == fid)
    assert f['status'] != 'verified' and f['evidence_level'] != 'experimentally_verified'
    assert json.loads(world.experiment('report', f'{fid.lower()}-1', '--json'))['finding'] == fid


def test_discovery_to_a_rejected_hypothesis_stays_visible(world):
    fid = tried(world, passed=15)
    world.experiment('stop', f'{fid.lower()}-1')
    life = world.life(fid)
    assert life['state'] == 'rejected' and life['experiments'][0]['verdict'] == 'rejected (quality regressed)'
    assert 'Revert' in life['next']['text'] and f'{fid.lower()}-2' in life['next']['command']
    world.now += 30 * DAY  # the finding is long out of every window
    assert world.life(fid)['state'] == 'rejected'
    assert 'hypothesis rejected' in world.optimise('--explain', fid) and fid in world.optimise('--status')
    # a second hypothesis does not hide the first
    world.work(BROKEN)
    world.run(world.life(fid)['next']['command'].replace('<another-change>', 'y'))
    life = world.life(fid)
    assert life['state'] == 'running' and [e['state'] for e in life['experiments']] == ['rejected', 'running']


@pytest.mark.parametrize('after, passed, state', [
    (STEADY, None, 'unconfirmed'),  # cheaper per call, no outcomes: keeps its weaker label
    (BROKEN, 'all', 'inconclusive')])
def test_cheaper_calls_or_no_change_verify_nothing(world, after, passed, state):
    fid = tried(world, after=after, passed=passed)
    world.experiment('stop', f'{fid.lower()}-1')
    e = world.life(fid)['experiments'][0]
    assert e['state'] == state and 'monitoring' not in e
    assert state != 'unconfirmed' or e['verdict'] == 'improved per recorded call (quality not checked)'


@pytest.mark.parametrize('after, passed', [(STEADY, 'all'), (STEADY, 15), (BROKEN, 15), (TRIPLE, 'all')])
def test_other_work_after_the_change_verifies_and_rejects_nothing(world, after, passed):
    """#212, the whole way: cheaper, dearer or less accepted work, but in another project."""
    world.work(BROKEN)
    fid = world.found()['id']
    world.run(world.life(fid)['next']['command'])
    world.work(after, passed=passed, project='/w/beta')
    world.experiment('stop', f'{fid.lower()}-1')
    life = world.life(fid)
    e, = life['experiments']
    assert e['state'] == 'inconclusive' and e['verdict'].startswith('inconclusive (project mix shifted)') and 'monitoring' not in e, e
    assert 'NO LONGER HOLDS' not in world.optimise() and 'project mix shifted' in world.optimise('--explain', fid)


def test_a_result_that_spans_two_kinds_of_work_cannot_be_said_to_hold(world, monkeypatch):
    """A result recorded before #212 can be 'improved' over a shift. Later work between the two mixes is near both."""
    kept = ex.kept

    def spanning(*a):
        folders = ex.projects.of(a[2])
        alpha, beta = (folders.stamp(folders.project(dict(cwd=None, root=f'/w/{x}'))) for x in ('alpha', 'beta'))
        return dict(kept(*a), projects=[{alpha: 100.0}, {alpha: 72.0, beta: 28.0}])
    monkeypatch.setattr(ex, 'kept', spanning)
    fid, _ = verified(world)
    world.work(STEADY, n=34, days=1.5)
    world.work(STEADY, n=6, days=1.5, project='/w/beta')
    _, m = monitoring(world, fid)
    assert m['result'] == 'cannot_tell' and 'project mix shifted' in m['reason'], m


# --- does it still hold? ------------------------------------------------------------------------------------------------

def monitoring(world, fid):
    life = world.life(fid)
    return life['state'], life['experiments'][0]['monitoring']


def test_an_improvement_that_lasts_holds_after_the_ledger_forgot_the_baseline(world):
    fid, _ = verified(world)
    since = world.now - DAY
    world.work(STEADY, days=3)
    world.sql('DELETE FROM requests WHERE started_at < ?', since)  # retention
    state, m = monitoring(world, fid)
    assert (state, m['result']) == ('verified', 'holds') and 'before the change' in m['comparison'], m


def test_a_verified_improvement_that_no_longer_holds_is_reported(world):
    fid, _ = verified(world)
    world.work(BROKEN, days=3)
    state, m = monitoring(world, fid)
    assert (state, m['result'], m['quality']) == ('no_longer_holds', 'no_longer_holds', 'held'), m
    assert 'no longer 10% below' in m['reason']
    for args in ((), ('--status',)):
        assert f'NO LONGER HOLDS: {fid}' in world.optimise(*args)
    text = world.optimise('--explain', fid)
    assert 'still holds? NO' in text and 'compared: 3.0 days of calls' in text and f'experiment start {fid.lower()}-2' in text


def test_calls_that_are_no_longer_stored_do_not_end_it(world, monkeypatch):
    """#233: what is left of the period since is not a sample of it."""
    fid, _ = verified(world)
    world.work(BROKEN, n=120, days=3)
    assert monitoring(world, fid)[0] == 'no_longer_holds'
    monkeypatch.setenv('TOKENSCOPE_RETENTION_SECONDS', str(2 * DAY))
    world.sql('DELETE FROM requests WHERE started_at < ?', world.now - 2 * DAY)
    world.sql("INSERT INTO observer_health (name, count) VALUES ('pruned', 100) ON CONFLICT (name) DO UPDATE SET count = 100")
    state, m = monitoring(world, fid)
    assert (state, m['result']) == ('verified', 'cannot_tell') and 'no longer all stored' in m['reason'], m


def test_a_pass_rate_that_fell_ends_it_too(world):
    fid, _ = verified(world)
    world.work(STEADY, days=3, passed=15)
    state, m = monitoring(world, fid)
    assert state == 'no_longer_holds' and 'pass rate fell' in m['reason'] and 'no longer 10%' not in m['reason']


@pytest.mark.parametrize('later, why', [
    (dict(shape=BROKEN, n=5), 'too little data'),
    (dict(shape=BROKEN, project='/w/beta'), 'project mix shifted'),
    (dict(shape=BROKEN, project=None), 'project of these calls is not recorded'),
    (dict(shape=BROKEN, reported=False), 'unknown'),
    (dict(shape=BROKEN, session=False, passed=None), 'too little data'),
    (dict(shape=STEADY, passed=None), 'pass rate: not checked'),
    (dict(shape=STEADY, project='/w/beta'), 'project mix shifted')])
def test_what_does_not_settle_it_is_cannot_tell(world, later, why):
    fid, _ = verified(world)
    world.work(days=3, **later)
    state, m = monitoring(world, fid)
    assert (state, m['result']) == ('verified', 'cannot_tell') and why in m['reason'], m
    assert 'cannot tell' in world.optimise('--explain', fid) and 'NO LONGER HOLDS' not in world.optimise()


@pytest.mark.parametrize('control, want', [(BROKEN, 'no_longer_holds'), (TRIPLE, 'cannot_tell')])
def test_a_control_that_rose_as_well_leaves_the_cause_open(world, control, want):
    fid, _ = verified(world, control=True)
    world.work(control, days=3, profile='coder', passed=None)
    world.now -= 3 * DAY
    world.work(BROKEN, days=3)
    _, m = monitoring(world, fid)
    assert m['result'] == want and (want != 'cannot_tell' or 'control profile coder may have risen' in m['reason']), m


def test_a_control_with_too_little_data_does_not_hide_a_rise(world):
    fid, _ = verified(world, control=True)
    world.work(BROKEN, days=3)
    _, m = monitoring(world, fid)
    assert m['result'] == 'no_longer_holds' and 'control not checked: too little data' in m['notes'], m


def test_another_recorded_change_on_the_profile_leaves_the_cause_open(world):
    fid, _ = verified(world)
    world.experiment('start', 'other', '--lever', 'x', '--from', 'now', '--finding', fid)
    world.work(BROKEN, days=3)
    m = world.life(fid)['experiments'][0]['monitoring']
    assert m['result'] == 'cannot_tell' and 'before other began' in m['notes'][0]


def test_another_change_during_the_experiment_leaves_every_later_answer_open(world):
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'one', '--lever', 'x', '--from', 'now', '--finding', fid)
    world.work(STEADY, days=0.5)
    world.experiment('start', 'two', '--lever', 'y', '--from', 'now', '--finding', fid)
    world.work(STEADY, days=0.5)
    world.experiment('stop', 'one')
    world.work(BROKEN, days=3)
    e = world.life(fid)['experiments'][0]
    assert e['verdict'] == 'improved' and e['monitoring']['result'] == 'cannot_tell'


def test_trying_again_does_not_hide_that_the_first_one_lapsed(world):
    fid, _ = verified(world)
    world.work(BROKEN, n=120, days=3)
    world.run(world.life(fid)['next']['command'])
    world.work(STEADY)
    life = world.life(fid)
    assert life['state'] == 'running' and life['experiments'][0]['state'] == 'no_longer_holds' and f'NO LONGER HOLDS: {fid}' in world.optimise()
    world.experiment('stop', f'{fid.lower()}-2')
    assert [e['state'] for e in world.life(fid)['experiments']] == ['no_longer_holds', 'verified'] and 'NO LONGER HOLDS:' not in world.optimise()


def test_hiding_usage_only_withdraws_an_answer(world):
    fid, _ = verified(world)
    since = world.now
    world.work(BROKEN, days=3)
    seen = [monitoring(world, fid)[1]['result']]
    for share in (30, 70, 100):
        world.sql('UPDATE requests SET input_tokens = NULL, output_tokens = NULL, cached_input_tokens = NULL, cache_write_tokens = NULL '
                  'WHERE started_at > ? AND rowid % 100 < ?', since, share)
        seen.append(monitoring(world, fid)[1]['result'])
    assert seen[0] == 'no_longer_holds' and seen[-1] == 'cannot_tell' and 'holds' not in seen
    assert 'no_longer_holds' not in seen[seen.index('cannot_tell'):]


# --- the record ---------------------------------------------------------------------------------------------------------

def test_an_experiment_linked_after_it_began_says_so(world):
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'mine', '--lever', 'x', '--from', 'now')
    world.work(STEADY)
    world.experiment('stop', 'mine')
    out = world.experiment('link', fid, '--experiment', 'mine')
    assert f'recorded against {fid}' in out and 'result recorded' in out and ': improved' in out
    life = world.life(fid)
    assert life['state'] == 'verified' and life['experiments'][0]['linked_after_start']
    assert 'AFTER IT BEGAN' in world.optimise('--explain', fid)
    assert 'already recorded' in world.experiment('link', fid, '--experiment', 'mine', code=2)


def test_a_start_dated_back_is_marked_as_well(world):
    world.work(BROKEN)
    fid, start = world.found()['id'], time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(world.now))
    world.work(STEADY)
    world.experiment('start', 'late', '--lever', 'x', '--from', start, '--finding', fid)
    assert world.life(fid)['experiments'][0]['linked_after_start']


def test_an_unknown_finding_records_nothing(world):
    world.work(BROKEN)
    assert 'no single finding' in world.experiment('start', 'e', '--lever', 'x', '--from', 'now', '--finding', 'R04-000000', code=2)
    assert not world.store.exists() and not findings.log_path(world.home).exists()


@pytest.mark.parametrize('damage', ['torn', 'edited', 'lost link', 'not text', 'newer'])
def test_a_damaged_log_withholds_every_verdict(world, damage):
    fid, _ = verified(world)
    path = findings.log_path(world.home)
    lines = path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 2
    if damage == 'not text':
        path.write_bytes(b'\xff\xfe\x00')
    else:
        path.write_text('\n'.join({
            'torn': [lines[0], lines[1][:200]], 'lost link': [lines[1]], 'newer': [*lines, json.dumps(dict(v=2, event='link'))],
            'edited': [lines[0], lines[1].replace('"quality":"held"', '"quality":"unclear"')]}[damage]), encoding='utf-8')
    d = world.doc()
    assert d['lifecycle']['log'] == 'damaged' and {f['lifecycle']['state'] for f in d['findings']} == {'withheld'}
    assert fid in {f['id'] for f in d['findings']}
    assert 'every verdict in it is withheld' in world.optimise('--status')
    before = path.read_bytes()
    world.experiment('start', 'more', '--lever', 'x', '--from', 'now', '--finding', fid, code=2)
    assert path.read_bytes() == before


def test_a_damaged_log_does_not_stop_other_experiments_from_being_stopped(world):
    fid = tried(world)
    world.experiment('start', 'plain', '--lever', 'x', '--from', 'now')
    path = findings.log_path(world.home)
    path.write_text(path.read_text(encoding='utf-8') + '{"v":1,"ev', encoding='utf-8')
    out = world.experiment('stop', 'plain')
    assert 'stopped plain' in out and 'log is damaged' in out
    assert 'nothing was recorded' in world.experiment('stop', f'{fid.lower()}-1', code=2)


def test_reports_write_nothing_and_the_log_holds_no_private_data(world):
    fid = tried(world)
    world.experiment('stop', f'{fid.lower()}-1')
    files = {p: p.read_bytes() for p in world.home.rglob('*') if p.is_file() and not p.name.endswith(('-wal', '-shm'))}
    for args in (('--json',), ('--status',), ('--explain', fid)):
        world.optimise(*args)
    assert {p: p.read_bytes() for p in files} == files
    text = findings.log_path(world.home).read_text(encoding='utf-8')
    assert not any(x in text for x in ('alpha', 'w2-', 'w3-', world.home.name + '/', str(world.home).replace('\\', '\\\\')))


def test_a_result_is_recorded_once_and_does_not_fade_with_the_ledger(world):
    fid, _ = verified(world)
    before = findings.log_path(world.home).read_bytes()
    world.sql('DELETE FROM requests')
    world.experiment('stop', f'{fid.lower()}-1')
    assert findings.log_path(world.home).read_bytes() == before and world.life(fid)['state'] == 'verified'


# --- suites -------------------------------------------------------------------------------------------------------------

def suite_run(world, run_id, cost, passed=60, n=60, label='base', models=None):
    spent = lambda i: dict(status='known', **({'models': models} if models else {}), weighted=cost + i % 5, weighted_bounds=[cost + i % 5] * 2, ttfc_s=[], failed_calls=0, calls=1, transcript_calls=0)
    m = dict(version=1, run_id=run_id, suite='s', suite_sha256='a' * 64, label=label, env={}, started='x', started_at=world.now, pricing=ev.pricing.record({}, ['default']),
             attempts=[dict(task=f't{i % 6}', attempt=i, passed=i < passed, started_at=world.now + i, ended_at=world.now + i + 1, cost=spent(i))
                       for i in range(n)])
    path = ev._manifest_path(world.home, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(m), encoding='utf-8')
    world.now += 3600


def test_a_suite_run_again_with_a_lower_pass_rate_ends_it(world):
    world.work(BROKEN)
    fid = world.found()['id']
    for run_id, cost, passed, label in (('b', 1000, 60, 'base'), ('h1', 500, 60, 'new'), ('h2', 500, 30, 'new'), ('h3', 500, 30, 'different')):
        suite_run(world, run_id, cost, passed=passed, label=label)
    world.experiment('link', fid, '--eval', 'b', 'h1')
    world.experiment('link', fid, '--eval', 'b', 'h3')  # another configuration: a trial of its own, no repeat
    assert [e['state'] for e in world.life(fid)['experiments']] == ['verified', 'rejected']
    world.experiment('link', fid, '--eval', 'b', 'h2')
    assert [e['state'] for e in world.life(fid)['experiments']] == ['no_longer_holds', 'rejected', 'rejected']


def test_an_eval_is_recorded_before_it_runs_and_run_again_to_monitor(world):
    world.work(BROKEN)
    fid = world.found()['id']
    suite_run(world, 'r-base', 1000)
    world.experiment('link', fid, '--eval', 'r-base', 'r-new')
    life = world.life(fid)
    assert life['state'] == 'planned' and life['next']['command'].endswith('--run-id r-new')
    world.now += 1
    suite_run(world, 'r-new', 500, label='new')
    life = world.life(fid)
    assert life['state'] == 'verified' and not life['experiments'][0]['linked_after_start']
    assert life['experiments'][0]['monitoring']['result'] == 'cannot_tell' and f'link {fid} --eval r-base' in life['next']['command']
    for run_id, cost, want in (('r-2', 500, 'holds'), ('r-3', 1000, 'no_longer_holds')):
        world.experiment('link', fid, '--eval', 'r-base', run_id)
        suite_run(world, run_id, cost, label='new')
        life = world.life(fid)
        assert life['experiments'][0]['monitoring']['result'] == want and life['experiments'][-1]['recheck_of'] == 'r-new'
    assert life['state'] == 'no_longer_holds'


def test_a_suite_run_again_on_another_model_says_nothing_about_the_change(world):
    world.work(BROKEN)
    fid = world.found()['id']
    for run_id, cost, label, model in (('b', 1000, 'base', 'm-1'), ('h1', 500, 'new', 'm-1[1m]'), ('h2', 2000, 'new', 'm-2'), ('h3', 500, 'new', 'm-2'),
                                       ('h4', 2000, 'new', 'm-1')):
        suite_run(world, run_id, cost, label=label, models=[model])
    for run_id, want in (('h1', None), ('h2', 'cannot_tell'), ('h3', 'cannot_tell'), ('h4', 'no_longer_holds')):
        world.experiment('link', fid, '--eval', 'b', run_id)
        first = world.life(fid)['experiments'][0]
        if want:
            assert first['monitoring']['result'] == want, run_id
            assert ('on other models: m-1, then m-2' in first['monitoring']['reason']) is (want == 'cannot_tell')
            assert first['state'] == ('verified' if want == 'cannot_tell' else want)


@pytest.mark.parametrize('cost, passed, n, state', [
    (500, 30, 60, 'rejected'), (1500, 60, 60, 'rejected'), (1000, 60, 60, 'inconclusive'), (500, 10, 10, 'unconfirmed')])
def test_an_eval_ends_as_eval_compare_says(world, cost, passed, n, state):
    world.work(BROKEN)
    fid = world.found()['id']
    suite_run(world, 'b', 1000, passed=n, n=n)
    suite_run(world, 'h', cost, passed=passed, n=n, label='new')
    world.experiment('link', fid, '--eval', 'b', 'h')
    life = world.life(fid)
    assert life['state'] == state and life['experiments'][0]['linked_after_start'], life
    ev._manifest_path(world.home, 'h').write_text('{', encoding='utf-8')
    assert world.life(fid)['state'] == 'withheld'


def test_a_paired_experiment_that_was_not_run_is_planned(world):
    world.work(BROKEN)
    fid = world.found()['id']
    world.experiment('link', fid, '--compress', 'cce1')
    assert world.life(fid)['state'] == 'planned'
    world.experiment('link', fid, '--compress', '../x', code=2)


@pytest.mark.parametrize('comparisons, state', [
    ([('non-inferior within margin', 'saves', True)], 'verified'), ([('quality cost detected', 'saves', False)], 'rejected'),
    ([('inconclusive', 'costs more', False)], 'rejected'), ([('inconclusive', 'saves', False)], 'inconclusive'),
    ([('quality cost detected', 'saves', False), ('inconclusive', None, False)], 'inconclusive')])
def test_a_paired_experiment_ends_as_its_report_says(tmp_path, monkeypatch, comparisons, state):
    monkeypatch.setattr(findings.compressexp, 'load_manifest', lambda home, name: dict(schedule=[dict(run_id='x.a.b0')], status='complete'))
    monkeypatch.setattr(findings.compressexp, 'report', lambda home, name: dict(comparisons=[
        dict(arm='a', task_type=f't{i}', verdict=v, cost_ratio=c and dict(verdict=c), recommended=ok) for i, (v, c, ok) in enumerate(comparisons)]))
    assert findings._paired(dict(name='x', at=0), tmp_path)[0]['state'] == state


@pytest.mark.parametrize('status', ['complete', 'stopped'])
def test_a_paired_experiment_whose_conditions_are_not_met_is_neither_verified_nor_rejected(tmp_path, monkeypatch, status):
    monkeypatch.setattr(findings.compressexp, 'load_manifest', lambda home, name: dict(schedule=[dict(run_id='x.a.b0')], status=status))
    monkeypatch.setattr(findings.compressexp, 'report', lambda home, name: dict(comparisons=[
        dict(arm='a', task_type='t', verdict='quality cost detected', cost_ratio=dict(verdict='costs more'), recommended=False,
             conditions_not_met=['failed: x'])]))
    got = findings._paired(dict(name='x', at=0), tmp_path)[0]
    assert got['state'] == 'inconclusive' and 'no result about the treatment' in got['reason']


@pytest.mark.parametrize('verdict, state', [
    ('improved', 'verified'), ('improved (control not checked)', 'unconfirmed'), ('improved per recorded call (quality unclear)', 'unconfirmed'),
    ('worse', 'rejected'), ('rejected (cost per accepted task rose)', 'rejected'), ('no detectable change (quality regressed)', 'rejected'),
    ('no detectable change', 'inconclusive'), ('too little data', 'inconclusive'), ('inconclusive (outcome store damaged)', 'inconclusive')])
def test_only_a_plain_improved_is_verified(verdict, state):
    assert findings._period_state(verdict) == state


# --- ids ----------------------------------------------------------------------------------------------------------------

def ids(home, **kw):
    return {f['id']: (f['rule'], f['scope'].get('association')) for f in op.build(home, lifecycle=False, **kw)['findings']}


def test_ids_survive_time_windows_row_order_and_size(world, monkeypatch):
    world.work(BROKEN)
    first = {k for k, (rule, _) in ids(world.home).items() if rule in ('R04', 'R05')}
    assert len(first) == 2
    world.work(BROKEN, n=90, days=0.9)
    real = sources.load_attempts

    def shuffled(*a, **k):
        rows = list(real(*a, **k))
        random.Random(3).shuffle(rows)
        return rows
    monkeypatch.setattr(sources, 'load_attempts', shuffled)
    for kw in ({}, dict(days=1), dict(days=30), dict(source='all'), dict(now=world.now + DAY)):
        assert first <= set(ids(world.home, **kw)), kw


def test_ids_tell_subjects_apart(world):
    world.work(BROKEN)
    world.now -= DAY
    world.work(BROKEN, profile='coder', project='/w/beta')

    def r04(**kw):
        return next(k for k, v in ids(world.home, **kw).items() if v == ('R04', 'unexplained'))
    views = [r04(), r04(only=['default']), r04(only=['coder']), r04(project='alpha'), r04(project='beta'), r04(project='beta', only=['coder'])]
    assert len(set(views)) == len(views)
    assert r04(only=['coder', 'default']) == r04(only=['default', 'coder', 'coder'])


def test_ids_say_whose_tool_results_they_are_about():
    def at(source, tool):
        big = [dict(tool=tool, session=f's{i}', chars=400_000, later_calls=4, bounded=True, path=None, ts=1.0 * i, unreferenced=False) for i in range(5)]
        return next(f['id'] for f in op.build('.', snap=op.Snapshot.of(source=source, results=big))['findings'] if f['rule'] == 'R01')
    seen = [at('hermes', 'x'), at('hermes', 'y'), at('claude-code', 'x'), at('all', 'x')]
    assert len(set(seen)) == 4 and seen[0] == op._fid('R01', 'x')


def test_a_finding_of_one_view_is_followed_from_that_view(world):
    world.work(BROKEN)
    world.now -= DAY
    world.work(BROKEN, profile='coder')
    d = json.loads(world.optimise('--profile', 'coder', '--project', 'alpha', '--json'))
    f = next(f for f in d['findings'] if f['scope'].get('association') == 'unexplained')
    assert '--profile coder --project alpha --finding' in f['lifecycle']['next']['command']
    world.run(f['lifecycle']['next']['command'])
    assert '(found with --profile coder --project alpha)' in world.optimise('--status')
    assert 'experiment running' in world.optimise('--explain', f['id'])


# --- frozen numbers -----------------------------------------------------------------------------------------------------

def windows(world, n):
    """window_metrics of the last n days, oldest first."""
    rows, meta = sources.load_attempts(world.home), sources.load_sessions(world.home)
    return [ex.window_metrics(rows, meta, {}, world.now - i * DAY, world.now - (i - 1) * DAY) for i in range(n, 0, -1)]


def test_a_frozen_window_compares_as_the_window_did(world):
    world.work(BROKEN)
    world.work(STEADY)
    world.work(BROKEN, reported=False)
    ws = windows(world, 3)
    for x in ws:
        for y in ws:
            again = [ex.thaw(json.loads(json.dumps(ex.freeze(m), allow_nan=False))) for m in (x, y)]
            assert ex.compare(*again) == ex.compare(x, y) and ex.lapsed(*again) == ex.lapsed(x, y)


def test_lapsed_needs_the_ten_percent_to_be_surely_gone(world):
    for shape in (BROKEN, STEADY, BROKEN):
        world.work(shape)
    before, after, later = windows(world, 3)
    assert ex.lapsed(before, later) and not ex.lapsed(before, after)


def test_a_snapshot_in_memory_has_no_lifecycle():
    assert 'lifecycle' not in op.build('.', snap=op.Snapshot.of()) and not Path('tokenscope/findings.jsonl').exists()
