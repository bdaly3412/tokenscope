"""models / sessions / trend: synthetic fake homes (same approach as test_v2)."""
import datetime
import importlib.util
import json
import sqlite3
import sys
import types

import pytest

from test_dashboard_support import DASHBOARD
from test_v2 import call, make_home, run
from tokenscope import breakdown, sources
from tokenscope.cli import main
from tokenscope.core import record

T0 = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.timezone.utc).timestamp()  # fixed "now"
DAY = 86400


def home_with(tmp_path):
    home = tmp_path / 'hermes'
    (home / 'profiles' / 'coder').mkdir(parents=True)
    hub, kid = home / 'tokenscope' / 'ledger.sqlite3', home / 'profiles' / 'coder' / 'tokenscope' / 'ledger.sqlite3'
    call(hub, 1, 'hubsession', T0 - 100, T0 - 98, 1000, read=800, model='opus-x')
    call(hub, 2, 'hubsession', T0 - 90, T0 - 80, 60_000, write=45_000, read=10_000, model='opus-x')
    call(kid, 3, 'kidsession', T0 - 70, T0 - 69, 5000, read=1000)  # model only in state.db
    call(kid, 4, 'othersession', T0 - 3 * DAY, T0 - 3 * DAY + 4, 200, model='mystery')  # not in state.db
    # usage reports only input/output: cache fields (and so the prompt total) are unknown
    assert record(kid, 'post_api_request', {'api_request_id': 'r5', 'session_id': 'othersession', 'started_at': T0 - 3 * DAY + 9,
                                            'ended_at': T0 - 3 * DAY + 10, 'usage': {'input_tokens': 100, 'output_tokens': 7},
                                            'provider': 'p', 'model': 'mystery'})
    assert record(hub, 'post_auxiliary_call', {'api_request_id': 'r6', 'session_id': 'hubsession', 'aux_task': 'compression',
                                               'started_at': T0 - 60, 'ended_at': T0 - 59, 'provider': 'p', 'model': 'opus-x',
                                               'usage': {'input_tokens': 10, 'output_tokens': 1, 'cache_read_tokens': 0,
                                                         'cache_write_tokens': 0, 'prompt_tokens': 10}})
    with sqlite3.connect(home / 'state.db') as c:
        c.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id)')
        c.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [
            ('hubsession', 'opus-x', 'C:\\x\\proj', 'C:\\x\\proj', None), ('kidsession', 'sonnet-y', 'C:\\x\\proj', 'C:\\x\\proj', 'hubsession')])
    return home


def load(home, days=14):
    return sources.load_requests(home, None, T0 - days * DAY), sources.load_sessions(home)


def test_models_unknown_stays_unknown_and_multipliers(tmp_path):
    rows, meta = load(home_with(tmp_path))
    d = breakdown.models_report(rows, meta)
    by = {m['model']: m for m in d['models']}
    assert set(by) == {'opus-x', 'sonnet-y', 'mystery'} and d['models'][0]['model'] == 'opus-x'
    assert by['sonnet-y']['calls'] == 1  # model resolved from state.db
    m = by['mystery']
    assert m['calls'] == 2 and m['kinds'] == {'main': 2, 'auxiliary': 0}
    assert m['input_tokens'] == 200 and m['unknown_rows']['input_tokens'] == 1  # sum over the one known row
    assert m['output_tokens'] == 17 and m['reasoning_tokens'] is None and m['unknown_rows']['reasoning_tokens'] == 2
    assert m['cache_read_share'] == 0.0 and by['opus-x']['kinds']['auxiliary'] == 1
    assert by['opus-x']['cache_read_share'] == round((800 + 10_000 + 0) / (1000 + 60_000 + 10), 3)
    assert by['opus-x']['latency_p50_s'] == 2 and by['opus-x']['latency_p95_s'] == 10
    assert sum(x['share_pct'] for x in d['models']) == pytest.approx(100, abs=0.2)
    d2 = breakdown.models_report(rows, meta, {'opus': 2})
    assert {m['model']: m['weighted'] for m in d2['models']}['opus-x'] == 2 * by['opus-x']['weighted']
    assert breakdown.models_report([], {})['models'] == []


def test_sessions_sid8_only_and_fields(tmp_path):
    rows, meta = load(home_with(tmp_path))
    d = breakdown.sessions_report(rows, meta, top=2)
    assert len(d['sessions']) == 2 and d['total_sessions'] == 3
    text = json.dumps(d) + breakdown.render_sessions(d)
    assert not any(raw in text for raw in ('hubsession', 'kidsession', 'othersession'))
    hub = d['sessions'][0]
    assert hub['session'] == sources.sid8('hubsession') and hub['project'] == 'proj' and hub['calls'] == 3
    assert hub['peak_prompt_tokens'] == 60_000 and hub['cache_rebuilds'] == 1 and hub['delegated'] is False
    assert hub['first_call'].endswith('Z') and hub['duration_s'] == 41
    full = {s['session']: s for s in breakdown.sessions_report(rows, meta)['sessions']}
    assert full[sources.sid8('kidsession')]['delegated'] is True
    assert full[sources.sid8('othersession')]['project'] == 'unmatched'


def test_sessions_tree_groups_children(tmp_path):
    rows, meta = load(home_with(tmp_path))
    flat = {s['session']: s for s in breakdown.sessions_report(rows, meta)['sessions']}
    tree = breakdown.sessions_report(rows, meta, tree=True)
    top = tree['sessions'][0]
    assert top['session'] == sources.sid8('hubsession') and top['sessions'] == 2 and top['children'] == 1
    assert top['calls'] == 4 and top['weighted'] == flat[top['session']]['weighted'] + flat[sources.sid8('kidsession')]['weighted']
    assert tree['total_sessions'] == 2 and 'kidsession' not in json.dumps(tree)


