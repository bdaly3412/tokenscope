"""What can be said at the default retention of seven days, for calls that no file holds (Hermes, the SDK): experiments (#253)."""
import json
import time
from random import Random

import pytest

from test_reingest import DAY, START, clock  # noqa: F401 - clock is a fixture
from tokenscope import core, experiment as ex, history, sdk, sources
from tokenscope.cli import main

BOT, CHANGE = 'agent:bot', START - 40 * DAY
EXP = dict(name='e', lever='x', expected=None, profiles=[BOT], note='', started_at=CHANGE, created_at=CHANGE, stopped_at=None,
           config_at_start={BOT: {}})


def write(clock, home, first, last, size, sessions=12, seed=1):  # noqa: F811
    """`sessions` a day of three calls each from day `first` to `last` after the change, recorded as they are made and rolled into the
    daily history as the Hermes plugin does it. size: day -> prompt tokens."""
    rng = Random(seed)
    for d in range(first, last):
        events = [dict(agent='bot', event_id=f'e{d}.{i}.{k}', session_id=f's{d}.{i}', model='m', outcome='success', started_at=at + 60 * k,
                       ended_at=at + 60 * k + 1, input_tokens=int(size(d) * rng.uniform(.8, 1.2)), output_tokens=100, cached_input_tokens=0,
                       cache_write_tokens=0)
                  for i in range(sessions) for at in [CHANGE + (d + (i + .5) / sessions) * DAY] for k in range(3)]
        for n in range(0, len(events), 9):
            clock[0] = events[n:n + 9][-1]['started_at'] + 1
            sdk.record_many(events[n:n + 9], home)
        history.update(home)
        clock[0] = CHANGE + (d + 1) * DAY
        yield d + 1


def judge(home, now, exp=EXP):
    return ex.report(exp, sources.load_attempts(home), sources.load_sessions(home), {}, home, now=now)


@pytest.fixture(scope='module')
def daily(tmp_path_factory):
    """{days after the change: (the experiment's report, the verdict of the `history` it names)}, prompts 40% smaller from day 0."""
    home, out = tmp_path_factory.mktemp('home'), {}
    with pytest.MonkeyPatch.context() as patch:
        for name in (core.RETENTION, core.MAX_BYTES, core.STUDY):
            patch.delenv(name, raising=False)
        now = [CHANGE]
        patch.setattr(time, 'time', lambda: now[0])
        for day in write(now, home, -15, 16, lambda d: 6000 if d >= 0 else 10000):
            if day > 0:
                r = judge(home, now[0])
                h = r['history']
                out[day] = r, h and h['can'] and not h['from_day'] and history.build(home, [BOT], h['days'])['verdict']
    return out


@pytest.mark.parametrize('day', range(1, 17))
def test_every_day_of_an_experiment_says_what_can_be_said(daily, day):
    (r, answered), part = daily[day], daily[day][0]['stored_comparison']
    text, verdict = ex.render(r), r['vs_same_length']['verdict']
    assert (r['comparable']['until'], r['comparable']['gone_at']) == (CHANGE + 3.5 * DAY, CHANGE + 7 * DAY)
    if day <= 3:  # both periods are stored whole
        assert verdict.startswith('too little data' if day == 1 else 'improved') and part is r['history'] is None
        assert (day == 1) == ('Both periods are stored whole until' in text)
        return
    assert r['verdict'] == verdict == ex.DELETED and 'running longer does not help' in text and 'keep it running' not in text
    if day < 7:  # as much time after the change as is left before it
        assert (part['before_from'], part['change'], part['after_to']) == (CHANGE - (7 - day) * DAY, CHANGE, CHANGE + (7 - day) * DAY)
        assert part['verdict'].startswith('improved per call' if day < 6 else 'too little data')
        assert f'only {7 - day} day' in text and part['sessions'] == (12 * (7 - day),) * 2
    else:
        assert part is None
    if day < 7:
        assert r['history']['from_day'] == history.day_text(history.day_of(CHANGE) + 7) and f"from {r['history']['from_day']} on" in r['next'][-1]
    elif day < 15:
        assert answered.startswith('improved') and f'`tokenscope history --days {day}` can still answer: ' in r['next'][-1]
    else:  # it compares as many days before the change, and the record does not go back so far
        assert not r['history']['can'] and 'cannot answer either: agent:bot: ' in r['next'][-1]


