"""A verdict, an exit code or a kept result is not given when the automatic update before it could not read the newest usage (#244)."""
import json
import os
import sqlite3
import time
from contextlib import closing

import pytest

import test_anomalies
import test_budgets
import test_findings
import test_history
import test_route_recommend
from test_json_schemas import SCHEMAS, check
from test_refresh import POSIX_MODES, VARIABLE, ago, idle, long_ago
from test_reingest import MODULE, files
from tokenscope import experiment as ex, findings, history, hookrun, refresh, sdk
from tokenscope.cli import main

LIMIT = '100000'  # `filled` has used less, `spend` uses more


def filled(agent, tmp_path, monkeypatch):
    """(the agent's folder, a home that has ingested it): over a day of record, so a daily rule can be ok."""
    root, home = files(agent, tmp_path / agent, {'old': ago(30 * 3600), 'first': ago(7200)}), tmp_path / 'home'
    monkeypatch.setenv(VARIABLE[agent], str(root))
    MODULE[agent].ingest(MODULE[agent].default_dir(), home)
    return root, home


def entry(state='running', updated_at=0.0, agent='claude-code'):
    why = refresh.WHY.get(state)
    return dict(agent=f'agent:{agent}', label=refresh.AGENTS[agent][0], state=state, updated_at=updated_at,
                note=why and why.format(agent=agent, variable=''))


@pytest.fixture(autouse=True)
def no_longer(monkeypatch):
    """What happens when the time is over; tests/test_check_waits.py has the waiting."""
    monkeypatch.setattr(refresh, 'WAIT', 0)


def told(monkeypatch, *entries):
    """As if the automatic update had ended like that."""
    monkeypatch.setattr(refresh, 'update', lambda *a, **kw: list(entries))


def spend(agent, root):
    files(agent, root, {'large': ago(3600, 1500)})


def gate(capsys, home, *args, code):
    capsys.readouterr()
    assert main(['check', '--home', str(home), '--max-day', LIMIT, *args]) == code
    return capsys.readouterr()


# ---- check -------------------------------------------------------------------------------------------------------------

@pytest.fixture
def behind(tmp_path, monkeypatch):
    """(home, agent folder) of a ledger that has not seen the usage that breaks the limit; the update is on."""
    root, home = filled('claude-code', tmp_path, monkeypatch)
    monkeypatch.delenv(refresh.SWITCH)
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    long_ago(home, 'claude-code')
    spend('claude-code', root)
    return home, root


def judged(capsys, home, state):
    """`check` in that state says unknown, why and what to do, in text and JSON; without --strict the exit code is 0."""
    out = gate(capsys, home, '--strict', code=4).out
    assert 'UNKNOWN weighted_day' in out and 'the newest usage of Claude Code is missing' in out
    assert refresh.WHY[state].format(agent='claude-code') in out
    if state in ('running', 'busy'):
        assert 'look again' in out.lower()
    out = gate(capsys, home, '--strict', '--json', code=4)
    d = json.loads(out.out)
    assert check(SCHEMAS / 'check.json', d) == [] and 'Claude Code' in out.err
    r, = d['rules']
    assert (r['status'], r['state'], r['observed_max']) == ('unknown', 'measurement_unavailable', None)
    assert [(e['agent'], e['state']) for e in d['not_up_to_date']] == [('agent:claude-code', state)]
    gate(capsys, home, code=0)


def test_check_is_unknown_while_another_ingest_holds_the_lock(behind, monkeypatch, capsys):
    home, _ = behind
    lock = hookrun._state_dir(home) / 'claude-code.lock'
    lock.write_text(str(os.getpid()))
    monkeypatch.setattr(refresh, 'LIMIT', 0.1)
    judged(capsys, home, 'busy')
    lock.unlink()
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    assert 'BREACH' in gate(capsys, home, '--strict', code=1).out


def test_check_is_unknown_while_a_large_catch_up_still_runs(behind, monkeypatch, capsys):
    home, _ = behind
    monkeypatch.setattr(refresh, 'LIMIT', 0.2)
    with closing(sqlite3.connect(sdk.ledger_path(home, 'claude-code'), isolation_level=None)) as db:
        db.execute('BEGIN IMMEDIATE')  # the ingest waits for the ledger
        judged(capsys, home, 'running')
        idle(home, 'claude-code')
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    assert main(['ingest', 'claude-code', '--home', str(home)]) == 0  # what the line says to do
    assert 'BREACH' in gate(capsys, home, '--strict', code=1).out


