"""The unattended pilot automation (scripts/tokenscope_pilot.py) against a disposable multi-profile Hermes home."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

from test_pilot_check import _good, _ok, _unit_dbs

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'tokenscope_pilot.py'
DAY = '2026-12-02'
T0 = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc).timestamp()


def _install(home):
    shutil.copytree(ROOT / 'tokenscope', home / 'plugins' / 'tokenscope' / 'tokenscope',
                    ignore=shutil.ignore_patterns('__pycache__'))
    return home


def _home(tmp_path):
    home = _install(tmp_path / 'hermes')
    fake = tmp_path / 'fake_hermes.py'
    fake.write_text('import sys, pathlib; pathlib.Path(sys.argv[0]).with_suffix(".calls").open("a").write(" ".join(sys.argv[1:]) + "\\n")')
    return home, fake


def _calls(fake):
    path = fake.with_suffix('.calls')
    return path.read_text().splitlines() if path.exists() else []


def _run(home, fake, *args):
    env = dict(os.environ, HERMES_HOME=str(home), TOKENSCOPE_PILOT_HERMES=f'{sys.executable} {fake}')
    out = subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert 'automation error' not in out.stdout, out.stdout
    return out.stdout.strip()


def _seed(home, sessions, rows):
    state, ledger = _unit_dbs(home / 'seed', sessions, rows)
    (home / 'tokenscope').mkdir(parents=True, exist_ok=True)
    shutil.copy(state, home / 'state.db')
    shutil.copy(ledger, home / 'tokenscope' / 'ledger.sqlite3')
    with sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3') as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('UPDATE requests SET started_at=?', (T0,))  # TokenScope's first observed call at T0


def test_waiting_started_daily_and_final_pass(tmp_path):
    home, fake = _home(tmp_path)
    assert _run(home, fake, 'watch') == ''  # nothing loaded yet: quiet
    # 'old' started before TokenScope's first observed call and has an unobserved call: skipped, not a gap.
    _seed(home, [_good('old', T0 - 600, calls=2), _good('new', T0 + 30)], [_ok('old', 'o1'), _ok('new', 'n1')])
    assert '[default] observing since 2026-12-02 16:00 UTC' in _run(home, fake, 'watch')
    assert _run(home, fake, 'watch') == ''
    daily = _run(home, fake, 'daily', DAY)
    assert '[default] 2026-12-02: verdict PASS' in daily and 'pre-pilot skipped 1' in daily and '1/1 captured' in daily
    assert list((home / 'tokenscope' / 'pilot').glob('ledger-*.sqlite3'))
    final = _run(home, fake, 'final')
    assert final.startswith('TokenScope pilot final report: PASS (1 pass, 0 fail') and '[default] PASS.' in final
    assert _run(home, fake, 'final') == '' and _run(home, fake, 'watch') == ''
    assert _calls(fake) == []  # nothing was rolled back


def test_profiles_are_judged_and_rolled_back_independently(tmp_path):
    home, fake = _home(tmp_path)
    _seed(home, [_good('d1', T0 + 30)], [_ok('d1', 'r1')])
    coder = _install(home / 'profiles' / 'coder')
    _seed(coder, [_good('c1', T0 + 30, calls=2)], [_ok('c1', 'r1')])  # Hermes counted 2, coder's ledger has 1
    pilot = _install(home / 'profiles' / 'ts-pilot')  # opted out via the exclude marker
    (home / 'profiles' / 'ts-pilot' / 'tokenscope').mkdir(parents=True, exist_ok=True)
    (home / 'profiles' / 'ts-pilot' / 'tokenscope' / 'exclude').write_text('', encoding='utf-8')
    _seed(pilot, [_good('p1', T0 + 30, calls=5)], [])
    (home / 'profiles' / 'bare').mkdir(parents=True)  # profile without TokenScope: ignored
    watch = _run(home, fake, 'watch')
    assert '[default] observing' in watch and '[coder] observing' in watch and 'ts-pilot' not in watch
    daily = _run(home, fake, 'daily', DAY)
    assert '[default] 2026-12-02: verdict PASS' in daily and '[coder] 2026-12-02: verdict FAIL' in daily
    assert '[coder] TokenScope STOPPED and rolled back in this profile only' in daily
    assert _calls(fake) == ['-p coder plugins disable tokenscope']
    final = _run(home, fake, 'final')
    assert final.startswith('TokenScope pilot final report: FAIL (1 pass, 1 fail')
    assert '[default] PASS.' in final and '[coder] FAIL.' in final and 'ts-pilot' not in final


def test_delegated_child_in_other_profile_ledger_counts_and_resume(tmp_path):
    # The 2026-12-02 shape: the default profile's state.db holds a delegated child's session whose calls were
    # recorded by the coder profile's TokenScope. Read correctly it is a pass, not a gap.
    home, fake = _home(tmp_path)
    _seed(home, [_good('parent', T0 + 30), _good('child', T0 + 40, calls=2)], [_ok('parent', 'p1')])
    coder = _install(home / 'profiles' / 'coder')
    _seed(coder, [], [_ok('child', 'c1'), _ok('child', 'c2')])
    _run(home, fake, 'watch')
    daily = _run(home, fake, 'daily', DAY)
    assert '[default] 2026-12-02: verdict PASS' in daily and '3/3 captured' in daily and 'rolled back' not in daily
    # resume: a rolled-back profile comes back with its off period recorded as an unobserved gap.
    state = json.loads((home / 'tokenscope' / 'pilot' / 'state.json').read_text())
    state['rolled_back'] = {'at': '2026-12-02T23:55:28+00:00', 'why': 'test', 'disable_exit': 0}
    (home / 'tokenscope' / 'pilot' / 'state.json').write_text(json.dumps(state))
    assert 'TokenScope re-enabled' in _run(home, fake, 'resume', 'default')
    assert _calls(fake) == ['-p default plugins enable tokenscope']
    state = json.loads((home / 'tokenscope' / 'pilot' / 'state.json').read_text())
    assert 'rolled_back' not in state and len(state['gaps']) == 1 and state['resumed'][0]['why'] == 'test'
    assert 'nothing to resume' in _run(home, fake, 'resume', 'default')


def test_health_problem_rolls_back_once(tmp_path):
    home, fake = _home(tmp_path)
    _seed(home, [_good('new', T0 + 30)], [_ok('new', 'n1')])
    _run(home, fake, 'watch')
    with sqlite3.connect(home / 'tokenscope' / 'ledger.sqlite3') as db:
        db.execute("INSERT OR REPLACE INTO observer_health VALUES ('dropped', 2)")
    out = _run(home, fake, 'watch')
    assert '[default] TokenScope STOPPED and rolled back' in out and 'dropped=2' in out
    assert _calls(fake) == ['-p default plugins disable tokenscope']
    assert _run(home, fake, 'watch') == ''
    assert _run(home, fake, 'final').startswith('TokenScope pilot final report: FAIL')


def test_failed_daily_check_rolls_back(tmp_path):
    home, fake = _home(tmp_path)
    _seed(home, [_good('new', T0 + 30, calls=2)], [_ok('new', 'n1')])  # Hermes counted 2, ledger has 1
    _run(home, fake, 'watch')
    out = _run(home, fake, 'daily', DAY)
    assert 'verdict FAIL' in out and 'STOPPED and rolled back' in out
    assert json.loads((home / 'tokenscope' / 'pilot' / 'state.json').read_text())['rolled_back']


def test_never_loaded_is_no_evidence(tmp_path):
    home, fake = _home(tmp_path)
    assert 'NO EVIDENCE' in _run(home, fake, 'final')