def test_trend_zero_days_sparkline_and_change(tmp_path):
    rows, meta = load(home_with(tmp_path))
    d = breakdown.trend_report(rows, meta, 14, T0)
    days = {b['day']: b for b in d['buckets']}
    assert len(d['buckets']) == 14 and d['buckets'][-1]['day'] == '2026-12-10' and d['timezone'] == 'UTC'
    today, empty = days['2026-12-10'], days['2026-12-08']
    assert today['calls'] == 4 and days['2026-12-07']['calls'] == 2
    assert empty == dict(day='2026-12-08', covered=True, calls=0, weighted=0, input_tokens=0, output_tokens=0,
                         cache_read_share=None)
    assert len(d['sparkline']) == 14 and d['sparkline'][-1] == '█' and d['sparkline'][0] == '▁'
    assert d['change_pct'] is None  # nothing in the previous 7 days
    assert breakdown.trend_report(rows, meta, 7, T0)['change_pct'] is None
    assert breakdown.sparkline([0, 0]) == '▁▁' and breakdown.sparkline([1, 8]) == '▂█'
    call(tmp_path / 'hermes' / 'tokenscope' / 'ledger.sqlite3', 9, 'hubsession', T0 - 9 * DAY, T0 - 9 * DAY + 1, 1000)
    rows, meta = load(tmp_path / 'hermes', 20)
    assert breakdown.trend_report(rows, meta, 14, T0)['change_pct'] > 0
    assert 'cache-read unknown' in breakdown.render_trend(d)


def test_empty_home(tmp_path, capsys):
    (tmp_path / 'empty').mkdir()
    for name in ('models', 'sessions', 'trend'):
        assert main([name, '--home', str(tmp_path / 'empty'), '--json']) == 0
        assert json.loads(capsys.readouterr().out)['label'] == 'proxy, not billing'
    assert main(['trend', '--home', str(tmp_path / 'empty'), '--days', '3']) == 0
    assert 'not covered by the ledger (unknown)' in capsys.readouterr().out  # no ledger: unknown, never zero


def test_trend_days_before_the_ledger_are_unknown_and_block_change(tmp_path):

    home = home_with(tmp_path)
    rows, meta = load(home)
    start = sources.ledger_start(home)
    assert start is not None and start == min(r['started_at'] for r in rows)
    d = breakdown.trend_report(rows, meta, 14, T0, covered_from=start)
    first = datetime.datetime.fromtimestamp(start, datetime.timezone.utc).date().isoformat()
    for b in d['buckets']:
        if b['day'] < first:
            assert b == dict(day=b['day'], covered=False, calls=None, weighted=None, input_tokens=None,
                             output_tokens=None, cache_read_share=None)
        else:
            assert b['covered'] is True and b['calls'] is not None
    assert d['change_pct'] is None and ' ' in d['sparkline'] and 'not covered' in breakdown.render_trend(d)
    none = breakdown.trend_report([], {}, 3, T0, covered_from=None)
    assert [b['covered'] for b in none['buckets']] == [False] * 3 and none['sparkline'] == '   '
    assert sources.ledger_start(tmp_path / 'nowhere') is None


def test_cli_json_roundtrip_and_text(tmp_path, capsys):
    home = make_home(tmp_path)  # test_v2 fixture, ledger rows ~10 minutes old
    models = run(capsys, home, 'models')
    assert models['label'] == 'proxy, not billing' and sum(m['calls'] for m in models['models']) == 4
    assert {m['model'] for m in models['models']} == {'m', 'opus', 'sonnet'}
    sessions = run(capsys, home, 'sessions', '--top', '2')
    assert len(sessions['sessions']) == 2 and '"hub"' not in json.dumps(sessions)
    assert run(capsys, home, 'sessions', '--tree')['tree'] is True
    trend = run(capsys, home, 'trend', '--days', '3', '--local')
    assert len(trend['buckets']) == 3 and trend['timezone'] == 'local' and sum(b['calls'] for b in trend['buckets'] if b['covered']) == 4
    for cmd in ('models', 'sessions', 'trend'):
        assert main([cmd, '--home', str(home)]) == 0
        out = capsys.readouterr().out
        assert 'proxy, not billing' in out and 'hub' not in out.replace('hubsession', '')
    assert run(capsys, home, 'models', '--multipliers', '{"opus": 3}')['weighted'] > models['weighted']


@pytest.fixture
def api(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    hc = types.ModuleType('hermes_constants')
    hc.get_hermes_home = lambda: home
    monkeypatch.setitem(sys.modules, 'hermes_constants', hc)
    spec = importlib.util.spec_from_file_location('ts_plugin_api_breakdown', DASHBOARD / 'plugin_api.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dashboard_routes(api):
    m, s, t = api.get_models(), api.get_sessions(), api.get_trend()
    assert (m['status'], s['status'], t['status']) == ('ok',) * 3 and m['scope'] == {'mode': 'all', 'profile': None}
    assert sum(x['calls'] for x in m['models']) == 4 and m['days'] == 7
    assert len(s['sessions']) == 3 and not any(r in json.dumps(s) for r in ('"hub"', '"kid"', '"solo"'))
    assert t['days'] == 14 and len(t['buckets']) == 14 and sum(b['calls'] for b in t['buckets'] if b['covered']) == 4
    assert sum(x['calls'] for x in api.get_models(profile='coder')['models']) == 2
    assert api.get_trend(days=3)['days'] == 3 and api.get_models(profile='nope')['status'] == 'error'
