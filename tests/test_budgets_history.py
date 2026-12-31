"""#340: a ledger that keeps calls for a week can never hold seven whole days or two whole weeks. `budgets suggest` then takes whole
UTC days from the ledger and the daily history. No threshold is lower, no call counts twice, and what is not known stays out."""
import json
import os
import shutil
import sqlite3
import stat
from collections import defaultdict
from contextlib import closing
from random import Random

import pytest

from test_reingest import DAY, START, clock  # noqa: F401 - clock is a fixture
from tokenscope import budgets, core, history, sdk, sources
from tokenscope.cli import main

BOT, NEW = 'agent:bot', 'agent:new'
TODAY = history.day_of(START)
DAILY, WEEKLY = 'max_weighted_day', 'max_weighted_week'


@pytest.fixture(autouse=True)
def default_settings(monkeypatch, tmp_path):
    for name in (core.RETENTION, core.MAX_BYTES, core.STUDY, 'TOKENSCOPE_HISTORY'):
        monkeypatch.delenv(name, raising=False)
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR'):
        monkeypatch.setenv(name, str(tmp_path / 'none'))


def events(days, agent='bot', size=lambda ago: 10_000, per_day=4, shape=lambda e, ago: e, offset=1800):
    """`per_day` calls on each of the UTC days `days` (how many days ago). 0 is today, of which only the morning has passed: its last call
    is a minute old, so the ledger has just deleted what expired."""
    out = []
    for ago in sorted(days, reverse=True):
        for i in range(per_day):
            at = START - 60 - 600 * i if ago == 0 else (TODAY - ago) * DAY + offset + i * DAY // (per_day + 1)
            out.append(shape(dict(agent=agent, event_id=f'{agent}-{ago}-{i}', session_id=f's{ago}', model='m', outcome='success', started_at=at,
                                  ended_at=at + 1, input_tokens=size(ago), output_tokens=0, cached_input_tokens=0, cache_write_tokens=0), ago))
    return out


def live(clock, home, *found, roll=True, keep=None):  # noqa: F811
    """Record the events as they happen, deleting what expires; the history is brought up to date after each, as a plugin does hourly.
    keep: {agent: days its calls are kept}, for others the default."""
    for e in sorted(found, key=lambda e: e['started_at']):
        clock[0] = e['started_at'] + 2
        if roll:
            history.update(home)
        with pytest.MonkeyPatch.context() as patch:
            if e['agent'] in (keep or {}):
                patch.setenv(core.RETENTION, str(keep[e['agent']] * DAY))
            assert sdk.record_many([e], home) == (1, []), e
    if roll:
        history.update(home)
    clock[0] = START
    return home


def ledger(home, agent='bot'):
    return home / 'tokenscope' / 'agents' / agent / 'tokenscope' / 'ledger.sqlite3'


def sql(home, statement, *args, agent='bot'):
    with closing(sqlite3.connect(history.path_of(ledger(home, agent)))) as db, db:
        return db.execute(statement, args).fetchall()


def suggest(capsys, home, *args):
    code = main(['budgets', 'suggest', '--home', str(home), '--no-ingest', *args, '--json'])
    d = json.loads(capsys.readouterr().out)
    assert main(['budgets', 'suggest', '--home', str(home), '--no-ingest', *args]) == code
    return code, d, {r['key']: r for r in d['rules']}, capsys.readouterr().out


def observed(home, days=28, multipliers=None):
    more = {}
    budgets.observe(home, None, START, days, multipliers, None, more)
    return more


# ---- the problem ----------------------------------------------------------------------------------------------------------

