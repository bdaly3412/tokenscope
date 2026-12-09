"""Read-only JSON CLI for a profile ledger."""

import argparse
import json
import math
import os
import sqlite3
from pathlib import Path

from .core import inspect_task, reader, summary
from .diagnose import DEFAULT_WEIGHTS


def _default_db():
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        if not os.environ.get('HERMES_HOME'):
            raise ValueError('set HERMES_HOME or pass --db when running outside Hermes') from None
        home = Path(os.environ['HERMES_HOME'])
    else:
        home = get_hermes_home()
    return home / 'tokenscope' / 'ledger.sqlite3'


def _health(db_path, doctor=False):
    result = {'mode': 'observe', 'db_path': str(db_path), 'ledger': 'not_initialized',
              'observer_liveness': 'unknown', 'counters': {}, 'last_completion_at': None}
    with reader(db_path) as db:
        if db is None:
            if doctor:
                result['integrity'] = 'not_checked'
            return result
        result['ledger'] = 'initialized'
        result['counters'] = dict(db.execute('SELECT name, count FROM observer_health'))
        result['last_completion_at'] = db.execute('SELECT max(ended_at) FROM requests').fetchone()[0]
        if doctor:
            result['journal_mode'] = db.execute('PRAGMA journal_mode').fetchone()[0]
            result['integrity'] = ('ok' if [row[0] for row in db.execute('PRAGMA quick_check')] == ['ok']
                                   else 'failed')
    return result


def _num_map(text, allowed=None):
    try:
        value = json.loads(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'invalid JSON: {e}')
    if not isinstance(value, dict) or any(
            not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v < 0
            for v in value.values()):
        raise argparse.ArgumentTypeError('expected a JSON object of string -> finite number >= 0')
    if allowed is not None and set(value) - set(allowed):
        raise argparse.ArgumentTypeError(f'unknown keys: {sorted(set(value) - set(allowed))}')
    return value


def _weights(text):
    return _num_map(text, DEFAULT_WEIGHTS)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='tokenscope')
    parser.add_argument('--db', type=Path, help='override profile ledger path')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('stats', 'status', 'doctor'):
        commands.add_parser(name)
    commands.add_parser('context').add_subparsers(dest='action', required=True).add_parser('inspect')
    task_commands = commands.add_parser('task').add_subparsers(dest='action', required=True)
    for action in ('inspect', 'export'):
        select = task_commands.add_parser(action).add_mutually_exclusive_group(required=True)
        select.add_argument('task_id', nargs='?')
        select.add_argument('--unallocated', action='store_true')
    dg = commands.add_parser('diagnose', help='weighted proxy, context growth and cache-rebuild diagnostics')
    dg.add_argument('--state-db', type=Path, help='Hermes state.db (read-only) to resolve missing model names')
    dg.add_argument('--weights', type=_weights, default={}, help='JSON overrides, e.g. {"output": 4}')
    dg.add_argument('--multipliers', type=_num_map, default={}, help='JSON model-substring multipliers, e.g. {"opus": 1.67}')
    dg.add_argument('--cap', type=int, default=200_000, help='flag sessions above this context with no compression')
    dg.add_argument('--rebuild-min', type=int, default=30_000, help='cache-write tokens that count as a rebuild')
    pc = commands.add_parser('pilot-check')
    pc.add_argument('--state-db', type=Path, required=True)
    pc.add_argument('--ledger', type=Path, action='append', required=True,
                    help="this profile's ledger first; repeat for other profiles' ledgers (delegated children)")
    pc.add_argument('--session', action='append', default=[])
    pc.add_argument('--day', help='UTC day YYYY-MM-DD, selected by sessions.ended_at')
    pc.add_argument('--since', type=float, help='with --day: skip sessions that started before this epoch time')
    pc.add_argument('--stop-rule', action='store_true',
                    help='append the OPERATOR STOP RULE input (S, T, k, attempt_upper_bound); never affects the verdict')
    for flag, default in (('max-turns', 60), ('api-max-retries', 2), ('auto-recovery-cycles', 0), ('stream-retries', 2),
                          ('compression-max-attempts', 3)):
        pc.add_argument(f'--{flag}', type=int, default=default, help='pinned Hermes value (default %(default)s)')
    pc.add_argument('--daily-limit', type=int, default=720, help='operator daily stop on attempt_upper_bound (default %(default)s)')
    pc.add_argument('--window-limit', type=int, default=180, help='operator 5-minute stop on k x message rows (default %(default)s)')
    args = parser.parse_args(argv)
    if args.command == 'pilot-check':
        from .pilot_check import EXIT_CODES, check

        params = dict(max_turns=args.max_turns, api_max_retries=args.api_max_retries,
                      auto_recovery_cycles=args.auto_recovery_cycles, stream_retries=args.stream_retries,
                      compression_max_attempts=args.compression_max_attempts, daily_limit=args.daily_limit,
                      window_limit=args.window_limit) if args.stop_rule else None
        report = check(args.state_db, args.ledger, args.session, args.day, params, since=args.since)
        print(json.dumps(report, indent=2))
        return EXIT_CODES[report['verdict']]
    try:
        db = args.db or _default_db()
        if args.command == 'stats':
            data = summary(db)
        elif args.command == 'diagnose':
            from .diagnose import diagnose

            data = diagnose(db, args.state_db, args.weights, args.multipliers, args.cap, args.rebuild_min)
        elif args.command == 'context':
            from .context import inspect_fixture

            data = inspect_fixture(db)
        elif args.command == 'task':
            rows = inspect_task(db, args.task_id)
            data = rows if args.action == 'export' else {'task_id': args.task_id, 'requests': rows}
        else:
            health = _health(db, doctor=args.command == 'doctor')
            print(json.dumps(health, indent=2))
            return int(args.command == 'doctor' and (health['integrity'] != 'ok' or health.get('journal_mode') != 'wal'))
    except (OSError, sqlite3.Error) as error:
        print(json.dumps({'error': 'ledger_unavailable', 'type': type(error).__name__}))
        return 1
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(data, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
