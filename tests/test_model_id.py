"""A model id may end in a context-variant suffix such as [1m]; the ledger must keep it and the price sheet must match it."""
import sqlite3

import pytest

import test_opencode as oc
from tokenscope import core, counterfactual, opencode, outcomes, prices, routing, sdk
from tokenscope.cli import main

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


PLAIN, WIDE, MULT = 'claude-opus-5-5', 'claude-opus-5-5[1m]', {'opus': 2.0, 'haiku': 0.5}


def ledger_row(i, model, session=None, tokens=1000):
    return dict(profile='p', event_id=f'e{i}', kind='main', session_id=session or f's{i}', started_at=1_000_000.0 + i, model=model,
                input_tokens=tokens, cached_input_tokens=0, cache_write_tokens=0, output_tokens=100)


def world(*models):
    """One passed task with one call per model name."""
    old = dict(ledger_row(-1, PLAIN, session='old'), started_at=0.0)  # recorded long before: no session here began earlier
    return [outcomes._task(f's{i}', True, f's{i}') for i in range(len(models))], [old] + [ledger_row(i, m) for i, m in enumerate(models)]


@pytest.mark.parametrize('recorded, target', [(PLAIN, WIDE), (WIDE, PLAIN), (WIDE, WIDE)])
def test_a_policy_may_route_to_the_1m_variant_and_moves_nothing_already_there(recorded, target):
    rule = dict(when=dict(kind='main'), route_to='haiku')
    for policy in (dict(rules=[{**rule, 'route_to': target}]), dict(rules=[{**rule, 'when': dict(kind='auxiliary')}], default=target)):
        assert routing.simulate([ledger_row(0, recorded)], {}, MULT, routing.parse_policy(policy))['calls_moved'] == 0
        assert routing.simulate([ledger_row(0, 'haiku')], {}, MULT, routing.parse_policy(policy))['calls_moved'] == 1


@pytest.mark.parametrize('bad', ['[1m]', 'm[1m] and text', 'm[1m][1m]', 5])
def test_a_policy_still_refuses_a_name_that_is_not_a_model_id(bad):
    rule = dict(when=dict(kind='main'), route_to='m')
    for policy in (dict(rules=[{**rule, 'route_to': bad}]), dict(rules=[rule], default=bad)):
        with pytest.raises(routing.PolicyError, match='must be a model name'):
            routing.parse_policy(policy)
    for policy in (dict(rules=[{**rule, 'id': 'x[1m]'}]), dict(rules=[rule], name='x[1m]')):  # the suffix is for models only
        with pytest.raises(routing.PolicyError, match='plain identifier'):
            routing.parse_policy(policy)


@pytest.mark.parametrize('target', [PLAIN, WIDE])
def test_quality_evidence_counts_tasks_on_either_variant(target):
    tasks, rows = world(PLAIN, WIDE, 'claude-haiku-5-5')
    assert routing.quality_evidence(tasks, rows, {}, MULT, [target])['by_model'][target]['tasks'] == 2


@pytest.mark.parametrize('target', [PLAIN, WIDE])
def test_counterfactual_does_not_move_a_task_to_the_model_it_ran_on(target):
    tasks, rows = world(PLAIN, WIDE, 'claude-haiku-5-5')
    block, = counterfactual.compare(tasks, rows, {}, MULT, [target])['targets']
    assert (block['target'], block['base_tasks'], block['target_tasks']) == (target, 1, 2)
    with pytest.raises(counterfactual.InputError, match='same recorded model'):
        counterfactual.compare(tasks, rows, {}, MULT, [target], PLAIN if target == WIDE else WIDE)


def test_a_task_that_used_both_variants_ran_on_one_model():
    tasks, rows = world(PLAIN)
    rows.append(ledger_row(1, WIDE, session='s0'))
    for target in (PLAIN, WIDE):
        d = counterfactual.compare(tasks, rows, {}, MULT, [target])
        assert (d['mixed_tasks'], d['targets'][0]['base_tasks'], d['targets'][0]['target_tasks']) == (0, 0, 1)
        assert routing.quality_evidence(tasks, rows, {}, MULT, [target])['by_model'][target]['tasks'] == 1


def test_default_targets_name_each_model_once():
    tasks, rows = world(PLAIN, WIDE, 'claude-haiku-5-5')
    names = lambda mult, base=None: [b['target'] for b in counterfactual.compare(tasks, rows, {}, mult, base=base)['targets']]
    assert names(MULT) == ['claude-haiku-5-5', PLAIN]
    assert names({WIDE: 2.0, 'haiku': 0.5}) == ['claude-haiku-5-5', WIDE]  # the variant that has a price
    d = counterfactual.compare(tasks, rows, {}, MULT, base=PLAIN)
    assert names(MULT, PLAIN) == ['claude-haiku-5-5'] and d['skipped_name_overlaps_base'] == []  # the base itself, not an overlap


def test_counterfactual_command_accepts_the_1m_variant(tmp_path, capsys):
    assert main(['counterfactual', '--home', str(tmp_path), '--from', WIDE, '--to', WIDE]) == 3
    assert 'identifier' not in capsys.readouterr().err  # refused for having no outcomes, not for the name
    assert main(['counterfactual', '--home', str(tmp_path), '--strata', 'x[1m]']) == 3
    assert '--strata must be a plain identifier' in capsys.readouterr().err
