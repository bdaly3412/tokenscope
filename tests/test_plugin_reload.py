"""Offline plugin registration/unload fixture; no Hermes gateway or provider is started."""
import importlib
import importlib.util
import sqlite3
import sys
import threading
import types
from contextlib import closing
from pathlib import Path

from tokenscope import core


class PluginContext:
    def __init__(self):
        self.hooks = {}
        self.unload = []

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def on_unload(self, fn):
        self.unload.append(fn)

    def register_cli_command(self, *args, **kwargs):
        pass


def test_hot_reload_overlap_drains_old_plugin_and_deduplicates(tmp_path, monkeypatch, caplog):
    # Execute the actual plugin's register and unload callbacks, but provide a disposable Hermes home.
    constants = types.ModuleType('hermes_constants')
    constants.get_hermes_home = lambda: tmp_path
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.delenv('TOKENSCOPE_CONTEXT_FIXTURE_PORT', raising=False)
    root = Path(__file__).resolve().parents[1]
    name = 'ts_reload_fixture'
    spec = importlib.util.spec_from_file_location(name, root / '__init__.py',
                                                  submodule_search_locations=[str(root)])
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, plugin)
    spec.loader.exec_module(plugin)
    observer_module = importlib.import_module(f'{name}.tokenscope.observer')
    busy = threading.Event()
    original_write = observer_module.Observer._write

    def signal_contention(self, row):
        try:
            return original_write(self, row)
        except sqlite3.OperationalError as error:
            if observer_module._busy(error):
                busy.set()
            raise

    monkeypatch.setattr(observer_module.Observer, '_write', signal_contention)
    db = tmp_path / 'tokenscope' / 'ledger.sqlite3'
    assert core.record(db, 'post_api_request', {'api_request_id': 'seed'})
    old, new = PluginContext(), PluginContext()
    try:
        # Hold the ledger while both plugin instances load, as in the documented pilot incident.
        # Wait for an observed SQLite lock failure, not an arbitrary sleep.
        with closing(sqlite3.connect(db)) as lock:
            lock.execute('BEGIN IMMEDIATE')
            plugin.register(old)
            plugin.register(new)
            assert busy.wait(10), 'fixture did not encounter real writer contention'
            lock.rollback()
        # Both instances see one shared event; the old instance also has its own queued event.
        for ctx in (old, new):
            ctx.hooks['post_api_request'](api_request_id='shared', started_at=1.0)
        old.hooks['post_api_request'](api_request_id='before-unload', started_at=2.0)
        assert len(old.unload) == len(new.unload) == 1
        old.unload.pop()()
        # Even if a stale hook reference survives a reload, it must stop accepting data.
        old.hooks['post_api_request'](api_request_id='stale', started_at=3.0)
        new.hooks['post_api_request'](api_request_id='after-reload', started_at=4.0)
    finally:
        for ctx in (old, new):
            for unload in ctx.unload:
                unload()
    assert core.summary(db)['requests'] == 4  # seed, shared, before-unload, after-reload
    with core.reader(db) as ledger:
        assert {row[0] for row in ledger.execute('SELECT request_id FROM requests')} == {
            'seed', 'shared', 'before-unload', 'after-reload'}
        health = dict(ledger.execute('SELECT * FROM observer_health'))
        assert ledger.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert health['worker_starts'] == 2
    assert health['duplicates'] == 1
    assert not {'dropped', 'write_errors', 'maintenance_errors'} & health.keys()
    assert 'ledger busy' not in caplog.text
    assert 'shutdown timed out' not in caplog.text
