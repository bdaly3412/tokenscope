"""Hermes directory plugin. Install the TokenScope core as a sibling package."""

import atexit
import os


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

    try:
        from .tokenscope.alert import make_hook

        ctx.register_hook('pre_llm_call', make_hook(get_hermes_home(), db_path.parent, db_path))
    except Exception:  # an alert problem must never stop the observer loading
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
