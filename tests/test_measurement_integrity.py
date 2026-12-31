"""End-to-end measurement-integrity checks: rows go through the real writer into SQLite, reports come from the CLI.

Every expected number is worked out by hand from the synthetic population, never taken from TokenScope's own code.
Weights: uncached 1, cache read 0.1, cache write 1.25, output 5 (docs/measurement.md).
"""
import json
import time
from contextlib import closing

from tokenscope.cli import main
from tokenscope.core import connect_writer, insert, project, writer_transaction

DAY = 86400


def usage(inp, read=0, write=0, out=0):
    return dict(input_tokens=inp - read - write, cache_read_tokens=read, cache_write_tokens=write, output_tokens=out,
                prompt_tokens=inp)


class Ledger:
    """Writes Hermes hook payloads through core.project/insert, as the observer does."""

    def __init__(self, home, profile='default'):
        self.path = (home if profile == 'default' else home / 'profiles' / profile) / 'tokenscope' / 'ledger.sqlite3'
        self.n, self.rows = 0, []

    def ok(self, sid, t, use, **extra):
        self.n += 1
        self.rows.append(('post_api_request', dict(api_request_id=f'r{self.n}', session_id=sid, started_at=t, ended_at=t + 1,
                                                   provider='p', model='m', usage=use, **extra)))

    def fail(self, sid, t, **extra):
        self.n += 1
        self.rows.append(('api_request_error', dict(api_request_id=f'r{self.n}', session_id=sid, started_at=t, ended_at=t + 1,
                                                    provider='p', model='m', error_type='Timeout', **extra)))

    def write(self):
        with closing(connect_writer(self.path, retention_seconds=400 * DAY)) as db, writer_transaction(db):
            for hook, payload in self.rows:
                insert(db, project(hook, payload), 400 * DAY)


def cli(capsys, *args, code=0):
    assert main([str(a) for a in args]) == code
    return json.loads(capsys.readouterr().out)


def experiment(tmp_path, capsys, before, after, failed_after=0, failed_before=0, n=30):
    """n sessions of one call each side of a change made 2 days ago; `before`/`after` are uncached prompt sizes."""
    home, now = tmp_path / 'h', time.time()
    start = now - 2 * DAY
    led = Ledger(home)
    for i in range(n):
        led.ok(f'b{i}', start - DAY + i * 60, usage(before))
        led.ok(f'a{i}', start + 3600 + i * 60, usage(after))
    for i in range(failed_after):
        led.fail(f'a{i % n}', start + 3 * 3600 + i)
    for i in range(failed_before):
        led.fail(f'b{i % n}', start - DAY / 2 + i)
    led.write()
    store = tmp_path / 'x.json'
    store.write_text(json.dumps({'experiments': [dict(
        name='e', lever='target_ratio', expected=None, profiles=['default'], note='', started_at=start, created_at=start,
        stopped_at=None, decision=dict(at=now, set_at=start, moved=[]), config_at_start={'default': {}})]}), encoding='utf-8')
    return cli(capsys, 'experiment', '--store', store, '--home', home, 'report', 'e', '--json')


def test_mission_example_failed_calls_with_unknown_usage_block_the_saving(tmp_path, capsys):
    """1,000 -> 100 per answered call, plus 1,000 failed calls of unknown cost: 90% cheaper is not established."""
    r = experiment(tmp_path, capsys, 1000, 100, failed_after=1000)
    assert r['after']['failed_unknown_calls'] == 1000  # the loader must deliver them
    assert not r['vs_same_length']['verdict'].startswith('improved')


def test_same_saving_without_failures_is_still_reported(tmp_path, capsys):
    r = experiment(tmp_path, capsys, 1000, 100)
    assert r['vs_same_length']['verdict'].startswith('improved')


def test_compression_events_do_not_cross_profiles(tmp_path, capsys):
    """Two profiles share a session id. Only `coder` compressed; `default`'s call must not become its 'next call'."""
    home, t = tmp_path / 'h', time.time() - 3600
    a, b = Ledger(home), Ledger(home, 'coder')
    b.ok('same', t, usage(100_000))
    b.rows.append(('post_auxiliary_call', dict(api_request_id='c1', session_id='same', started_at=t + 10, ended_at=t + 11,
                                                 provider='p', model='m', aux_task='compression', usage=usage(5000))))
    a.ok('same', t + 20, usage(7777, read=7000))
    a.write(), b.write()
    p = cli(capsys, 'compress-audit', '--home', home, '--json')['profiles']['coder']
    assert p['n'] == 1 and p['n_with_after'] == 0 and p['median_after'] is None


def test_budget_gate_does_not_pass_when_usage_is_unknown(tmp_path, capsys):
    """100 known units, 99 calls of unknown usage, limit 1,000: compliance is not established."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(100))
    for i in range(99):
        led.ok('s', t + 1 + i, None)
    led.write()
    rule = cli(capsys, 'check', '--home', home, '--max-day', 1000, '--json')['rules'][0]
    assert rule['status'] == 'unknown'


def test_budget_gate_counts_failed_calls_as_unknown(tmp_path, capsys):
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, usage(100))
    led.fail('s', t + 5)
    led.write()
    rule = cli(capsys, 'check', '--home', home, '--max-day', 1000, '--json')['rules'][0]
    assert rule['status'] == 'unknown'


def test_unknown_cache_counters_are_not_weighed_as_uncached(tmp_path, capsys):
    """100,000 prompt tokens with no cache counters: between 10,000 (all read) and 125,000 (all written)."""
    home, t = tmp_path / 'h', time.time() - 600
    led = Ledger(home)
    led.ok('s', t, dict(prompt_tokens=100_000, input_tokens=100_000, output_tokens=0))
    led.write()
    m = cli(capsys, 'models', '--home', home, '--json')['models'][0]
    assert m['weighted'] != 100_000