def test_a_week_of_calls_and_a_month_of_history_give_both_limits(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31), size=lambda ago: 10_000 + 100 * ago))
    assert budgets.MIN_PERIODS == {'max_weighted_5h': 7, DAILY: 7, WEEKLY: 2, 'max_cache_rebuilds_per_day': 7, 'max_waste_tokens_per_day': 7}
    assert len(budgets._rolling(tmp_path, None, START, 28, sources.load_attempts(tmp_path), sources.profile_starts(tmp_path), {}, {})[DAILY]['vals']) < 7
    code, d, rules, text = suggest(capsys, tmp_path)
    assert code == 0 and rules[DAILY]['periods'] == rules[WEEKLY]['periods'] == 'utc_days' and rules['max_weighted_5h']['periods'] == 'rolling'
    assert (rules[DAILY]['periods_used'], rules[WEEKLY]['periods_used']) == (28, 4) and rules[DAILY]['excluded_not_covered'] == 0
    assert rules[DAILY]['percentile_value'] == 4 * (10_000 + 100 * 27)  # nearest rank: the second largest of 28
    assert rules[WEEKLY]['percentile_value'] == sum(4 * (10_000 + 100 * ago) for ago in range(22, 29))
    first, last = d['daily_history'][BOT]
    assert first == history.day_text(TODAY - 28) and last <= history.day_text(TODAY - 6)
    assert f'{BOT}: days {first}..{last} come from the daily history' in text and '28 periods of whole UTC days used' in text
    assert 'nothing earlier is counted' not in text


def test_a_hermes_profile_is_read_the_same_way(tmp_path, clock, capsys):  # noqa: F811
    path = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    path.parent.mkdir()
    for e in events(range(31)):
        clock[0] = e['started_at'] + 2
        history.update(tmp_path)
        if path.exists():  # as the plugin's background writer does between calls
            with closing(core.connect_writer(path)) as db:
                core.maintain(db, path, core.DEFAULT_LEDGER_BYTES)
        use = dict(input_tokens=10_000, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0, prompt_tokens=10_000)
        assert core.record(path, 'post_api_request', dict(api_request_id=e['event_id'], session_id=e['session_id'], started_at=e['started_at'],
                                                          ended_at=e['ended_at'], usage=use, provider='p'))
    clock[0] = START
    _, d, rules, _ = suggest(capsys, tmp_path)
    assert d['daily_history']['default'] and rules[DAILY]['periods'] == 'utc_days'
    assert (rules[DAILY]['periods_used'], rules[DAILY]['percentile_value']) == (28, 40_000) and rules[WEEKLY]['percentile_value'] == 280_000


# ---- one kind of period, and every call in one of them -------------------------------------------------------------------------

@pytest.mark.parametrize('seed', range(6))
def test_every_call_of_the_whole_days_counts_once(tmp_path, clock, monkeypatch, seed):  # noqa: F811
    """Whatever the time of day, how long calls are kept and which agents there are: a day has the units its calls had."""
    rng = Random(seed)
    monkeypatch.setattr(f'{__name__}.START', (TODAY * DAY) + rng.randrange(1, DAY))
    monkeypatch.setenv(core.RETENTION, str(int(rng.uniform(1.2, 9.5) * DAY)))
    made = []
    for agent in ('bot', 'new')[:1 + seed % 2]:
        for ago in range(35, -1, -1):
            for i in range(rng.randrange(4)):  # some days have none
                at = (TODAY - ago) * DAY + rng.choice([0, DAY - 1, rng.randrange(DAY)])  # also the first and the last second
                if at < START:
                    made.append(dict(agent=agent, event_id=f'{agent}{ago}.{i}', session_id='s', model='m', outcome='success', started_at=at, ended_at=at,
                                     input_tokens=rng.randrange(1, 10**6), output_tokens=0, cached_input_tokens=0, cache_write_tokens=0))
        made.append(dict(made[-1], event_id=f'{agent}-first', started_at=(TODAY - 36) * DAY, ended_at=(TODAY - 36) * DAY))
    live(clock, tmp_path, *made)
    by = defaultdict(int)
    for e in made:
        by[history.day_of(e['started_at'])] += e['input_tokens']
    clock[0] = START
    found = observed(tmp_path)
    assert found[DAILY]['basis'] == found[WEEKLY]['basis'] == 'utc_days' and not found[DAILY]['floors']
    assert found[DAILY]['vals'] == [by[TODAY - k] for k in range(1, 29)]
    assert found[WEEKLY]['vals'] == [sum(by[TODAY - 7 * w - k] for k in range(1, 8)) for w in range(4)]


