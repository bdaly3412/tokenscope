"""What can be said at the default retention of seven days, for calls that no file holds (Hermes, the SDK): experiments (#253)
and unusual days (#254)."""
import json
import re
import sqlite3
import time
from pathlib import Path
from random import Random

import pytest

from test_dashboard_simple import _node_eval
from test_reingest import DAY, START, clock  # noqa: F401 - clock is a fixture
from tokenscope import anomalies, core, dashboard_data as dd, experiment as ex, history, mcpserver, optimise, sdk, sources
from tokenscope.cli import main

BOT, CHANGE = 'agent:bot', START - 40 * DAY
EXP = dict(name='e', lever='x', expected=None, profiles=[BOT], note='', started_at=CHANGE, created_at=CHANGE, stopped_at=None,
           config_at_start={BOT: {}})


def write(clock, home, first, last, size, sessions=12, seed=1, shape=lambda e: e):  # noqa: F811
    """`sessions` a day of three calls each from day `first` to `last` after the change, recorded as they are made and rolled into the
    daily history as the Hermes plugin does it. size: day -> prompt tokens. shape: changes an event."""
    rng = Random(seed)
    for d in range(first, last):
        events = [dict(agent='bot', event_id=f'e{d}.{i}.{k}', session_id=f's{d}.{i}', model='m', outcome='success', started_at=at + 60 * k,
                       ended_at=at + 60 * k + 1, input_tokens=int(size(d) * rng.uniform(.8, 1.2)), output_tokens=100, cached_input_tokens=0,
                       cache_write_tokens=0)
                  for i in range(sessions) for at in [CHANGE + (d + (i + .5) / sessions) * DAY] for k in range(3)]
        events = [shape(e) for e in events]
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
        assert part['verdict'].startswith('improved per recorded call' if day < 6 else 'too little data')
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
    out = start(capsys, tmp_path, home)
    assert f'the verdict comes on {ex._date(CHANGE + 3 * DAY)}' in out  # three days before it too: those are stored for another day
    assert f'Run it by {ex._date(CHANGE + 4 * DAY)}: agent:bot keeps its calls for 7 days' in out
    assert 'TOKENSCOPE_STUDY=1 tokenscope init' in out and core.RETENTION in out
    assert json.loads(start(capsys, tmp_path, home, '--json'))['comparable'] == dict(
        until=CHANGE + 4 * DAY, gone_at=CHANGE + 7 * DAY, profile=BOT, kept_seconds=7 * DAY)
    none = str(tmp_path / 'none')
    init = ['init', '--home', str(home), '--claude-dir', none, '--codex-dir', none, '--opencode-dir', none]
    monkeypatch.setenv(core.STUDY, '1')
    assert main([*init, '--dry-run']) == 0 and 'study' not in capsys.readouterr().err
    assert main(init) == 0 and 'agent:bot now keeps all its calls for a study' in capsys.readouterr().err
    assert main(init) == 0 and 'study' not in capsys.readouterr().err
    monkeypatch.delenv(core.STUDY)  # noted in the ledger, so the program that records needs no variable
    out = start(capsys, tmp_path, home)
    assert f'the verdict comes on {ex._date(CHANGE + 14 * DAY)}' in out and 'Run it by' not in out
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


# ---- unusual days (#254) ----

def unusual(home, capsys, *more):
    """(exit code, JSON) of `anomalies --fail-on-anomaly`, whose text never calls a kind usual that was not judged."""
    args = ['anomalies', '--home', str(home), '--fail-on-anomaly', '--no-ingest', *more]
    assert main(args) in (0, 1, 4)
    text = capsys.readouterr().out
    code = main([*args, '--json'])
    d = json.loads(capsys.readouterr().out)
    for kind, x in d['judged'].items():
        assert f"\n{kind.replace('_', ' ')}: {x['said']}\n" in text
        assert x['of'] == x['judged'] + sum(x['not_judged'].values())
        assert x['judged'] or x['unusual'] is None and 'none of' not in x['said'] and 'not unusual' not in x['said']
    return code, d


