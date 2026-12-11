"""Observe one Chat user-text slot on an explicitly opted-in loopback fixture."""

import hmac
import json
import logging
import secrets
import threading
from collections import Counter
from contextlib import suppress
from pathlib import Path
from typing import Any

SOURCE = 'chat_user_text'
MAX_REQUESTS = 32
MAX_MESSAGES = 8
MAX_CHARS = 8192
MAX_FILE_BYTES = 8192
USAGE_FIELDS = ('prompt_tokens', 'output_tokens', 'cache_read_tokens', 'reasoning_tokens')
logger = logging.getLogger(__name__)


def _report_path(db_path):
    return Path(db_path).with_name('context-fixture.json')


def _usage(usage):
    return {name: value if type(value := usage.get(name)) is int and 0 <= value <= 2**31 - 1 else None
            for name in USAGE_FIELDS}


class FixtureContext:
    def __init__(self, db_path, port):
        self.path = _report_path(db_path)
        self._url = f'http://127.0.0.1:{port}/v1'
        self._lock = threading.Lock()
        self._secret = secrets.token_bytes(32)
        self._attempts = {}
        self._rows = []
        self._skipped = Counter()

    def _key(self, payload):
        if (payload.get('api_mode'), payload.get('provider'), payload.get('model'), payload.get('base_url')) != (
                'chat_completions', 'custom', 'fixture-model', self._url):
            return None
        session, request, start = (payload.get(k) for k in ('session_id', 'api_request_id', 'started_at'))
        if (type(session) is str and 0 < len(session) <= 256 and type(request) is str
                and 0 < len(request) <= 256 and type(start) in (int, float) and 0 <= start < 2**53):
            return session, request, start
        return None

    def pre(self, **payload):
        key = self._key(payload)
        if key is None:
            return
        with self._lock:
            if self._secret is None or key in self._attempts:
                return
            if len(self._attempts) >= MAX_REQUESTS:
                self._skipped['attempt_limit'] = min(self._skipped['attempt_limit'] + 1, 2**31 - 1)
                return
            index, text = None, None
            messages = payload.get('request_messages')
            if type(messages) is list:
                for i, message in enumerate(messages[:MAX_MESSAGES]):
                    if type(message) is dict and message.get('role') == 'user':
                        index, text = i, message.get('content')
                        break
            if index is None or type(text) is not str or not 0 < len(text) <= MAX_CHARS:
                self._skipped['unsupported_slot'] = min(self._skipped['unsupported_slot'] + 1, 2**31 - 1)
                return
            digest = hmac.digest(self._secret, text.encode('utf-8', errors='surrogatepass'), 'sha256')
            self._attempts[key] = (len(self._attempts), (key[0], index, digest), (len(text) + 3) // 4)

    def post(self, **payload):
        key = self._key(payload)
        if key is None:
            return
        with self._lock:
            match = self._attempts.get(key)
            if match is not None:
                ordinal, identity, estimate = match
                usage = payload.get('usage')
                self._rows.append((ordinal, identity, estimate, _usage(usage if type(usage) is dict else {})))
                self._attempts[key] = None

    def close(self):
        with self._lock:
            if self._secret is None:
                return
            self._secret = None
            rows, self._rows = self._rows, []
            skipped = dict(self._skipped, incomplete=sum(v is not None for v in self._attempts.values()))
            self._attempts.clear()
        components = {}
        requests = []
        for _, identity, estimate, usage in sorted(rows):
            component = components.setdefault(identity, len(components) + 1)
            requests.append(dict(message_index=identity[1], component=component,
                                 local_token_estimate=estimate, fixture_usage=usage))
        data = json.dumps(dict(requests=requests, skipped=skipped), separators=(',', ':')).encode('ascii')
        if len(data) > MAX_FILE_BYTES:
            return
        staging = self.path.with_suffix('.tmp')  # Single disposable-profile writer; cap crash leftovers too.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            staging.write_bytes(data)
            staging.replace(self.path)
        except OSError:
            logger.warning('TokenScope cannot write fixture context evidence')
        finally:
            with suppress(OSError):
                staging.unlink(missing_ok=True)


def inspect_fixture(db_path) -> dict[str, Any]:
    from .lab.analysis import Part, analyse

    result = dict(evidence='installed_hermes_loopback_fixture', status='not_captured',
                  source=SOURCE, estimate_method='ceil(codepoints / 4); text only',
                  requests=[], skipped={}, analysis=None)
    try:
        with _report_path(db_path).open('rb') as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return result
    if len(data) > MAX_FILE_BYTES:
        return dict(result, status='invalid')
    try:
        stored = json.loads(data)
        requests = stored['requests']
        if type(requests) is not list or len(requests) > MAX_REQUESTS:
            return dict(result, status='invalid')
        if any(not (type(r['message_index']) is int and 0 <= r['message_index'] < MAX_MESSAGES
                    and type(r['component']) is int and 1 <= r['component'] <= MAX_REQUESTS
                    and type(r['local_token_estimate']) is int and 0 < r['local_token_estimate'] <= MAX_CHARS // 4)
               for r in requests):
            return dict(result, status='invalid')
        result['requests'] = [dict(message_index=r['message_index'], component=r['component'],
                                   local_token_estimate=r['local_token_estimate'], fixture_usage=_usage(r['fixture_usage']))
                              for r in requests]
        result['skipped'] = {k: v for k in ('attempt_limit', 'unsupported_slot', 'incomplete')
                             if type(v := stored['skipped'].get(k, 0)) is int and 0 <= v <= 2**31 - 1}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return dict(result, status='invalid', requests=[], skipped={})
    seen = set()
    for request in result['requests']:
        component = request['component']
        request['slot_observation'] = 'same_slot_replay' if component in seen else 'first_observed'
        seen.add(component)
        total = request['fixture_usage']['prompt_tokens']
        request['unexplained_prompt_gap_diagnostic'] = (
            None if total is None else total - request['local_token_estimate'])
    result['prompt_gap_method'] = ('fixture prompt counter minus single-slot local estimate; '
                                   'not reconciled usage or measured attribution')
    analysis = analyse([[Part(str(r['component']), SOURCE, r['local_token_estimate'])] for r in result['requests']])
    # The input is a single projected slot, not a provider prefix or cache key.
    del analysis['prefix_changes']
    for component in analysis['components']:
        component['component'] = int(component.pop('fingerprint'))
    return dict(result, status='captured', analysis=analysis)
