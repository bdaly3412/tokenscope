"""TokenScope Hermes plugin: observe model calls into a local ledger; reports via `hermes tokenscope`."""

import argparse
import atexit
import os


def _cli_setup(parser):
    parser.add_argument('args', nargs=argparse.REMAINDER, help='TokenScope command and options, e.g. `today --json`')


def _cli_run(ns):
    from .tokenscope.cli import main

    argv = list(getattr(ns, 'args', None) or [])
    if not argv or argv[0] == 'help':
        argv = ['--help']
    try:
        return main(argv)
    except SystemExit as exc:  # argparse --help / usage errors
        return exc.code if isinstance(exc.code, int) else 0


def _register_cachebust(ctx, worker, data_dir):
    """Opt-in (`hermes tokenscope cachebust on`): registering makes Hermes copy every request for the hook, so it is
    registered only when enabled. The outcome goes to cachebust-status.json for `cachebust status`. The hook
    re-checks the key and settings files every few seconds and stops itself after `cachebust off`."""
    try:
        from .tokenscope import cachebust
    except Exception:  # diagnosis must never stop the observer loading
        return False
    try:
        if not cachebust.enabled(data_dir):
            cachebust.clear_status(data_dir)
            return False
        from .tokenscope.core import reader, retention_window

        with reader(data_dir / 'ledger.sqlite3') as db:  # a process without the variable goes by what the ledger stores
            keep = retention_window(db)
        fingerprinter = cachebust.Fingerprinter(cachebust.load_key(data_dir), keep, data_dir=data_dir)
        ctx.register_hook('pre_api_request', worker.fingerprint_callback(fingerprinter))
    except Exception as exc:  # health: allow BLE001 -- class name only; diagnosis must never stop the observer
        try:
            cachebust.write_status(data_dir, False, error=type(exc).__name__)
        except Exception:  # health: allow BLE001 -- the status file is best effort
            pass
        return False
    try:
        cachebust.write_status(data_dir, True, key=fingerprinter.key_id, stopped=fingerprinter.stopped)
    except Exception:  # health: allow BLE001 -- the status file is best effort
        pass
    return True


def register(ctx):
    from hermes_constants import get_hermes_home

    from .tokenscope.core import HOOKS
    from .tokenscope.observer import Observer

    db_path = get_hermes_home() / 'tokenscope' / 'ledger.sqlite3'
    worker = Observer(db_path)
    atexit.register(worker.close)

    def cleanup():
        atexit.unregister(worker.close)
        worker.close()

    ctx.on_unload(cleanup)
    for hook in HOOKS:
        ctx.register_hook(hook, worker.callback(hook))

    _register_cachebust(ctx, worker, db_path.parent)

    try:
        from .tokenscope.alert import make_hook

        ctx.register_hook('pre_llm_call', make_hook(get_hermes_home(), db_path.parent, db_path))
    except Exception:  # an alert problem must never stop the observer loading
        pass

    try:  # `hermes tokenscope today` etc., so a plugin install needs no separate Python package
        ctx.register_cli_command('tokenscope', 'TokenScope usage reports (read-only)', _cli_setup, _cli_run,
                                 description='Runs the TokenScope CLI. Try: hermes tokenscope today | week | context '
                                             '| tools | projects | waste | alert status. Pass `help` for the full list.')
    except Exception:  # older Hermes without plugin CLI commands; the observer still loads
        pass

    port = os.environ.get('TOKENSCOPE_CONTEXT_FIXTURE_PORT', '')
    if 0 < len(port) <= 5 and port.isascii() and port.isdecimal() and 0 < int(port) <= 65535:
        from .tokenscope.context import FixtureContext

        fixture = FixtureContext(db_path, int(port))
        atexit.register(fixture.close)

        def cleanup_fixture():
            atexit.unregister(fixture.close)
            fixture.close()

        ctx.on_unload(cleanup_fixture)
        ctx.register_hook('pre_api_request', fixture.pre)
        ctx.register_hook('post_api_request', fixture.post)