def test_an_agent_whose_calls_are_all_stored_beside_one_whose_calls_expired(tmp_path, clock):  # noqa: F811
    """As Claude Code beside Hermes. The first day counts from midnight, not from this time of day, and a day marked in either history is unknown."""
    live(clock, tmp_path, *events(range(31)), *events(range(31), agent='new', offset=2400), keep={'new': 90})
    f = observed(tmp_path)[DAILY]
    assert f['basis'] == 'utc_days' and f['vals'] == [80_000] * 28
    sql(tmp_path, "INSERT INTO gap VALUES (?, ?, 'dropped', 1)", TODAY - 3, TODAY - 3, agent='new')
    f = observed(tmp_path)[DAILY]
    assert f['vals'] == [80_000] * 27 and f['floors'] == [80_000]


def test_a_ledger_that_holds_enough_keeps_its_rolling_periods(tmp_path, clock, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setenv(core.RETENTION, str(60 * DAY))
    live(clock, tmp_path, *events(range(31)))
    monkeypatch.setattr(history, 'past_days', None)  # and the history is not opened for it
    _, d, rules, text = suggest(capsys, tmp_path)
    assert rules[DAILY]['periods'] == 'rolling' and rules[DAILY]['periods_used'] == 28 and rules[DAILY]['busiest_rolling'] is None
    assert d['daily_history'] == {} and 'daily history' not in text


# ---- what is not known stays out ----------------------------------------------------------------------------------------------

def test_a_day_that_lost_calls_is_left_out_and_counted(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31), size=lambda ago: 90_000 if ago in (12, 13) else 10_000))
    before = suggest(capsys, tmp_path)[2]
    assert before[DAILY]['percentile_value'] == 360_000
    for ago, why in ((12, 'pruned'), (13, 'dropped'), (20, 'late'), (3, 'dropped')):  # the last is still in the ledger
        sql(tmp_path, 'INSERT INTO gap VALUES (?, ?, ?, 1)', TODAY - ago, TODAY - ago, why)
    _, _, rules, _ = suggest(capsys, tmp_path)
    assert (rules[DAILY]['periods_used'], rules[DAILY]['excluded_unknown'], rules[DAILY]['excluded_not_covered']) == (24, 4, 0)
    assert rules[DAILY]['percentile_value'] == 360_000  # what those days surely used still counts, or a known use would break the limit
    assert observed(tmp_path)[DAILY]['vals'] == [40_000] * 24
    assert (rules[WEEKLY]['periods_used'], rules[WEEKLY]['excluded_unknown']) == (1, 3) and rules[WEEKLY]['limit'] is None
    assert 'not wholly recorded' in rules[WEEKLY]['advice'] and history.GAPS['pruned'] in rules[WEEKLY]['advice']


def test_unknown_usage_in_the_history_is_not_zero(tmp_path, clock, capsys):  # noqa: F811
    def shape(e, ago):
        if ago == 15 and e['event_id'].endswith('-0'):
            return dict(e, input_tokens=None, output_tokens=None, cached_input_tokens=None, cache_write_tokens=None)
        return dict(e, outcome='failure', input_tokens=None, output_tokens=None, cached_input_tokens=None, cache_write_tokens=None) if ago == 16 else e
    live(clock, tmp_path, *events([d for d in range(31) if d != 17], shape=shape))
    f = observed(tmp_path)[DAILY]
    assert sorted(f['floors']) == [0, 30_000]  # the day with failed attempts only, and the one with an answer of unknown size
    assert sorted(f['vals']) == [0] + [40_000] * 25  # the day without any call was recorded, so it is a 0
    _, d, _, _ = suggest(capsys, tmp_path)
    assert d['failed_calls_left_out'] == 4


def test_an_agent_recorded_for_three_days_holds_the_others_back(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31)), *events(range(4), agent='new', offset=2400))
    code, _, rules, text = suggest(capsys, tmp_path)
    assert rules[DAILY]['limit'] is rules[WEEKLY]['limit'] is None and rules[DAILY]['periods_used'] <= 3
    assert rules[DAILY]['not_recorded_profiles'] == [NEW] and rules[DAILY]['reason'].startswith('not enough history: ')
    advice = rules[DAILY]['advice']
    assert advice in text and f'{NEW} is wholly recorded from {history.day_text(TODAY - 2)} on' in advice
    assert f'enough at the earliest on {history.day_text(TODAY + 5)}' in advice and f'--profile {BOT}' in advice and 'check' in advice
    code, _, rules, _ = suggest(capsys, tmp_path, '--profile', BOT)
    assert code == 0 and rules[DAILY]['limit'] and rules[WEEKLY]['limit']
    clock[0] = (TODAY + 5) * DAY + 60  # the day it named
    live_now = {}
    budgets.observe(tmp_path, None, clock[0], 28, None, None, live_now)
    assert len(live_now[DAILY]['vals']) == 7


