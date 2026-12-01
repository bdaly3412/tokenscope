"""Hermes directory plugin. Install the TokenScope core as a sibling package."""

import atexit


def register(ctx):
    from hermes_constants import get_hermes_home

    from .tokenscope.core import HOOKS
    from .tokenscope.observer import Observer

    worker = Observer(get_hermes_home() / 'tokenscope' / 'ledger.sqlite3')
    atexit.register(worker.close)

    def cleanup():
        atexit.unregister(worker.close)
        worker.close()

    ctx.on_unload(cleanup)
    for hook in HOOKS:
        ctx.register_hook(hook, worker.callback(hook))