def test_check_is_unknown_when_the_update_failed(behind, monkeypatch, capsys):
    def broken(*a):
        raise RuntimeError
    monkeypatch.setattr(hookrun, '_popen', broken)
    monkeypatch.setattr(refresh, 'PAUSE', 0)
    judged(capsys, behind[0], 'failed')


@POSIX_MODES
def test_check_is_unknown_when_a_transcript_or_the_home_is_closed(behind, capsys):
    home, root = behind
    large, hooks = root / 'projects' / 'p' / 'large.jsonl', hookrun._state_dir(home)
    large.chmod(0)
    try:
        judged(capsys, home, 'unreadable')
    finally:
        large.chmod(0o600)
    for p in hooks.iterdir():
        p.unlink()
    hooks.rmdir()
    hooks.parent.chmod(0o500)
    try:
        judged(capsys, home, 'read_only')
    finally:
        hooks.parent.chmod(0o700)


def test_check_only_minds_the_agents_it_reads(tmp_path, monkeypatch, capsys):
    _, home = filled('claude-code', tmp_path, monkeypatch)
    root, _ = filled('codex', tmp_path, monkeypatch)
    monkeypatch.delenv(refresh.SWITCH)
    monkeypatch.setattr(refresh, 'LIMIT', 0.1)
    long_ago(home, 'codex')
    files('codex', root, {'later': ago(1800)})
    (hookrun._state_dir(home) / 'codex.lock').write_text(str(os.getpid()))
    assert 'usage of Codex is missing' in gate(capsys, home, '--strict', code=4).out
    gate(capsys, home, '--strict', '--profile', 'agent:claude-code', code=0)
    gate(capsys, home, '--strict', '--no-ingest', code=0)  # asked to judge what is stored


@pytest.mark.parametrize('state', ['updated', 'current', 'off', 'missing', 'other_folder', 'unlinked'])
def test_the_other_states_do_not_change_a_verdict(tmp_path, monkeypatch, capsys, state):
    _, home = filled('claude-code', tmp_path, monkeypatch)
    told(monkeypatch, entry(state))
    gate(capsys, home, '--strict', code=0)


def test_a_breach_stays_and_every_other_rule_is_unknown(tmp_path, monkeypatch, capsys):
    _, home = filled('claude-code', tmp_path, monkeypatch)
    told(monkeypatch, entry())
    (home / 'tokenscope' / 'budgets.json').write_text(json.dumps(
        {'routes': {'anthropic': {'max_weighted_5h': 1, 'max_weighted_day': 10**6}}}), encoding='utf-8')
    d = json.loads(gate(capsys, home, '--max-week', '1e6', '--max-context-pct', '99', '--max-rebuilds-per-day', '9',
                        '--max-waste-per-day', '1e6', '--json', code=1).out)
    assert len(d['rules']) == 7
    for r in d['rules']:
        assert r['status'] == ('breach' if r['limit'] == 1 else 'unknown') and ('is missing' in r['reason']) == (r['limit'] != 1), r


# ---- experiments and what is known of a finding ------------------------------------------------------------------------

class World(test_findings.World):
    def cli(self, *args, code=0):
        text = super().cli(*args, code=code)
        return text.split('\ntokenscope: ')[0] if '--json' in args else text  # without the line on stderr


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    return World(tmp_path / 'home', monkeypatch, capsys)


def reported(world, name):
    return json.loads(world.experiment('report', name, '--json'))


def test_experiment_stop_keeps_no_result_before_the_newest_usage_is_read(tmp_path, monkeypatch, capsys):
    root, home = filled('claude-code', tmp_path, monkeypatch)
    store = tmp_path / 'experiments.json'
    base, start = ['experiment', '--store', str(store), '--home', str(home)], time.localtime(time.time() - 5400)
    assert main([*base, 'start', 'e', '--lever', 'x', '--from', time.strftime('%Y-%m-%dT%H:%M:%S', start), '--profile', 'agent:claude-code']) == 0
    monkeypatch.delenv(refresh.SWITCH)
    monkeypatch.setattr(refresh, 'LIMIT', 0.1)
    long_ago(home, 'claude-code')
    spend('claude-code', root)
    lock = hookrun._state_dir(home) / 'claude-code.lock'
    lock.write_text(str(os.getpid()))
    capsys.readouterr()
    assert main([*base, 'stop', 'e']) == 0
    err = capsys.readouterr().err
    assert 'the result was not kept' in err and '`tokenscope experiment stop e` again' in err and '--no-ingest' in err
    e = ex.find(store, 'e')
    assert e['stopped_at'] and 'result' not in e
    lock.unlink()
    monkeypatch.setattr(refresh, 'LIMIT', 30)
    assert main([*base, 'stop', 'e']) == 0
    again = ex.find(store, 'e')
    assert again['stopped_at'] == e['stopped_at'] and again['result']['sessions'] == [1, 1]  # the later session is in it


