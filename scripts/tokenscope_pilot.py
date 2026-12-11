"""Unattended pilot automation for TokenScope across every Hermes profile it is installed in (Hermes cron, no LLM).

    python tokenscope_pilot.py watch    # hourly: health + per-profile rollback on failure; prints only on change
    python tokenscope_pilot.py daily    # nightly: ledger backups + each profile's pilot-check (prints a summary)
    python tokenscope_pilot.py final    # after the last day: per-profile and overall verdict
    python tokenscope_pilot.py resume NAME   # re-enable a rolled-back profile; its off period becomes a skipped gap

Profiles: the root (default) home plus every `profiles/<name>` with TokenScope installed, except `ts-pilot`.
Each profile has its own ledger, state.db, observation start and verdict; a problem in one profile rolls back
only that profile (`hermes -p <name> plugins disable tokenscope`, which the running gateway applies at once).
Stdout is the message Hermes cron delivers; empty stdout sends nothing. Reads state.db read-only and never sends
model traffic.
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

ROOT = Path(os.environ.get('HERMES_HOME') or (Path(os.environ['LOCALAPPDATA']) / 'hermes' if os.environ.get('LOCALAPPDATA')
                                              else Path.home() / '.hermes'))
DAYS = ('2026-12-02', '2026-12-03', '2026-12-04')  # UTC pilot days, all day; owner-approved 2026-12-02
BAD_COUNTERS = ('dropped', 'invalid', 'write_errors', 'maintenance_errors')
EXCLUDE_MARKER = Path('tokenscope') / 'exclude'  # same opt-out file the reports honour

sys.path.insert(0, str(ROOT / 'plugins' / 'tokenscope'))
from tokenscope import pilot_check  # noqa: E402  (the exact code the gateway loaded)


class Profile:
    def __init__(self, name, home):
        self.name, self.home = name, home
        self.ledger = home / 'tokenscope' / 'ledger.sqlite3'
        self.work = home / 'tokenscope' / 'pilot'
        self.state = json.loads((self.work / 'state.json').read_text()) if (self.work / 'state.json').exists() else {}

    def save(self):
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / 'state.json').write_text(json.dumps(self.state, indent=1))

    def read(self):
        return closing(sqlite3.connect(f'{self.ledger.as_uri()}?mode=ro', uri=True))

    def check(self, day, ledgers=()):
        # A delegated child running as another profile writes to that profile's ledger while its session lives
        # in this profile's state.db, so every profile's ledger is searched (own ledger first).
        others = [l for l in ledgers if l != self.ledger and l.exists()]
        return pilot_check.check(self.home / 'state.db', [self.ledger, *others], day=day, since=self.state['since'],
                                 gaps=[tuple(g) for g in self.state.get('gaps', [])])


def profiles():
    found = [Profile('default', ROOT)]
    for home in sorted((ROOT / 'profiles').glob('*/')):
        if not (home / EXCLUDE_MARKER).is_file() and (home / 'plugins' / 'tokenscope').is_dir():
            found.append(Profile(home.name, home))
    return found


def _health(p):
    with p.read() as db:
        counters = dict(db.execute('SELECT name, count FROM observer_health'))
        integrity = db.execute('PRAGMA quick_check').fetchone()[0]
        journal = db.execute('PRAGMA journal_mode').fetchone()[0]
    problems = [f'{name}={counters[name]}' for name in BAD_COUNTERS if counters.get(name)]
    if integrity != 'ok':
        problems.append(f'integrity={integrity}')
    if journal.lower() != 'wal':
        problems.append(f'journal_mode={journal}')
    return problems


def _rollback(p, why):
    if p.state.get('rolled_back'):
        return ''
    hermes = os.environ.get('TOKENSCOPE_PILOT_HERMES', '').split() or [
        shutil.which('hermes') or str(ROOT / 'hermes-agent' / '.hermes' / 'bin' / 'hermes.exe')]
    out = subprocess.run([*hermes, '-p', p.name, 'plugins', 'disable', 'tokenscope'], capture_output=True, text=True,
                         timeout=300)
    p.state['rolled_back'] = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'why': why,
                              'disable_exit': out.returncode}
    return (f'[{p.name}] TokenScope STOPPED and rolled back in this profile only: {why}. Disable exited '
            f'{out.returncode}; Hermes normally unloads the plugin at once. Requests and replies were never modified.')


def _watch(p):
    if p.state.get('rolled_back') or p.state.get('finished') or not p.ledger.exists():
        return ''
    message = ''
    if 'since' not in p.state:
        # Observation starts at the profile's first recorded call (the plugin hot-loads into a running gateway).
        # Sessions that began earlier had unobserved calls and are skipped, not failed.
        with p.read() as db:
            first = db.execute('SELECT min(started_at) FROM requests').fetchone()[0]
        if first is None:
            return ''
        p.state['since'] = first
        message = f'[{p.name}] observing since {datetime.fromtimestamp(first, timezone.utc):%Y-%m-%d %H:%M} UTC.'
    problems = _health(p)
    if problems:
        message = '\n'.join(m for m in (message, _rollback(p, 'ledger health: ' + ', '.join(problems))) if m)
    p.save()
    return message


def watch():
    return '\n'.join(m for m in (_watch(p) for p in profiles()) if m)


def _summary(day, report):
    sel, agg = report.get('selection', {}), report.get('aggregate', {})
    cov = agg.get('coverage')
    tokens = ', '.join(c + ' ' + (v['error'] if isinstance(v.get('error'), str) else '%.2f%%' % (100 * v['error']))
                       for c, v in agg.get('tokens', {}).items())
    return (f"{day}: verdict {report['verdict'].upper()}"
            f"{' (' + '; '.join(report['reasons']) + ')' if report['reasons'] else ''}. "
            f"Closed sessions {sel.get('eligible_sessions', 0)} (open {sel.get('open_sessions_not_eligible', 0)}, "
            f"pre-pilot skipped {sel.get('started_before_since', 0)}); successful main calls "
            f"{agg.get('captured', 0)}/{agg.get('expected', 0)} captured"
            f"{f' ({100 * cov:.1f}%)' if cov is not None else ''}; token error {tokens or 'n/a'}; "
            f"failed calls (diagnostic) {report.get('diagnostics', {}).get('failed_main_rows', 0)}.")


def daily(day=None):
    stamp = datetime.now(timezone.utc)
    day = day or (stamp - timedelta(minutes=10)).strftime('%Y-%m-%d')  # runs just before midnight UTC
    lines, quiet = [], []
    everyone = profiles()
    ledgers = [q.ledger for q in everyone]
    for p in everyone:
        if 'since' not in p.state or p.state.get('finished') or p.state.get('rolled_back') or not p.ledger.exists():
            continue
        p.work.mkdir(parents=True, exist_ok=True)
        with p.read() as src, closing(sqlite3.connect(p.work / f'ledger-{stamp:%Y-%m-%d}.sqlite3')) as dst:
            src.backup(dst)
        for old in sorted(p.work.glob('ledger-*.sqlite3'))[:-7]:
            old.unlink()
        report = p.check(day, ledgers)
        (p.work / f'pilot-{day}.json').write_text(json.dumps(report, indent=1))
        if report['verdict'] == 'no_evidence':
            quiet.append(p.name)
        else:
            lines.append(f'[{p.name}] ' + _summary(day, report))
        if report['verdict'] == 'fail':
            lines.append(_rollback(p, f'{day} pilot-check verdict fail'))
        p.save()
    if not lines and not quiet:
        return ''
    head = f'TokenScope pilot daily check ({day}); ledgers backed up.'
    tail = [f'No closed sessions yet: {", ".join(quiet)}.'] if quiet else []
    return '\n'.join([head] + [l for l in lines if l] + tail)


def final():
    lines, overall = [], []
    marker = ROOT / 'tokenscope' / 'pilot' / 'final.done'
    if marker.exists():
        return ''
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(datetime.now(timezone.utc).isoformat(timespec='seconds'))
    everyone = profiles()
    ledgers = [q.ledger for q in everyone]
    for p in everyone:
        if p.state.get('finished'):
            continue
        if 'since' not in p.state:
            p.state['finished'] = True
            p.save()
            continue  # never observed a call: not part of the evidence
        reports = {d: p.check(d, ledgers) for d in DAYS}
        for d, rep in reports.items():
            (p.work / f'pilot-{d}.json').write_text(json.dumps(rep, indent=1))
        verdicts = [r['verdict'] for r in reports.values()]
        if p.state.get('rolled_back') or 'fail' in verdicts:
            verdict = 'FAIL'
        elif all(v == 'no_evidence' for v in verdicts):
            verdict = 'NO EVIDENCE'
        elif 'error' in verdicts:
            verdict = 'ERROR'
        else:
            verdict = 'PASS'
        overall.append(verdict)
        lines.append(f'[{p.name}] {verdict}.')
        lines += [f'    {_summary(d, r)}' for d, r in reports.items() if r['verdict'] != 'no_evidence']
        for old in p.state.get('resumed', []):
            lines.append(f"    Resumed after a rollback ({old['why']}); off {old['off'][0]} to {old['off'][1]} UTC, "
                         f"sessions overlapping that window skipped.")
        if p.state.get('rolled_back'):
            lines.append(f"    Rolled back at {p.state['rolled_back']['at']}: {p.state['rolled_back']['why']}.")
        p.state['finished'] = True
        p.save()
    if not overall:
        return 'TokenScope pilot final report: NO EVIDENCE. No profile recorded any call.'
    total = ('FAIL' if 'FAIL' in overall else 'ERROR' if 'ERROR' in overall else
             'PASS' if 'PASS' in overall else 'NO EVIDENCE')
    head = (f'TokenScope pilot final report: {total} ({overall.count("PASS")} pass, {overall.count("FAIL")} fail, '
            f'{overall.count("NO EVIDENCE")} no evidence, {overall.count("ERROR")} error).')
    foot = ['TokenScope stays installed (Observe only) wherever it passed. Reply to keep it or remove it.']
    return '\n'.join([head] + lines + foot)


def resume(name, why='reviewed by the operator'):
    """Re-enable TokenScope in one rolled-back profile; the off period is recorded as a skipped gap."""
    p = next((q for q in profiles() if q.name == name), None)
    if p is None or not p.state.get('rolled_back'):
        return f'[{name}] nothing to resume.'
    hermes = os.environ.get('TOKENSCOPE_PILOT_HERMES', '').split() or [
        shutil.which('hermes') or str(ROOT / 'hermes-agent' / '.hermes' / 'bin' / 'hermes.exe')]
    out = subprocess.run([*hermes, '-p', p.name, 'plugins', 'enable', 'tokenscope'], capture_output=True, text=True,
                         timeout=300)
    if out.returncode:
        return f'[{name}] re-enable failed (exit {out.returncode}); still rolled back.'
    now = datetime.now(timezone.utc)
    off = datetime.fromisoformat(p.state['rolled_back']['at'])
    p.state.setdefault('gaps', []).append([off.timestamp(), now.timestamp()])
    p.state.setdefault('resumed', []).append({**p.state.pop('rolled_back'), 'reason_for_resume': why,
                                              'off': [f'{off:%Y-%m-%d %H:%M}', f'{now:%Y-%m-%d %H:%M}']})
    p.save()
    return f'[{name}] TokenScope re-enabled; {off:%H:%M}-{now:%H:%M} UTC recorded as unobserved.'


if __name__ == '__main__':
    try:
        print({'watch': watch, 'daily': daily, 'final': final, 'resume': resume}[sys.argv[1]](*sys.argv[2:]))
    except Exception as error:  # a broken check must be loud, never silent
        print(f'TokenScope pilot automation error in {sys.argv[1:]}: {type(error).__name__}: {error}')
