"""Cost of the cache-bust pre_api_request callback on realistic payloads. Synthetic text, no provider calls.

Run from the repo root: python benchmarks/cachebust.py [--calls N]. Prints JSON. Measures the callback as Hermes
calls it (hash on the agent thread, then queue.put_nowait) against a no-op; excludes Hermes's own copy/sanitise
of the request and the background SQLite write.
"""
import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tokenscope.cachebust import Fingerprinter  # noqa: E402
from tokenscope.observer import Observer  # noqa: E402


def payload(i, system_chars, tools, history):
    messages = [{'role': 'system', 'content': 'S'}] + [
        {'role': 'user' if m % 2 == 0 else 'assistant', 'content': f'message {m} ' + 'lorem ipsum ' * 80}
        for m in range(history + i)]
    schemas = [{'type': 'function', 'function': {'name': f'tool_{t}', 'description': 'does a thing ' * 30,
                'parameters': {'type': 'object', 'properties': {f'p{k}': {'type': 'string', 'description': 'x' * 40}
                                                                for k in range(8)}}}} for t in range(tools)]
    return {'session_id': 'bench', 'api_request_id': f'r{i}', 'started_at': 1.7e9 + i,
            'system_prompt': 'x' * system_chars, 'request_messages': messages,
            'request': {'method': 'POST', 'body': {'tools': schemas}}}


def run(calls=60, system_chars=120_000, tools=80, history=100):
    with tempfile.TemporaryDirectory() as d:
        obs = Observer(Path(d) / 'ledger.sqlite3')
        fp = obs.fingerprint_callback(Fingerprinter(b'k' * 32, 3600))
        payloads = [payload(i, system_chars, tools, history) for i in range(calls)]
        sizes = {'system_chars': system_chars, 'tools': tools, 'tools_json_bytes': len(json.dumps(payloads[0]['request'])),
                 'messages': len(payloads[0]['request_messages']),
                 'messages_json_bytes': len(json.dumps(payloads[0]['request_messages']))}
        times = []
        for p in payloads:
            start = time.perf_counter_ns()
            fp(**p)
            times.append(time.perf_counter_ns() - start)
        obs.close()
    ms = sorted(t / 1e6 for t in times)
    return {**sizes, 'calls': calls, 'median_ms': round(statistics.median(ms), 3),
            'p95_ms': round(ms[int(.95 * calls) - 1], 3), 'max_ms': round(ms[-1], 3)}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--calls', type=int, default=60)
    args = ap.parse_args()
    print(json.dumps({'light (30 msgs)': run(args.calls, history=30), 'realistic (100 msgs)': run(args.calls),
                      'heavy (400 msgs)': run(args.calls, history=400)}, indent=2))
