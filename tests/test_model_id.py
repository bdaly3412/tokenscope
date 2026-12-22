"""A model id may end in a context-variant suffix such as [1m]; the ledger must keep it and the price sheet must match it."""
import sqlite3

import pytest

import test_opencode as oc
from tokenscope import core, opencode, prices, routing, sdk

USAGE = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0}


def stored(tmp_path, **payload):
    db = tmp_path / 'ledger.sqlite3'
    assert core.record(db, 'post_api_request', {'api_request_id': 'r1', 'started_at': 1.0, 'usage': USAGE, **payload})
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        return dict(c.execute('SELECT * FROM requests').fetchone())


@pytest.mark.parametrize('model', ['claude-opus-5-6[1m]', 'anthropic/claude-sonnet-5-6[1m]', 'claude-sonnet-5-6'])
def test_model_with_a_variant_suffix_reaches_the_ledger(tmp_path, model):
    db = tmp_path / 'ledger.sqlite3'
    assert core.record(db, 'post_api_request', {'api_request_id': 'r1', 'session_id': 's', 'started_at': 1.0, 'model': model,
                                                'usage': USAGE})
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT model FROM requests').fetchall() == [(model,)]


def test_response_model_with_a_suffix_is_kept(tmp_path):
    assert stored(tmp_path, response_model='claude-opus-5-6[1m]')['model'] == 'claude-opus-5-6[1m]'


def test_requested_model_wins_over_the_response_model(tmp_path):
    assert stored(tmp_path, model='claude-opus-5-6[1m]', response_model='claude-opus-5-6')['model'] == 'claude-opus-5-6[1m]'


@pytest.mark.parametrize('bad', ['m[1m] and text', 'm[a b]', 'm[', 'm[]', 'm]1m[', '[1m]', 'm[1m][1m]', 'https://x/m[1m]',
                                 'm[1m]\n', 'm[' + 'a' * 40 + ']', 'm' * 254 + '[1m]', 5, None])
def test_anything_else_in_brackets_is_still_refused(bad):
    assert core.model_id(bad) is None


def test_suffix_and_length_limits():
    assert core.model_id('m[' + 'a' * 16 + ']') and core.model_id('m[' + 'a' * 17 + ']') is None
    assert core.model_id('m' * 252 + '[1m]') and core.model_id('m' * 253 + '[1m]') is None


def test_only_model_fields_accept_the_suffix(tmp_path):
    fields = ('session_id', 'turn_id', 'task_id', 'provider', 'api_mode')
    row = stored(tmp_path, model='m[1m]', **{f: 'x[1m]' for f in fields})
    assert row['model'] == 'm[1m]' and 'x[1m]' not in row.values()
    aux = core.project('post_auxiliary_call', {'api_request_id': 'r2', 'aux_task': 'x[1m]', 'model': 'm[1m]'})
    assert 'x[1m]' not in aux and 'm[1m]' in aux
    (tmp_path / 'control').mkdir()  # the same keys do carry a valid value
    row = stored(tmp_path / 'control', **{f: f'ok-{f}' for f in fields})
    assert all(row[f] == f'ok-{f}' for f in fields if f in row) and {'session_id', 'turn_id', 'provider', 'api_mode'} <= row.keys()
    assert 'ok-aux' in core.project('post_auxiliary_call', {'api_request_id': 'r3', 'aux_task': 'ok-aux'})


def test_opencode_import_keeps_the_suffix_and_drops_an_invalid_model(tmp_path):
    data = oc.write_default(tmp_path, [oc.assistant('msg_1', 1, model=('anthropic', 'claude-opus-5-6[1m]')),
                                       oc.assistant('msg_2', 2, model=('anthropic', 'm[1m] free text'))])
    opencode.ingest(data, tmp_path / 'h')
    assert sorted((r['model'] or '-') for r in oc.rows(tmp_path / 'h')) == ['-', 'claude-opus-5-6[1m]']


def test_5_6_prices_with_and_without_the_suffix():
    kw = dict(uncached=500_000, cache_read=2_000_000, cache_write_5m=100_000, cache_write_1h=200_000, output=300_000)
    for m in ('claude-sonnet-5-6', 'claude-sonnet-5-6[1m]'):  # 2 / 0.10 / 2.5 / 4 / 10
        assert prices.quote(m, **kw) == (pytest.approx(5.25), '2026-12-22')
    for m in ('claude-opus-5-6', 'anthropic/claude-opus-5.6[1m]'):  # 4 / 0.20 / 5 / 8 / 20
        assert prices.quote(m, **kw) == (pytest.approx(10.5), '2026-12-22')
    assert prices.price('claude-opus-5-6-20261222[1m]', **kw) == pytest.approx(10.5)
    assert prices.price('claude-haiku-5-5[1m]', **kw) == pytest.approx(1.3625)  # prompt over 100,000 tokens: 0.5 / 0.05 / 0.625 / 1 / 2.5
    for m in ('nope[1m]', 'claude-opus-5-6[fast]', 'claude-opus-5-6[1m]\n'):
        assert prices.price(m, **kw) is None


def test_sdk_events_keep_the_suffix_on_model_only():
    event = {'agent': 'demo', 'event_id': 'e1', 'outcome': 'success', 'started_at': 1.0, 'model': 'claude-opus-5-6[1m]'}
    assert sdk.validate(event)['model'] == 'claude-opus-5-6[1m]'
    for field in ('session_id', 'provider', 'request_id'):
        with pytest.raises(ValueError, match=field):
            sdk.validate({**event, field: 'x[1m]'})
    with pytest.raises(ValueError, match=r'model.*suffix such as \[1m\]'):
        sdk.validate({**event, 'model': 'm[1m] free text'})
    with pytest.raises(ValueError) as e:
        sdk.validate({**event, 'provider': 'x[1m]'})
    assert 'suffix such as' not in str(e.value)


def test_routing_treats_the_1m_variant_as_the_same_model():
    assert routing._same('anthropic/claude-opus-5-6', 'claude-opus-5-6[1m]')
    assert not routing._same('claude-sonnet-5-6[1m]', 'claude-opus-5-6[1m]')
    assert not routing._same('[1m]', 'claude-opus-5-6[1m]') and not routing._same(None, 'm[1m]')
