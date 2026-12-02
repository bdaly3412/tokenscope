"""Unattended pilot automation for TokenScope in the default Hermes profile (Hermes cron, no LLM).

    python tokenscope_pilot.py watch    # hourly: health + rollback on failure; prints only on a change of state
    python tokenscope_pilot.py daily    # nightly: ledger backup + the day's pilot-check (prints a summary)
    python tokenscope_pilot.py final    # after the last day: aggregate verdict across the pilot days

Stdout is the message Hermes cron delivers; empty stdout sends nothing. Reads Hermes' state.db read-only, never
sends model traffic. Rollback = `hermes plugins disable tokenscope`; the running gateway reloads plugins on
enable/disable, so it normally takes effect at once.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys

HOME = Path(os.environ.get('HERMES_HOME') or Path(os.environ['LOCALAPPDATA']) / 'hermes')
PLUGIN = HOME / 'plugins' / 'tokenscope'
LEDGER = HOME / 'tokenscope' / 'ledger.sqlite3'
STATE_DB = HOME / 'state.db'
WORK = HOME / 'tokenscope' / 'pilot'
DAYS = ('2026-12-02', '2026-12-03', '2026-12-04')  # UTC pilot days, all day; owner-approved 2026-12-02
BAD_COUNTERS = ('dropped', 'invalid', 'write_errors', 'maintenance_errors')

sys.path.insert(0, str(PLUGIN))
from tokenscope import pilot_check  # noqa: E402  (the exact code the gateway loaded)


def _state():
    path = WORK / 'state.json'
    return json.loads(path.read_text()) if path.exists() else {}


def _save(state):
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / 'state.json').write_text(json.dumps(state, indent=1))



def _health():
    """(problems, counters, doctor_ok) from the ledger, read-only."""
    with closing(sqlite3.connect(f'{LEDGER.as_uri()}?mode=ro', uri=True)) as db:
        counters = dict(db.execute('SELECT name, count FROM observer_health'))
        integrity = db.execute('PRAGMA quick_check').fetchone()[0]
        journal = db.execute('PRAGMA journal_mode').fetchone()[0]
    problems = [f'{name}={counters[name]}' for name in BAD_COUNTERS if counters.get(name)]
    if integrity != 'ok':
        problems.append(f'integrity={integrity}')
    if journal.lower() != 'wal':
        problems.append(f'journal_mode={journal}')
    return problems, counters


def _rollback(state, why):
    if state.get('rolled_back'):
        return ''
    hermes = os.environ.get('TOKENSCOPE_PILOT_HERMES', '').split() or [
        shutil.which('hermes') or str(HOME / 'hermes-agent' / '.hermes' / 'bin' / 'hermes.exe')]
    out = subprocess.run([*hermes, '-p', 'default', 'plugins', 'disable', 'tokenscope'], capture_output=True, text=True,
                         timeout=300)
    state['rolled_back'] = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'why': why,
                            'disable_exit': out.returncode}
    return (f'TokenScope pilot STOPPED and rolled back: {why}. `hermes plugins disable tokenscope` exited '
            f'{out.returncode}; Hermes normally unloads the plugin at once (otherwise it stops at the next '
            f'gateway start). Your requests and replies were never modified.')


def _check(day, since):
    return pilot_check.check(STATE_DB, LEDGER, day=day, since=since)


def watch():
    state, messages = _state(), []
    if state.get('rolled_back') or state.get('finished'):
        return ''
    if not LEDGER.exists():
        if not state.get('waiting_notice'):
            state['waiting_notice'] = True
            messages.append('TokenScope pilot: installed and enabled, waiting for the gateway to load it '
                            '(it usually hot-loads; otherwise it loads at the next gateway start).')
        _save(state)
        return '\n'.join(messages)
    if 'since' not in state:
        # Observation starts at the first call TokenScope recorded (the plugin can hot-load into a running
        # gateway). Sessions that began earlier had unobserved calls and are skipped, not failed.
        with closing(sqlite3.connect(f'{LEDGER.as_uri()}?mode=ro', uri=True)) as db:
            first = db.execute('SELECT min(started_at) FROM requests').fetchone()[0]
        if first is None:
            _save(state)
            return ''
        state['since'] = first
        messages.append(f'TokenScope pilot started: observing your normal work since '
                        f'{datetime.fromtimestamp(first, timezone.utc):%Y-%m-%d %H:%M} UTC. Checks run '
                        f'hourly; a summary arrives each night.')
    problems, counters = _health()
    if problems:
        messages.append(_rollback(state, 'ledger health: ' + ', '.join(problems)))
    _save(state)
    return '\n'.join(m for m in messages if m)


def _summary(day, report):
    sel, agg = report.get('selection', {}), report.get('aggregate', {})
    cov = agg.get('coverage')
    tok = agg.get('tokens', {})
    tokens = ', '.join(c + ' ' + (v['error'] if isinstance(v.get('error'), str) else '%.2f%%' % (100 * v['error']))
                       for c, v in tok.items())
    return (f"{day}: verdict {report['verdict'].upper()}"
            f"{' (' + '; '.join(report['reasons']) + ')' if report['reasons'] else ''}. "
            f"Closed sessions {sel.get('eligible_sessions', 0)} (open {sel.get('open_sessions_not_eligible', 0)}, "
            f"pre-pilot skipped {sel.get('started_before_since', 0)}); successful main calls "
            f"{agg.get('captured', 0)}/{agg.get('expected', 0)} captured"
            f"{f' ({100 * cov:.1f}%)' if cov is not None else ''}; token error {tokens or 'n/a'}; "
            f"failed calls (diagnostic) {report.get('diagnostics', {}).get('failed_main_rows', 0)}.")


def daily(day=None):
    state = _state()
    if 'since' not in state or state.get('finished'):
        return ''
    WORK.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    backup = WORK / f'ledger-{stamp:%Y-%m-%d}.sqlite3'
    with closing(sqlite3.connect(f'{LEDGER.as_uri()}?mode=ro', uri=True)) as src, closing(sqlite3.connect(backup)) as dst:
        src.backup(dst)
    for old in sorted(WORK.glob('ledger-*.sqlite3'))[:-7]:
        old.unlink()
    day = day or (stamp - timedelta(minutes=10)).strftime('%Y-%m-%d')  # runs just before midnight UTC
    report = _check(day, state['since'])
    (WORK / f'pilot-{day}.json').write_text(json.dumps(report, indent=1))
    lines = ['TokenScope pilot daily check — ' + _summary(day, report), f'Ledger backup: {backup.name}.']
    if report['verdict'] == 'fail':
        lines.append(_rollback(state, f'{day} pilot-check verdict fail'))
    _save(state)
    return '\n'.join(l for l in lines if l)


def final():
    state = _state()
    if state.get('finished'):
        return ''
    if 'since' not in state:
        state['finished'] = True
        _save(state)
        return 'TokenScope pilot final report: NO EVIDENCE. The gateway never loaded TokenScope, so nothing was observed.'
    reports = {d: _check(d, state['since']) for d in DAYS}
    for d, rep in reports.items():
        (WORK / f'pilot-{d}.json').write_text(json.dumps(rep, indent=1))
    verdicts = [r['verdict'] for r in reports.values()]
    if state.get('rolled_back') or 'fail' in verdicts:
        overall = 'FAIL'
    elif all(v == 'no_evidence' for v in verdicts):
        overall = 'NO EVIDENCE'
    elif 'error' in verdicts:
        overall = 'ERROR'
    else:
        overall = 'PASS'
    state['finished'] = True
    _save(state)
    lines = [f'TokenScope pilot final report: {overall}.'] + [_summary(d, r) for d, r in reports.items()]
    if state.get('rolled_back'):
        lines.append(f"Rolled back at {state['rolled_back']['at']}: {state['rolled_back']['why']}.")
    if overall == 'PASS':
        lines.append('TokenScope stays installed in your default profile (Observe only). Daily JSON: '
                     f'{WORK}. Reply to make it permanent or to remove it.')
    return '\n'.join(lines)


if __name__ == '__main__':
    try:
        print({'watch': watch, 'daily': daily, 'final': final}[sys.argv[1]](*sys.argv[2:]))
    except Exception as error:  # a broken check must be loud, never silent
        print(f'TokenScope pilot automation error in {sys.argv[1:]}: {type(error).__name__}: {error}')