def mixed(e):
    """Some calls read or wrote the cache, some did not say whether they did, and a few did not say what they used."""
    n = sum(map(ord, e['event_id']))
    if n % 5 == 0:
        e.update(cached_input_tokens=e['input_tokens'] // 2, cache_write_tokens=e['input_tokens'] // 7, reasoning_tokens=n)
    if n % 7 == 0 and e['event_id'].startswith(('e-9.', 'e-3.')):
        e.update(cached_input_tokens=None, cache_write_tokens=None)
    if e['event_id'].startswith('e-9.') and n % 11 == 0:
        e.update(output_tokens=None)
    return e if n % 13 else dict(e, outcome='failure')


def test_days_from_the_daily_history_are_judged_as_from_the_calls(tmp_path, clock, capsys, monkeypatch):  # noqa: F811
    for name, keep in (('kept', '40'), ('default', None)):
        monkeypatch.setenv(core.RETENTION, str(int(keep) * DAY)) if keep else monkeypatch.delenv(core.RETENTION)
        for _ in write(clock, tmp_path / name, -20, 1, lambda d: 60000 if d in (-8, -1) else 10000, shape=mixed):
            pass
    (code, kept), (_, short) = unusual(tmp_path / 'kept', capsys), unusual(tmp_path / 'default', capsys)
    assert code == 1 and kept['days'] == short['days'] and kept['judged']['days'] == short['judged']['days']
    assert short['judged']['days']['judged'] == 13 and short['summary']['days_flagged'] == kept['summary']['days_flagged'] >= 2
    assert any(m['reason'] == 'unknown usage' for x in short['days'] for m in x['metrics'].values())
    assert short['failed_calls_left_out'] == kept['failed_calls_left_out'] > 0
    first, last = short['window']['daily_history'][BOT]
    assert kept['window']['daily_history'] == {} and first == short['days'][0]['day']
    assert last == history.day_text(history.day_of(clock[0]) - 7)  # the day on which the stored calls begin
    page = dd.anomalies_report(tmp_path / 'default', now=clock[0])
    assert page['days'] == short['days'] and page['judged'] == short['judged']
    snap = optimise.build(tmp_path / 'default', days=14, now=clock[0], source='all')
    assert snap['coverage']['not_judged'] == [] and any(f['rule'] == 'R08' and f['observation']['day_alerts'] for f in snap['findings'])


@pytest.mark.parametrize('off', [False, True])
def test_a_young_record_is_not_called_usual(tmp_path, clock, capsys, monkeypatch, off):  # noqa: F811
    """A week of calls holds no day with seven whole days before it. Without a daily history that never changes."""
    if off:
        monkeypatch.setattr(history, 'update', lambda *a, **k: [])
    for _ in write(clock, tmp_path, -20 if off else -7, 1, lambda d: 60000 if d == -1 else 10000, sessions=1):
        pass
    monkeypatch.setattr(anomalies, 'has_high', lambda d: False)  # its sessions are judged
    code, d = unusual(tmp_path, capsys)
    days = d['judged']['days']
    assert code == 0 and days['judged'] == 0 and d['summary']['days_flagged'] is None and d['window']['daily_history'] == {}
    assert days['said'].startswith('no day could be judged: 6 not enough history (needs 7 earlier days)')
    assert main(['anomalies', '--home', str(tmp_path), '--no-ingest', '--json', '--fail-on-anomaly', '--strict']) == 4
    assert 'days: no day could be judged' in capsys.readouterr().err
    page = dd.anomalies_report(tmp_path, now=clock[0])
    lead, assessed, sub = _node_eval('anomalyLine', ['anomalyLine'], f'anomalyLine({json.dumps(page)})')
    assert 'day' not in lead and assessed and sub.startswith('Days: no day could be judged: ')
    text, out = mcpserver.recommendations(tmp_path, dict(agent='all', days=7), clock[0])
    assert 'Not checked for unusual use: days: no day could be judged' in text and out['coverage']['not_judged']
    assert main(['optimise', '--home', str(tmp_path), '--no-ingest']) == 0
    assert 'Not checked for unusual use: days: no day could be judged' in capsys.readouterr().out


def test_strict_asks_for_the_last_whole_day(tmp_path, clock, capsys):  # noqa: F811
    for day in write(clock, tmp_path, -20, 1, lambda d: 10000, shape=lambda e: dict(e, output_tokens=None) if e['event_id'].startswith('e0.0') else e):
        if day == -2:
            code, d = unusual(tmp_path, capsys, '--strict')
            assert code == 0 and d['judged']['days']['judged'] and d['judged']['days']['last_day_not_judged'] is None
    assert unusual(tmp_path, capsys)[0] == 0
    code, d = unusual(tmp_path, capsys, '--strict')
    assert code == 4 and d['judged']['days']['last_day_not_judged'] == 'unknown usage' and d['judged']['days']['partly'] == dict(weighted_units=1)
    with pytest.raises(SystemExit) as e:
        main(['anomalies', '--home', str(tmp_path), '--strict'])
    assert e.value.code == 2 and '--strict needs --fail-on-anomaly' in capsys.readouterr().err


def test_strict_does_not_hide_an_anomaly_and_an_empty_home_is_not_usual(tmp_path, clock, capsys):  # noqa: F811
    for _ in write(clock, tmp_path / 'a', -20, 1, lambda d: 60000 if d == -1 else 10000):
        pass
    assert unusual(tmp_path / 'a', capsys, '--strict')[0] == 1
    for _ in write(clock, tmp_path / 'b', 0, 1, lambda d: 10000):
        pass
    clock[0] += 12 * DAY  # the calls are still there, and nothing was recorded since
    code, d = unusual(tmp_path / 'b', capsys, '--strict', '--days', '3')
    assert code == 0 and d['judged']['sessions'] == dict(of=0, judged=0, unusual=None, not_judged={}, partly={}, said='no sessions in the last 7 days')


def test_a_day_that_was_not_wholly_recorded_ends_the_daily_history(tmp_path, clock, capsys):  # noqa: F811
    for _ in write(clock, tmp_path, -25, 1, lambda d: 10000):
        pass
    store, gap = history.path_of(next(tmp_path.rglob('ledger.sqlite3'))), history.day_of(clock[0]) - 10
    db = sqlite3.connect(store)
    db.execute('INSERT INTO gap VALUES (?, ?, ?, ?)', (gap, gap, 'pruned', 3))
    db.commit()
    db.close()
    _, d = unusual(tmp_path, capsys)
    assert d['window']['daily_history'][BOT][0] == history.day_text(gap + 1) and d['excluded']['partial_start_day'] == history.day_text(gap)
    assert d['window']['daily_history_ends'][BOT] == f"{history.day_text(gap)}: {history.GAPS['pruned']}"
    assert d['judged']['days']['judged'] == 2  # days gap + 8 and gap + 9: yesterday is the last one
    assert main(['anomalies', '--home', str(tmp_path), '--no-ingest']) == 0
    assert f"{BOT}: the daily history goes back no further. {history.day_text(gap)}: " in capsys.readouterr().out
    assert unusual(tmp_path, capsys, '--local')[1]['window'].get('daily_history') is None  # its days are UTC days
    store.write_bytes(b'not a database')
    code, d = unusual(tmp_path, capsys, '--strict')
    assert code == 4 and 'cannot be used' in d['window']['daily_history_ends'][BOT]


def test_the_daily_history_is_read_only_when_it_holds_more(tmp_path, clock, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setenv(core.RETENTION, str(90 * DAY))
    for _ in write(clock, tmp_path, -12, 1, lambda d: 10000, sessions=2):
        pass
    monkeypatch.setattr(history, 'Record', None)
    assert unusual(tmp_path, capsys)[1]['judged']['days']['judged'] == 5


@pytest.mark.docs
def test_the_cron_script_asks_for_the_exit_code():
    """Without --fail-on-anomaly the command always exits 0, and what waits for its exit code never runs."""
    for path in (Path(__file__).resolve().parents[1] / 'docs').glob('*.md'):
        for block in re.findall(r'^```sh\n(.*?)^```', path.read_text(encoding='utf-8'), re.S | re.M):
            for line in block.splitlines():
                assert 'tokenscope anomalies' not in line or not re.search(r'\|\||\$\?', block) or '--fail-on-anomaly' in line, (path.name, line)


def test_an_agent_that_never_recorded_a_call_does_not_stop_the_report(tmp_path, clock, capsys):  # noqa: F811
    """Its ledger is made when the agent is set up, and the hourly update then writes a history without a first day."""
    for _ in write(clock, tmp_path, -20, 0, lambda d: 10000):
        pass
    before = unusual(tmp_path, capsys)
    path = tmp_path / 'tokenscope' / 'agents' / 'idle' / 'tokenscope' / 'ledger.sqlite3'
    path.parent.mkdir(parents=True)
    core.connect_writer(path).close()
    assert dict(history.update(tmp_path))['agent:idle'] == 'updated' and history.path_of(path).is_file()
    code, d = unusual(tmp_path, capsys)
    assert (code, d['window'], d['days']) == (before[0], before[1]['window'], before[1]['days'])
