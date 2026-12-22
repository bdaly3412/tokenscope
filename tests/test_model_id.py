"""A model id may end in a context-variant suffix such as [1m]; the ledger must keep it and the price sheet must match it."""
import sqlite3

import pytest

from tokenscope import core, prices, sdk

USAGE = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0}


@pytest.mark.parametrize('model', ['claude-opus-5-6[1m]', 'anthropic/claude-sonnet-5-6[1m]', 'claude-sonnet-5-6'])
def test_model_with_a_variant_suffix_reaches_the_ledger(tmp_path, model):
    db = tmp_path / 'ledger.sqlite3'
    assert core.record(db, 'post_api_request', {'api_request_id': 'r1', 'session_id': 's', 'started_at': 1.0, 'model': model,
                                                'usage': USAGE})
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT model FROM requests').fetchall() == [(model,)]


def test_response_model_with_a_suffix_is_kept():
    row = core.project('post_api_request', {'api_request_id': 'r1', 'response_model': 'claude-opus-5-6[1m]'})
    assert 'claude-opus-5-6[1m]' in row


@pytest.mark.parametrize('bad', ['m[1m] and text', 'm[a b]', 'm[', 'm[]', 'm]1m[', '[1m]', 'm[1m][1m]', 'https://x/m[1m]',
                                 'm[1m]\n', 'm[' + 'a' * 40 + ']', 'm' * 254 + '[1m]', 5, None])
def test_anything_else_in_brackets_is_still_refused(bad):
    assert core.model_id(bad) is None


def test_only_model_fields_accept_the_suffix():
    assert core.identifier('s[1m]') is None
    row = core.project('post_api_request', {'api_request_id': 'r1', 'session_id': 's[1m]', 'provider': 'p[1m]'})
    assert 's[1m]' not in row and 'p[1m]' not in row


def test_5_6_prices_with_and_without_the_suffix():
    kw = dict(uncached=500_000, cache_read=2_000_000, cache_write_5m=100_000, cache_write_1h=200_000, output=300_000)
    for m in ('claude-sonnet-5-6', 'claude-sonnet-5-6[1m]'):  # 2 / 0.10 / 2.5 / 4 / 10
        assert prices.quote(m, **kw) == (pytest.approx(5.25), '2026-12-22')
    for m in ('claude-opus-5-6', 'anthropic/claude-opus-5.6[1m]'):  # 4 / 0.20 / 5 / 8 / 20
        assert prices.quote(m, **kw) == (pytest.approx(10.5), '2026-12-22')
    assert prices.price('nope[1m]', **kw) is None


def test_sdk_events_keep_the_suffix_on_model_only():
    event = {'agent': 'demo', 'event_id': 'e1', 'outcome': 'success', 'started_at': 1.0, 'model': 'claude-opus-5-6[1m]'}
    assert sdk.validate(event)['model'] == 'claude-opus-5-6[1m]'
    for field in ('session_id', 'provider', 'request_id'):
        with pytest.raises(ValueError, match=field):
            sdk.validate({**event, field: 'x[1m]'})
    with pytest.raises(ValueError, match='model'):
        sdk.validate({**event, 'model': 'm[1m] free text'})
