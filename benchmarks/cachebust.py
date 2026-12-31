"""Cost of the cache-bust pre_api_request callback on realistic payloads. Synthetic text, no provider calls.

Run from the repo root: python benchmarks/cachebust.py [--calls N]. Prints JSON. Measures the callback as Hermes
calls it (hash on the agent thread, then queue.put_nowait); excludes Hermes's own copy/sanitise of the request and
the background SQLite write. The image cases show the history byte cap (cachebust.MAX_HISTORY_BYTES) at work.
"""
import argparse
import base64
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tokenscope import cachebust  # noqa: E402
from tokenscope.cachebust import Fingerprinter  # noqa: E402
from tokenscope.observer import Observer  # noqa: E402


IMAGE = base64.b64encode(os.urandom(1_125_000)).decode()  # 1.5 MB of base64, as an attached screenshot is sent


def payload(i, system_chars, tools, history, images=0):
    messages = [{'role': 'system', 'content': 'S'}] + [
        {'role': 'user' if m % 2 == 0 else 'assistant', 'content': f'message {m} ' + 'lorem ipsum ' * 80}
        for m in range(history + i)]
    for k in range(images):  # Anthropic-shaped image parts early in the history, so every later call re-reads them
        messages.insert(2 + k, {'role': 'user', 'content': [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': IMAGE}},
            {'type': 'text', 'text': f'screenshot {k}'}]})
    schemas = [{'type': 'function', 'function': {'name': f'tool_{t}', 'description': 'does a thing ' * 30,
                'parameters': {'type': 'object', 'properties': {f'p{k}': {'type': 'string', 'description': 'x' * 40}
                                                                for k in range(8)}}}} for t in range(tools)]
    return {'session_id': 'bench', 'api_request_id': f'r{i}', 'started_at': 1.7e9 + i,
            'system_prompt': 'x' * system_chars, 'request_messages': messages,
            'request': {'method': 'POST', 'body': {'tools': schemas}}}


def run(calls=60, system_chars=120_000, tools=80, history=100, images=0):
    with tempfile.TemporaryDirectory() as d:
        obs = Observer(Path(d) / 'ledger.sqlite3')
        cachebust.set_enabled(d, True)  # as the plugin builds it: a key on disk, re-checked every CHECK_INTERVAL_S
        fingerprinter = Fingerprinter(cachebust.load_key(d), 3600, data_dir=d)
        fp = obs.fingerprint_callback(fingerprinter)
        payloads = [payload(i, system_chars, tools, history, images) for i in range(calls)]
        sizes = {'system_chars': system_chars, 'tools': tools, 'tools_json_bytes': len(json.dumps(payloads[0]['request'])),
                 'messages': len(payloads[0]['request_messages']),
                 'messages_json_bytes': len(json.dumps(payloads[0]['request_messages']))}
        times = []
        for p in payloads:
            start = time.perf_counter_ns()
            fp(**p)
            times.append(time.perf_counter_ns() - start)
        sizes['history_hashed'] = fingerprinter.row(payloads[-1])[6] is not None
        if not obs.close(timeout=60):  # not part of the measurement; Windows cannot delete the folder while the writer has it open
            raise RuntimeError('the observer did not finish writing within 60 s')
    ms = sorted(t / 1e6 for t in times)
    return {**sizes, 'calls': calls, 'median_ms': round(statistics.median(ms), 3),
            'p95_ms': round(ms[int(.95 * calls) - 1], 3), 'max_ms': round(ms[-1], 3)}


def key_check(n=2000):
    """Cost of one full key/settings re-check (two os.stat calls), forced on every call with interval 0."""
    with tempfile.TemporaryDirectory() as d:
        cachebust.set_enabled(d, True)
        fp = Fingerprinter(cachebust.load_key(d), 3600, data_dir=d, check_interval=0)
        start = time.perf_counter_ns()
        for _ in range(n):
            fp.active()
        return {'key_check_us': round((time.perf_counter_ns() - start) / n / 1e3, 1)}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--calls', type=int, default=60)
    args = ap.parse_args()
    print(json.dumps({**key_check(), 'light (30 msgs)': run(args.calls, history=30), 'realistic (100 msgs)': run(args.calls),
                      'heavy (400 msgs)': run(args.calls, history=400),
                      '100 msgs + 1 image (1.5 MB, under the cap)': run(args.calls, images=1),
                      '100 msgs + 3 images (4.5 MB, over the cap)': run(args.calls, images=3)}, indent=2))