def test_a_result_is_recorded_against_a_finding_only_with_the_newest_usage(world, monkeypatch):
    fid = test_findings.tried(world)
    name, log = f'{fid.lower()}-1', findings.log_path(world.home)
    told(monkeypatch, entry(updated_at=world.now - 600))
    e, = world.life(fid)['experiments']
    assert (e['state'], e['verdict']) == ('running', None) and 'Claude Code is missing' in e['reason']
    r = reported(world, name)
    assert r['verdict'] == ex.NOT_READ and 'Claude Code is missing' in r['next'][0] and not any('run longer' in x for x in r['next'])
    assert f'VERDICT: {ex.NOT_READ}' in world.experiment('report', name)
    before = log.read_bytes()
    assert 'no result was recorded' in world.experiment('stop', name, code=2) and log.read_bytes() == before
    # read since it was stopped: all of its calls are there, whatever goes wrong now
    world.now += 600
    told(monkeypatch, entry(updated_at=world.now))
    assert reported(world, name)['verdict'] == 'improved' and ': improved' in world.experiment('stop', name)


def test_whether_an_improvement_still_holds_waits_for_the_newest_usage(world, monkeypatch):
    fid, _ = test_findings.verified(world)
    world.work(test_findings.BROKEN, days=3)
    with monkeypatch.context() as m:
        told(m, entry('busy', world.now - 600))
        state, got = test_findings.monitoring(world, fid)
        assert (state, got['result']) == ('verified', 'cannot_tell') and 'another ingest is running' in got['reason']
        assert 'NO LONGER HOLDS' not in world.optimise('--status')
    assert f'NO LONGER HOLDS: {fid}' in world.optimise('--status')


def test_linking_a_stopped_experiment_is_no_way_around_it(world, monkeypatch):
    world.work(test_findings.BROKEN)
    fid = world.found()['id']
    world.experiment('start', 'mine', '--lever', 'x', '--from', 'now')
    world.work(test_findings.STEADY)
    with monkeypatch.context() as m:
        told(m, entry(updated_at=world.now - 600))
        assert 'the result was not kept' in world.experiment('stop', 'mine')
        out = world.experiment('link', fid, '--experiment', 'mine', code=2)
        assert '`tokenscope experiment stop mine` again' in out and 'result recorded' not in out
    assert ': improved' in world.experiment('stop', 'mine')  # what the message says to do


# ---- the other verdicts ------------------------------------------------------------------------------------------------

def test_no_anomaly_is_not_established_without_the_newest_usage(tmp_path, monkeypatch, capsys):
    quiet, spiky = (test_anomalies.home_of(tmp_path / n, spike=s) for n, s in (('a', None), ('b', 300_000)))
    told(monkeypatch, entry())

    def run(home, *args):
        capsys.readouterr()
        return main(['anomalies', '--home', str(home), *args]), capsys.readouterr().out
    code, out = run(quiet, '--fail-on-anomaly')
    assert code == 4 and 'INCOMPLETE: the newest usage of Claude Code is missing' in out
    code, out = run(quiet, '--fail-on-anomaly', '--json')
    assert code == 4 and json.loads(out)['not_up_to_date'][0]['agent'] == 'agent:claude-code'
    assert run(quiet)[0] == 0 and run(spiky, '--fail-on-anomaly')[0] == 1
    assert run(quiet, '--fail-on-anomaly', '--profile', 'default')[0] == 0  # it does not read that agent


