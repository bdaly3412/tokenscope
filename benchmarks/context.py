"""Paired installed-Hermes task latency; no real provider or quota usage."""

import argparse
import json
import math
import os
import platform
import random
import runpy
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from tokenscope.context import inspect_fixture
from tokenscope.core import summary


def _percentile(samples, fraction):
    return sorted(samples)[math.ceil(fraction * len(samples)) - 1]


def _distribution(samples):
    return dict(median=statistics.median(samples), p95=_percentile(samples, .95))


OBSERVE_PAIRS = 80
IDLE_OBSERVE_PAIRS = 240


def run(pairs, observe=False):
    script = Path(__file__).resolve().parents[1] / 'tests' / 'test_core_hermes_integration.py'
    harness = runpy.run_path(str(script))  # Use the same audited child and HTTP fixture as pytest.
    revision = subprocess.check_output(['git', '-C', os.environ['TOKENSCOPE_HERMES_SOURCE'],
                                        'rev-parse', '--short=10', 'HEAD'], text=True).strip()
    samples = []
    with tempfile.TemporaryDirectory(prefix='tokenscope-paired-') as root:
        # One unreported warm-up pair warms host/OS state; each arm still starts fresh.
        for i in range(-1, pairs):
            if observe and i in (-1, 0):
                print('Loopback warm-up started' if i == -1 else 'Warm-up verified; measured pairs started',
                      file=sys.stderr, flush=True)
            pair = {}
            order = ('off', 'on') if i % 2 == 0 else ('on', 'off')
            with harness['_loopback']() as (port, wire):
                for arm in order:
                    before = len(wire)
                    variant = 'replay-observe' if observe and arm == 'on' else f'replay-{arm}'
                    db, timing = harness['_launch'](Path(root) / f'{i}-{arm}', variant, port)
                    requests = wire[before:]
                    assert [r[:3] for r in requests] == [('POST', '/v1/chat/completions', 'fixture-model')] * 2
                    assert all(r[3][1] == {'role': 'user', 'content': harness['PRIVATE']} for r in requests)
                    assert timing['outputs'] == ['fixture-ok', 'fixture-ok']
                    captured = inspect_fixture(db)
                    if arm == 'on':
                        assert summary(db)['requests'] == 2
                    if arm == 'on' and not observe:
                        assert [r['message_index'] for r in captured['requests']] == [1, 1]
                        assert [c['requests_present'] for c in captured['analysis']['components']] == [2]
                    else:
                        assert captured['status'] == 'not_captured'
                    pair[f'{arm}_ms'] = timing['elapsed_ns'] / 1_000_000
                    if observe and pairs == IDLE_OBSERVE_PAIRS:
                        pair[f'{arm}_requests'] = len(requests)
                        pair[f'{arm}_outputs'] = len(timing['outputs'])
            if i >= 0:
                samples.append(dict(order=list(order), **pair))
    disabled = [r['off_ms'] for r in samples]
    enabled = [r['on_ms'] for r in samples]
    delta = [b - a for a, b in zip(disabled, enabled)]
    relative = [100 * d / a for a, d in zip(disabled, delta)]
    rng = random.Random(0)
    bootstrapped = [statistics.median(rng.choices(relative, k=pairs)) for _ in range(10000)]
    return {
        'evidence': 'installed Hermes against guarded synthetic loopback Chat fixture',
        'hermes_source_revision': revision, 'host_platform': platform.system(),
        'measurement': 'two run_conversation calls; excludes process/agent setup, unload and final drain',
        'enabled_arm': 'TokenScope normal Observe (fixture attribution disabled)' if observe else
                       'TokenScope ledger and fixture attribution',
        'stopping_rule': f'fixed {pairs} measured pairs after one warm-up; abort on any failed check; no optional stopping'
                         if observe else 'fixed requested pair count after one warm-up',
        'paired_trials': pairs, 'warmup_pairs_discarded': 1,
        'verified_http_requests_per_arm': 2 * pairs, 'verified_task_outputs_per_arm': 2 * pairs,
        'disabled_ms': _distribution(disabled), 'enabled_ms': _distribution(enabled),
        'paired_delta_ms': _distribution(delta), 'paired_delta_percent': _distribution(relative),
        'median_paired_delta_percent_bootstrap_95_interval': [
            _percentile(bootstrapped, .025), _percentile(bootstrapped, .975)],
        'interval_method': 'percentile bootstrap over pairs; 10000 resamples, RNG seed 0',
        'p95_method': 'nearest rank; descriptive only',
        'samples': samples, 'production_overhead_percent': None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pairs', type=int)
    arms = parser.add_mutually_exclusive_group()
    arms.add_argument('--observe', action='store_true', help='Repeat the original 80-pair normal Observe run')
    arms.add_argument('--observe-idle', action='store_true', help='Independent 240-pair normal Observe run; reserve the host first')
    args = parser.parse_args()
    observe = args.observe or args.observe_idle
    if observe and args.pairs is not None:
        parser.error('Observe protocols use fixed sample counts; do not specify --pairs')
    pairs = IDLE_OBSERVE_PAIRS if args.observe_idle else OBSERVE_PAIRS if observe else (12 if args.pairs is None else args.pairs)
    if pairs < 2:
        parser.error('at least two pairs required')
    for name in ('TOKENSCOPE_HERMES_SOURCE', 'TOKENSCOPE_HERMES_PYTHON'):
        if not os.environ.get(name):
            parser.error(f'set {name}')
    print(json.dumps(run(pairs, observe), indent=2))


if __name__ == '__main__':
    main()