def test_the_agent_that_is_a_few_hours_short_is_named(tmp_path, clock, capsys):  # noqa: F811
    """It began seven days and some hours ago, on a day that is therefore not whole, and its ledger still holds every call."""
    live(clock, tmp_path, *events(range(31)), *events(range(8), agent='new', offset=2400), keep={'new': 90})
    r = suggest(capsys, tmp_path)[2][DAILY]
    assert r['periods_used'] == 6 and r['limit'] is None
    assert f'{NEW} is wholly recorded from {history.day_text(TODAY - 6)} on: enough at the earliest on {history.day_text(TODAY + 1)}' in r['advice']
    assert BOT not in r['advice'].split('; ')[0]


def test_an_agent_that_stopped_still_counts_on_the_days_it_was_used(tmp_path, clock, capsys):  # noqa: F811
    """Its ledger has lost every call; without its history the days would look cheaper than they were."""
    live(clock, tmp_path, *events(range(31)), *events(range(15, 31), agent='new', offset=2400))
    with closing(sqlite3.connect(ledger(tmp_path, 'new'))) as db, db:
        n = db.execute('DELETE FROM requests').rowcount
        db.execute('DELETE FROM request_receipts')
        core.add_health(db, {'pruned': n})
    f = observed(tmp_path)[DAILY]
    assert f['vals'] == [40_000] * 14 + [80_000] * 14
    history.path_of(ledger(tmp_path, 'new')).write_bytes(b'not a database')
    _, _, rules, _ = suggest(capsys, tmp_path)
    assert rules[DAILY]['periods'] == 'rolling' and rules[DAILY]['limit'] is None  # it is not known to have been idle
    assert NEW in rules[DAILY]['advice'] and 'cannot be used' in rules[DAILY]['advice']


def test_todays_multipliers_price_the_stored_days(tmp_path, clock, monkeypatch):  # noqa: F811
    live(clock, tmp_path, *events(range(31), shape=lambda e, ago: dict(e, model='big' if ago == 20 else 'm')))
    assert observed(tmp_path, multipliers={'big': 5})[DAILY]['vals'] == [40_000] * 19 + [200_000] + [40_000] * 8
    # a day stored by a version that did not ask which model a session used, and nothing says it now: any multiplier may apply
    sql(tmp_path, 'UPDATE usage SET model = NULL WHERE day = ?', TODAY - 20)
    real = history.Record._doubt_models

    def doubt(self, *args):  # as for a Hermes session that its state.db no longer lists
        real(self, *args)
        for g in self.usage:
            if g['day'] == TODAY - 20:
                g['maybe'] = None
    monkeypatch.setattr(history.Record, '_doubt_models', doubt)
    f = observed(tmp_path, multipliers={'big': 0.5})[DAILY]
    assert len(f['vals']) == 27 and f['floors'] == [20_000] and list(f['marked']) == ['the model of some calls was not stored']
    assert len(observed(tmp_path)[DAILY]['vals']) == 28  # without a multiplier it does not matter


# ---- the limit and `check` --------------------------------------------------------------------------------------------------