def test_history_gives_no_answer_for_a_period_that_was_not_read_to_its_end(tmp_path, monkeypatch, capsys):
    test_history.world(tmp_path, passed=(1, 1))
    monkeypatch.setattr(time, 'time', lambda: test_history.T)
    here = lambda at=0.0: dict(entry(updated_at=at), agent='default')  # noqa: E731 - the ledger of this world
    assert test_history.ask(tmp_path)['answer'] == 'yes'
    d = test_history.ask(tmp_path, behind=[here()])
    assert d['answer'] == 'cannot_tell' and d['verdict'] is None and d['cost']['rel'] is None
    assert any('newest usage of Claude Code is missing' in r for r in d['reasons'])
    assert all(c['answer'] == 'cannot_tell' for c in d['configuration'])
    midnight, store = test_history.D * history.DAY, str(tmp_path / 'none.json')
    for e, answer in ((here(midnight - 1), 'cannot_tell'), (here(midnight + 1), 'yes'),  # today is in neither period
                      (entry(), 'yes')):  # an agent without calls here
        told(monkeypatch, e)
        capsys.readouterr()
        assert main(['history', '--home', str(tmp_path), '--store', store, '--json']) == 0
        assert json.loads(capsys.readouterr().out)['answer'] == answer


def test_no_route_or_model_is_called_better_without_the_newest_usage(tmp_path, monkeypatch, capsys):
    home, policy = test_route_recommend.build(tmp_path), tmp_path / 'policy.json'
    late = 'newest usage of Claude Code is missing'

    def run(*args):
        capsys.readouterr()
        assert main([*args, '--home', str(home), *test_route_recommend.BASE, '--json']) == 0
        return json.loads(capsys.readouterr().out)
    recommend = ('route', 'recommend', '--quality-target', '0.7', '--write', str(policy))
    simulate, other = ('route', 'simulate', str(policy), '--quality-target', '0.7'), ('counterfactual', '--to', 'big')
    with monkeypatch.context() as m:
        told(m, entry())
        d = run(*recommend)
        assert not d['recommended'] and any(late in r for r in d['reasons']) and not policy.exists()
    assert run(*recommend)['recommended'] and policy.exists()
    assert run(*simulate)['quality']['gate'] == 'verified' and late not in run(*other)['targets'][0]['verdict']
    told(monkeypatch, entry())
    assert run(*simulate)['quality']['gate'] == 'not verified' and late in run(*other)['targets'][0]['verdict']


def test_outcomes_compares_with_a_baseline_only_with_the_newest_usage(tmp_path, monkeypatch, capsys):
    home, base = test_route_recommend.build(tmp_path), tmp_path / 'base.jsonl'
    base.write_bytes((home / 'tokenscope' / 'outcomes.jsonl').read_bytes())
    for entries, text in (((), '+0.0'), ((entry(),), 'not known')):
        told(monkeypatch, *entries)
        capsys.readouterr()
        assert main(['outcomes', '--home', str(home), '--baseline', str(base), '--json']) == 0
        d = json.loads(capsys.readouterr().out)
        assert d['baseline']['difference_text'] == text and d['weighted_per_success']  # the figure is still shown


def test_no_budget_is_written_from_a_ledger_that_is_behind(tmp_path, monkeypatch, capsys):
    home = test_budgets.make_home(tmp_path, [2] * 10)
    budgets = home / 'tokenscope' / 'budgets.json'
    told(monkeypatch, entry())
    code, out, err = test_budgets.run(capsys, 'suggest', '--home', str(home), '--write')
    assert code == 3 and 'not written: the newest usage of Claude Code is missing' in err and 'max_weighted_day' in out and not budgets.exists()
    assert test_budgets.run(capsys, 'suggest', '--home', str(home))[0] == 0
    told(monkeypatch)
    assert test_budgets.run(capsys, 'suggest', '--home', str(home), '--write')[0] == 0 and budgets.exists()


def test_a_command_whose_verdict_reads_every_ledger_updates_every_agent(monkeypatch):
    """`optimise --profile X` judges experiments over all of them (#244)."""
    from tokenscope.cli import build_parser

    asked = []
    monkeypatch.setattr(refresh, 'update', lambda home, only=None, **kw: asked.append(only) or [])
    for words in (['optimise', '--profile', 'coder'], ['optimize', '--profile', 'coder'], ['models', '--profile', 'coder']):
        refresh.around(build_parser().parse_args(words), lambda: 0)
    assert asked[:2] == [None, None] and asked[2]