def test_the_part_that_is_left_does_not_replace_the_verdict(tmp_path, clock, monkeypatch):  # noqa: F811
    """The last days before the change were dear. Against those the later period is cheaper, against as long a period it is not."""
    sizes = {'h': '7', 'all': '40'}
    for sub, keep in sizes.items():
        monkeypatch.setenv(core.RETENTION, str(int(keep) * DAY))
        for _ in write(clock, tmp_path / sub, -6, 5, lambda d: 11000 if d >= 0 else 16000 if d >= -2 else 7000):
            pass
    whole, cut = judge(tmp_path / 'all', clock[0]), judge(tmp_path / 'h', clock[0])
    assert whole['verdict'] == 'no detectable change' or whole['verdict'] == 'worse'
    assert cut['verdict'] == ex.DELETED and cut['stored_comparison']['verdict'].startswith('improved')
    assert ex.summary(cut)['verdict'] == ex.DELETED and 'only 2 days each side of the change' in ex.summary(cut)['note']


def test_the_periods_depend_on_the_clock_alone(tmp_path, clock):  # noqa: F811
    found = []
    for name, after in (('cheaper', 5000), ('dearer', 20000)):
        for _ in write(clock, tmp_path / name, -8, 5, lambda d, after=after: after if d >= 0 else 10000):
            pass
        p = judge(tmp_path / name, clock[0])['stored_comparison']
        found.append((p['before_from'], p['after_to']))
    assert found[0] == found[1] == (CHANGE - 2 * DAY, CHANGE + 2 * DAY)


def start(capsys, tmp_path, home, *more):
    store = tmp_path / f'{len(list(tmp_path.iterdir()))}.json'
    assert main(['experiment', '--store', str(store), '--home', str(home), 'start', 'e', '--lever', 'x', '--from', 'now', '--profile', BOT, *more]) == 0
    return capsys.readouterr().out


def test_start_says_until_when_and_how_to_keep_the_calls(tmp_path, clock, capsys, monkeypatch):  # noqa: F811
    home = tmp_path / 'home'
    for _ in write(clock, home, -3, 0, lambda d: 10000):
        pass
    out, until = start(capsys, tmp_path, home), ex._date(CHANGE + 3.5 * DAY)
    assert f'compare it until {until}: agent:bot keeps its calls for 7 days' in out and ex._date(CHANGE + 7 * DAY) in out
    assert 'TOKENSCOPE_STUDY=1 tokenscope init' in out and core.RETENTION in out
    assert json.loads(start(capsys, tmp_path, home, '--json'))['comparable'] == dict(
        until=CHANGE + 3.5 * DAY, gone_at=CHANGE + 7 * DAY, profile=BOT, kept_seconds=7 * DAY)
    none = str(tmp_path / 'none')
    init = ['init', '--home', str(home), '--claude-dir', none, '--codex-dir', none, '--opencode-dir', none]
    monkeypatch.setenv(core.STUDY, '1')
    assert main([*init, '--dry-run']) == 0 and 'study' not in capsys.readouterr().err
    assert main(init) == 0 and 'agent:bot now keeps all its calls for a study' in capsys.readouterr().err
    assert main(init) == 0 and 'study' not in capsys.readouterr().err
    monkeypatch.delenv(core.STUDY)  # noted in the ledger, so the program that records needs no variable
    assert 'compare it until' not in start(capsys, tmp_path, home)
    for day in write(clock, home, 0, 16, lambda d: 6000):
        r = judge(home, clock[0])
        assert day == 1 or day > 3 or r['verdict'].startswith('improved'), day
        assert r['stored_comparison'] is r['comparable'] is None
    assert r['before']['calls'] == 3 * 3 * 12  # what was recorded before the study was noted is still there


def test_a_longer_time_does_not_help_calls_that_are_already_recorded(tmp_path, clock, monkeypatch):  # noqa: F811
    for _ in write(clock, tmp_path, -3, 0, lambda d: 10000):
        pass
    monkeypatch.setenv(core.RETENTION, str(90 * DAY))
    assert ex.comparable(tmp_path, [BOT], CHANGE)['until'] == CHANGE + 3.5 * DAY
    assert ex.comparable(tmp_path, ['default'], CHANGE) is None  # no ledger says anything