def test_it_says_when_check_would_have_reported_the_limit(tmp_path, clock, capsys):  # noqa: F811
    """A burst across midnight is half in one day and half in the next. `check` judges any 24 hours, failed attempts included."""
    def shape(e, ago):
        i = int(e['event_id'].split('-')[-1])
        if ago in (3, 2):  # the last hour of one day and the first of the next
            at = (TODAY - 2) * DAY + (i - 4 if ago == 3 else i) * 600
            return dict(e, started_at=at, ended_at=at + 1, input_tokens=100_000)
        return e
    live(clock, tmp_path, *events(range(31), shape=shape))
    _, _, rules, text = suggest(capsys, tmp_path)
    r = rules[DAILY]
    assert r['percentile_value'] == 400_000 and r['limit'] == 480_000
    assert r['busiest_rolling'] == dict(weighted=800_000, until=f'{history.day_text(TODAY - 2)}T00:30:00Z')
    assert f"up to {r['busiest_rolling']['until']} used at least 800,000" in text and '--headroom' in text
    clock[0] = (TODAY - 2) * DAY + 1801
    assert main(['check', '--home', str(tmp_path), '--no-ingest', '--max-day', str(r['limit'])]) == 1
    capsys.readouterr()
    clock[0] = START
    _, _, rules, text = suggest(capsys, tmp_path, '--headroom', '3')
    assert rules[DAILY]['busiest_rolling'] and 'would have reported' not in text


# ---- the reason lets the user act ---------------------------------------------------------------------------------------------

def test_without_a_history_it_says_how_to_get_one(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31)), roll=False)
    code, d, rules, text = suggest(capsys, tmp_path)
    assert rules[DAILY]['limit'] is None and rules[DAILY]['periods'] == 'rolling' and d['daily_history'] == {}
    assert rules[DAILY]['reason'] == f"not enough history: {rules[DAILY]['periods_used']} covered days (need 7)"
    for key in (DAILY, WEEKLY):
        assert f'the ledger of {BOT} keeps calls for 7 days' in rules[key]['advice'] and 'tokenscope history update' in rules[key]['advice']
    assert list(tmp_path.rglob('*history*')) == []


def test_figures_the_history_does_not_hold_say_so(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31)))
    advice = suggest(capsys, tmp_path)[2]['max_cache_rebuilds_per_day']['advice']
    assert f'the ledger of {BOT} keeps calls for 7 days, and the daily history has no such figure' in advice
    assert f'{core.RETENTION}={8 * DAY}' in advice and 'set this limit yourself' in advice


def test_the_time_it_names_is_long_enough(tmp_path, clock, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setenv(core.RETENTION, str(8 * DAY))
    live(clock, tmp_path, *events(range(31), per_day=12))
    r = suggest(capsys, tmp_path)[2]['max_cache_rebuilds_per_day']
    assert r['periods_used'] == 7 and 'not enough' not in r['reason']


def test_too_few_days_asked_for(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path, *events(range(31)))
    _, _, rules, _ = suggest(capsys, tmp_path, '--days', '7')
    assert rules[DAILY]['periods_used'] == 7 and rules[DAILY]['limit'] and '--days 14' in rules[WEEKLY]['advice']
    _, _, rules, _ = suggest(capsys, tmp_path, '--days', '5')
    assert '--days 7' in rules[DAILY]['advice'] and '--days 14' in rules[WEEKLY]['advice']


def test_an_empty_home_says_that_nothing_is_recorded(tmp_path, capsys):
    (tmp_path / 'tokenscope').mkdir()
    code, d, rules, _ = suggest(capsys, tmp_path)
    assert code == 3 and d['budgets'] == {} and 'no call is recorded' in rules[DAILY]['advice']


# ---- it only reads ---------------------------------------------------------------------------------------------------------

@pytest.mark.skipif(os.name == 'nt' or not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='needs folders that cannot be written')
def test_a_home_that_cannot_be_written(tmp_path, clock, capsys):  # noqa: F811
    live(clock, tmp_path / 'made', *events(range(31)))
    home = tmp_path / 'home'
    shutil.copytree(tmp_path / 'made', home)
    paths = [home, *home.rglob('*')]
    state = {p: p.read_bytes() for p in paths if p.is_file()}
    try:
        for p in paths:
            p.chmod(stat.S_IRUSR | (stat.S_IXUSR if p.is_dir() else 0))
        _, _, rules, _ = suggest(capsys, home)
        assert rules[DAILY]['periods_used'] == 28 and rules[WEEKLY]['limit']
        assert {p: p.read_bytes() for p in home.rglob('*') if p.is_file()} == state
    finally:
        for p in paths:
            p.chmod(stat.S_IRWXU)
