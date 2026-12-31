"""Independent native history + external OTLP span overlaps (not TokenScope export)."""
import json
import re
import sqlite3
import time
from pathlib import Path

import pytest

from tokenscope import claudecode, codex, core, dashboard_data, opencode, otel, sdk, source_overlap
from tokenscope.cli import main
from test_claudecode import SID, T0, asst, write
from test_codex import meta, ctx, use as codex_use, write as write_codex
from test_opencode import assistant, write_default
from test_otel import kv, log_doc, request_event, span_doc


def native(tmp_path, agent):
    home = tmp_path / 'home'
    if agent == 'codex':
        cdir = tmp_path / 'codex'
        write_codex(cdir, [meta(), ctx(), codex_use(1, 'independent-response')])
        assert codex.ingest(cdir, home)['written'] == 1
    else:
        data = write_default(tmp_path, [assistant('msg_independent', 1)])
        assert opencode.ingest(data, home)['written'] == 1
    db = sdk.ledger_path(home, agent)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute('SELECT * FROM requests').fetchone())
    return home, db, row


def external_span(row, agent, *, span_id='1234567890abcdef', offset=0, **over):
    # Codex's native timestamp refers to usage-record time, not a request start.
    end = (row['ended_at'] or row['started_at']) + offset
    start = row['started_at'] + offset if row['ended_at'] else end - 1
    attrs = {
        'gen_ai__operation__name': 'chat', 'gen_ai__provider__name': row['provider'],
        'gen_ai__request__model': row['model'], 'gen_ai__conversation__id': row['session_id'],
        'gen_ai__usage__input_tokens': row['input_tokens'], 'gen_ai__usage__output_tokens': row['output_tokens'],
        'gen_ai__usage__cache_read__input_tokens': row['cached_input_tokens'],
        'gen_ai__usage__cache_write__input_tokens': row['cache_write_tokens'],
        'tokenscope__reasoning_tokens': row['reasoning_tokens'], **over,
    }
    return span_doc({'traceId': '0123456789abcdef0123456789abcdef', 'spanId': span_id,
                     'startTimeUnixNano': str(round(start * 1e9)), 'endTimeUnixNano': str(round(end * 1e9)),
                     'attributes': kv(**{k: v for k, v in attrs.items() if v is not None})}, service=agent)


def doctor(db, capsys, monkeypatch):
    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    assert main(['--db', str(db), 'doctor']) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize('agent', ['codex', 'opencode'])
def test_independent_source_overlap_is_reported_without_deleting_rows(tmp_path, agent, capsys, monkeypatch):
    home, db, row = native(tmp_path, agent)
    result = otel.ingest([external_span(row, agent)], home=home)
    assert result['written'] == 1  # independently observed overlap: native row plus external span
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM requests').fetchone()[0] == 2
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs'][agent + '/otlp'] == 1
    assert report['state'] == 'possible_overlap'
    assert row['session_id'] not in json.dumps(report)
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM requests').fetchone()[0] == 2


@pytest.mark.parametrize('agent', ['codex', 'opencode'])
def test_mismatched_context_or_counters_do_not_flag(tmp_path, agent, capsys, monkeypatch):
    home, db, row = native(tmp_path, agent)
    spans = [
        external_span(row, agent, span_id='1', gen_ai__conversation__id='other-session'),
        external_span(row, agent, span_id='2', gen_ai__usage__output_tokens=row['output_tokens'] + 1),
        external_span(row, agent, span_id='3', offset=60),
        external_span(row, agent, span_id='4', gen_ai__usage__input_tokens=None),
    ]
    assert otel.ingest(spans, home=home)['written'] == 4
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['state'] == 'none_detected'
    assert report['pairs'][agent + '/otlp'] == 0




@pytest.mark.parametrize('agent', ['codex', 'opencode'])
def test_two_matching_spans_count_one_native_candidate(tmp_path, agent, capsys, monkeypatch):
    home, db, row = native(tmp_path, agent)
    assert otel.ingest([external_span(row, agent), external_span(row, agent, span_id='separate-span')], home=home)['written'] == 2
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs'][agent + '/otlp'] == 1
    assert report['rows_sampled']['otlp'] == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM requests').fetchone()[0] == 3


def test_known_cache_conflict_not_matched(tmp_path, capsys, monkeypatch):
    home, db, row = native(tmp_path, 'codex')
    assert otel.ingest([external_span(row, 'codex', gen_ai__usage__cache_read__input_tokens=0)], home=home)['written'] == 1
    assert doctor(db, capsys, monkeypatch)['possible_source_overlap']['state'] == 'none_detected'


def test_bounded_sample_is_explicit(tmp_path, capsys, monkeypatch):
    home, db, row = native(tmp_path, 'codex')
    assert otel.ingest([external_span(row, 'codex', span_id='first', offset=60),
                        external_span(row, 'codex', span_id='second', offset=120)], home=home)['written'] == 2
    monkeypatch.setattr('tokenscope.source_overlap.ROW_LIMIT', 1)
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['truncated'] is True
    assert report['state'] == 'incomplete'
    assert report['pairs']['codex/otlp'] == 0
    assert report['limits_hit'] == [{'limit': 'rows_per_format', 'max': 1, 'skipped': 1, 'by_format': {'otlp': 1}}]
    assert any('in this ledger was incomplete: skipped 1 older rows (limit: 1 rows per format)' in w
               for w in doctor(db, capsys, monkeypatch)['warnings'])


def test_one_ledger_comparison_limit_says_what_was_not_compared(tmp_path, capsys, monkeypatch):
    home, db, row = native(tmp_path, 'codex')
    assert otel.ingest([external_span(row, 'codex')], home=home)['written'] == 1
    monkeypatch.setattr('tokenscope.source_overlap.COMPARISON_LIMIT', 0)
    report = doctor(db, capsys, monkeypatch)
    check = report['possible_source_overlap']
    assert check['state'] == 'incomplete' and check['limits_hit'] == [
        {'limit': 'comparisons', 'max': 0, 'skipped': 1, 'by_pair': {'codex/otlp': 1}}]
    assert any('rows that were not fully compared (limit: 0 comparisons)' in w for w in report['warnings'])


def test_missing_ledger_doctor_unchanged(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    assert main(['--db', str(tmp_path / 'missing.sqlite3'), 'doctor']) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['integrity'] == 'not_checked'
    assert 'possible_source_overlap' not in report



def record_other(home, agent, row, *, request_id='independent-provider-request', **over):
    event = dict(agent=agent, event_id='sdk-independent-event', request_id=request_id, outcome='success',
                 started_at=row['started_at'], ended_at=row['ended_at'] or row['started_at'],
                 **{k: row[k] for k in ('session_id', 'provider', 'model', 'input_tokens', 'output_tokens',
                                        'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')})
    event.update(over)
    return sdk.record(event, home)


@pytest.mark.parametrize('agent', ['codex', 'opencode'])
def test_native_and_independent_sdk_possible_overlap(tmp_path, agent, capsys, monkeypatch):
    home, db, row = native(tmp_path, agent)
    assert record_other(home, agent, row)
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs'][agent + '/other-id'] == 1
    assert report['state'] == 'possible_overlap'
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM requests').fetchone()[0] == 2


def test_generic_sdk_and_external_genai_span(tmp_path, capsys, monkeypatch):
    home, _, row = native(tmp_path, 'opencode')
    agent = 'independent-sdk-agent'
    assert record_other(home, agent, row)
    assert otel.ingest([external_span(row, agent)], home=home)['written'] == 1
    report = doctor(sdk.ledger_path(home, agent), capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs']['other-id/otlp'] == 1
    assert report['state'] == 'possible_overlap'


def test_claude_native_external_span_without_provider_id(tmp_path, capsys, monkeypatch):
    home = tmp_path / 'home'
    path = write(tmp_path, [asst(0, 'm1', 'fixture-req')])
    assert claudecode.ingest(path, home)['written'] == 1
    db = sdk.ledger_path(home, 'claude-code')
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute('SELECT * FROM requests').fetchone())
    assert otel.ingest([external_span(row, 'claude-code')], home=home)['written'] == 1
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs']['claude-code/otlp'] == 1
    assert report['state'] == 'possible_overlap'


def test_claude_shared_provider_request_keeps_one_row(tmp_path, capsys, monkeypatch):
    home = tmp_path / 'home'
    path = write(tmp_path, [asst(0, 'm1', 'fixture-req')])
    assert claudecode.ingest(path, home)['written'] == 1
    db = sdk.ledger_path(home, 'claude-code')
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute('SELECT * FROM requests').fetchone())
    assert not record_other(home, 'claude-code', row, request_id='fixture-req')
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM requests').fetchone()[0] == 1
    assert doctor(db, capsys, monkeypatch)['possible_source_overlap']['state'] == 'none_detected'


def test_other_id_is_not_asserted_to_be_sdk_or_matched_with_itself(tmp_path, capsys, monkeypatch):
    home, _, row = native(tmp_path, 'opencode')
    agent = 'arbitrary-agent'
    assert record_other(home, agent, row)
    assert record_other(home, agent, row, event_id='another-other-id')
    report = doctor(sdk.ledger_path(home, agent), capsys, monkeypatch)['possible_source_overlap']
    assert report['state'] == 'none_detected'
    assert all(v == 0 for v in report['pairs'].values())
    assert report['rows_sampled']['other-id'] == 2


def test_other_id_missing_end_and_mismatch_are_not_promoted(tmp_path, capsys, monkeypatch):
    home, db, row = native(tmp_path, 'opencode')
    assert record_other(home, 'opencode', row, ended_at=None)
    assert record_other(home, 'opencode', row, event_id='bad-output', output_tokens=row['output_tokens']+1)
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs']['opencode/other-id'] == 0
    assert report['uncomparable_rows']['other-id'] == 1




def test_other_id_ambiguous_same_end_different_start_is_not_flagged(tmp_path, capsys, monkeypatch):
    home, _, row = native(tmp_path, 'opencode')
    agent = 'independent-sdk-agent'
    assert record_other(home, agent, row)
    # Same counters and completion time can describe two distinct intervals.
    span = external_span(row, agent)
    span['resourceSpans'][0]['scopeSpans'][0]['spans'][0]['startTimeUnixNano'] = str(
        round((row['started_at'] - 20) * 1e9))
    assert otel.ingest([span], home=home)['written'] == 1
    report = doctor(sdk.ledger_path(home, agent), capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs']['other-id/otlp'] == 0
    assert report['state'] == 'none_detected'


# --- every writer, within one ledger and across ledgers (the table in docs/source-overlap.md) ------------------------

def rows_of(db):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute('SELECT * FROM requests ORDER BY event_id')]


def call(**over):
    """One synthetic request as every writer below would see it."""
    return {'session_id': 'shared-session', 'provider': 'anthropic', 'model': 'claude-x', 'input_tokens': 112,
            'output_tokens': 5, 'cached_input_tokens': 100, 'cache_write_tokens': 10, 'reasoning_tokens': None,
            'started_at': round(time.time()) - 600.0, 'ended_at': round(time.time()) - 598.0, **over}


def by_hermes(tmp_path, home, row, profile=None):
    db = (home / 'profiles' / profile if profile else home) / 'tokenscope' / 'ledger.sqlite3'
    usage = {'prompt_tokens': row['input_tokens'], 'output_tokens': row['output_tokens'],
             'cache_read_tokens': row['cached_input_tokens'], 'cache_write_tokens': row['cache_write_tokens']}
    assert core.record(db, 'post_api_request', {
        'api_request_id': 'hermes-logical-1', 'session_id': row['session_id'], 'provider': row['provider'],
        'model': row['model'], 'started_at': row['started_at'], 'ended_at': row['ended_at'], 'usage': usage})
    return db


def by_sdk(tmp_path, home, row, agent='sdk-bot', request_id=None, event_id='sdk-event'):
    assert record_other(home, agent, row, request_id=request_id, event_id=event_id)
    return sdk.ledger_path(home, agent)


def by_span(tmp_path, home, row, agent='otel-bot', span_id='1234567890abcdef'):
    assert otel.ingest([external_span(row, agent, span_id=span_id)], home=home)['written'] == 1
    return sdk.ledger_path(home, agent)


def by_log(tmp_path, home, row, agent=None, request_id='fixture-req'):
    """A Claude Code api_request log event of the same request; its input_tokens excludes cache reads and writes."""
    when = row['ended_at'] or row['started_at'] + 1
    record = request_event(
        session__id=row['session_id'], model=row['model'], request_id=request_id, output_tokens=row['output_tokens'],
        input_tokens=row['input_tokens'] - row['cached_input_tokens'] - row['cache_write_tokens'],
        cache_read_tokens=row['cached_input_tokens'], cache_creation_tokens=row['cache_write_tokens'],
        duration_ms=round((when - row['started_at']) * 1000))
    record['timeUnixNano'] = str(round(when * 1e9))
    assert otel.ingest([log_doc(record)], agent, home)['written'] == 1
    return sdk.ledger_path(home, agent or 'claude-code')


def native_claude(tmp_path):
    home = tmp_path / 'home'
    assert claudecode.ingest(write(tmp_path, [asst(0, 'm1', 'fixture-req')]), home)['written'] == 1
    db = sdk.ledger_path(home, 'claude-code')
    return home, db, rows_of(db)[0]


def cross(db, capsys, monkeypatch):
    return doctor(db, capsys, monkeypatch)['possible_cross_ledger_overlap']


def found(report):
    return {k: v for k, v in report['pairs'].items() if v}


FIRST = {'hermes': by_hermes, 'other-id': by_sdk, 'otlp': by_span}
SECOND = {
    'other-id': lambda t, h, r: by_sdk(t, h, r, agent='second-bot'),
    'otlp-span': lambda t, h, r: by_span(t, h, r, agent='second-otel'),
    'otlp-log': lambda t, h, r: by_log(t, h, r, agent='second-logs'),
    'hermes': lambda t, h, r: by_hermes(t, h, r, profile='copy'),
}
NATIVE = {'claude-code': native_claude, 'codex': lambda t: native(t, 'codex'),
          'opencode': lambda t: native(t, 'opencode')}


@pytest.mark.parametrize(('first', 'second'), [
    (first, second) for first in ('hermes', 'claude-code', 'codex', 'opencode', 'other-id', 'otlp')
    for second in ('other-id', 'otlp-span', 'otlp-log')
    if second != 'otlp-log' or first in ('hermes', 'claude-code', 'other-id', 'otlp')  # its provider is always Anthropic
] + [('hermes', 'hermes')])
def test_cross_ledger_possible_overlap_is_reported(tmp_path, first, second, capsys, monkeypatch):
    if first in NATIVE:
        home, db, row = NATIVE[first](tmp_path)
    else:
        home, row = tmp_path / 'home', call()
        db = FIRST[first](tmp_path, home, row)
    other = SECOND[second](tmp_path, home, row)
    assert db != other
    before = rows_of(db), rows_of(other)
    family = 'otlp' if second.startswith('otlp') else second
    pair = '/'.join(sorted((first, family), key=source_overlap.FAMILIES.index))
    report = cross(db, capsys, monkeypatch)
    assert found(report) == {pair: 1}
    assert report['state'] == 'possible_overlap' and report['ledgers_checked'] == 2
    assert row['session_id'] not in json.dumps(report) and 'second-' not in json.dumps(report)
    assert (rows_of(db), rows_of(other)) == before


def test_cross_ledger_warning_and_the_one_ledger_check_stays_quiet(tmp_path, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    assert not doctor(db, capsys, monkeypatch)['warnings']
    by_sdk(tmp_path, home, row)
    report = doctor(db, capsys, monkeypatch)
    assert report['possible_source_overlap']['state'] == 'none_detected'
    assert any('more than one ledger' in w for w in report['warnings'])
    (sdk.ledger_path(home, 'sdk-bot').parent / 'exclude').touch()  # left out of reports, so not counted twice
    assert cross(db, capsys, monkeypatch)['state'] == 'none_detected'


def test_cross_ledger_shared_provider_request_id_needs_no_session_or_time(tmp_path, capsys, monkeypatch):
    home, db, row = native_claude(tmp_path)
    by_sdk(tmp_path, home, dict(row, session_id=None, started_at=row['started_at'] + 300), request_id='fixture-req')
    assert found(cross(db, capsys, monkeypatch)) == {'claude-code/other-id': 1}
    assert len(rows_of(db)) == 1 and len(rows_of(sdk.ledger_path(home, 'sdk-bot'))) == 1  # reported, never removed


@pytest.mark.parametrize('change', [{'model': 'another-model'}, {'output_tokens': 6}, {'cached_input_tokens': 0}])
def test_cross_ledger_contradicting_rows_are_not_flagged_even_with_one_request_id(tmp_path, change, capsys, monkeypatch):
    home, db, row = native_claude(tmp_path)
    by_sdk(tmp_path, home, dict(row, **change), request_id='fixture-req')
    assert cross(db, capsys, monkeypatch)['state'] == 'none_detected'


@pytest.mark.parametrize('change', [{'session_id': 'other-session'}, {'started_at': -20}, {'ended_at': 60}])
def test_cross_ledger_unrelated_calls_are_not_flagged(tmp_path, change, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    by_sdk(tmp_path, home, dict(row, **{k: row[k] + v if type(v) is int else v for k, v in change.items()}))
    assert cross(db, capsys, monkeypatch)['state'] == 'none_detected'


def test_cross_ledger_missing_metadata_is_uncomparable(tmp_path, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    by_sdk(tmp_path, home, dict(row, session_id=None))
    report = cross(db, capsys, monkeypatch)
    assert report['state'] == 'none_detected' and report['uncomparable_rows'] == 1


@pytest.mark.parametrize(('limit', 'value', 'hit'), [
    ('LEDGER_LIMIT', 1, {'limit': 'ledgers', 'max': 1, 'skipped': 1}),
    ('CROSS_ROW_LIMIT', 2, {'limit': 'rows', 'max': 2, 'skipped': 1, 'ledgers_cut': 1}),
    ('COMPARISON_LIMIT', 0, {'limit': 'comparisons', 'max': 0, 'skipped': 3}),
])
def test_cross_ledger_bounds_are_explicit(tmp_path, limit, value, hit, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    by_sdk(tmp_path, home, row)
    assert record_other(home, 'sdk-bot', row, event_id='second-event', request_id=None)
    monkeypatch.setattr('tokenscope.source_overlap.' + limit, value)
    out = doctor(db, capsys, monkeypatch)
    report = out['possible_cross_ledger_overlap']
    assert report['truncated'] is True and report['limits_hit'] == [hit]
    assert report['state'] == ('possible_overlap' if limit == 'CROSS_ROW_LIMIT' else 'incomplete')
    assert any(w.startswith('the overlap check across ledgers was incomplete: skipped') for w in out['warnings'])


def test_small_ledgers_are_read_whole_and_leave_the_rest_to_large_ones(monkeypatch):
    monkeypatch.setattr('tokenscope.source_overlap.CROSS_ROW_LIMIT', 100)
    assert source_overlap._shares([500, 10, 500]) == [45, 10, 45]
    assert source_overlap._shares([10, 20]) == [10, 20]
    assert source_overlap._shares([]) == []


def test_cross_ledger_unreadable_ledger_and_loose_file(tmp_path, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    broken = sdk.ledger_path(home, 'broken')
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b'not a database' * 100)
    report = cross(db, capsys, monkeypatch)
    assert report['state'] == 'incomplete' and report['unreadable_ledgers'] == 1
    loose = tmp_path / 'loose.sqlite3'
    loose.write_bytes(db.read_bytes())
    assert source_overlap.cross_ledger_overlap(loose)['state'] == 'not_checked'


@pytest.mark.parametrize('where', ['tokenscope', 'profiles/work/tokenscope', 'tokenscope/agents/bot/tokenscope'])
def test_home_is_found_from_each_ledger_location(tmp_path, where):
    assert source_overlap.home_of(tmp_path / where / 'ledger.sqlite3') == tmp_path


def test_claude_native_and_sdk_without_provider_id_in_one_ledger(tmp_path, capsys, monkeypatch):
    home, db, row = native_claude(tmp_path)
    by_sdk(tmp_path, home, row, agent='claude-code')
    assert len(rows_of(db)) == 2
    assert doctor(db, capsys, monkeypatch)['possible_source_overlap']['pairs']['claude-code/other-id'] == 1


@pytest.mark.parametrize('second', ['span', 'log'])
def test_two_otlp_records_of_one_request_in_one_ledger(tmp_path, second, capsys, monkeypatch):
    home, row = tmp_path / 'home', call()
    db = by_span(tmp_path, home, row, agent='claude-code')
    if second == 'span':
        by_span(tmp_path, home, row, agent='claude-code', span_id='second-instrumentation')
    else:
        by_log(tmp_path, home, row)
    assert len(rows_of(db)) == 2
    report = doctor(db, capsys, monkeypatch)['possible_source_overlap']
    assert report['pairs']['otlp/otlp'] == 1 and report['state'] == 'possible_overlap'


@pytest.mark.parametrize('order', [('transcript', 'log'), ('log', 'transcript'), ('log', 'sdk'), ('sdk', 'log')])
def test_shared_provider_request_id_in_one_ledger_keeps_one_row(tmp_path, order, capsys, monkeypatch):
    home = tmp_path / 'home'
    row = call(session_id=SID, started_at=T0, ended_at=T0 + 1, model='claude-sonnet-4-6')
    write_as = {
        'transcript': lambda: claudecode.ingest(write(tmp_path, [asst(0, 'm1', 'fixture-req')]), home),
        'log': lambda: otel.ingest([log_doc(request_event(request_id='fixture-req'))], home=home),
        'sdk': lambda: record_other(home, 'claude-code', row, request_id='fixture-req'),
    }
    for name in order:
        write_as[name]()
    db = sdk.ledger_path(home, 'claude-code')
    assert len(rows_of(db)) == 1
    assert doctor(db, capsys, monkeypatch)['possible_source_overlap']['state'] == 'none_detected'


def test_clients_with_their_own_history_are_not_flagged_against_each_other(tmp_path, capsys, monkeypatch):
    """Hermes, Claude Code, Codex and OpenCode each record only the calls their own process made."""
    home = tmp_path / 'home'
    hermes = by_hermes(tmp_path, home, call())
    native_claude(tmp_path)
    for agent in ('codex', 'opencode'):
        native(tmp_path, agent)
    report = cross(hermes, capsys, monkeypatch)
    assert report['state'] == 'none_detected' and report['ledgers_checked'] == 4
    assert all(len(rows_of(sdk.ledger_path(home, a))) == 1 for a in ('claude-code', 'codex', 'opencode'))


def test_every_writer_is_covered():
    """A new module that writes usage, or a new event id prefix, needs a family here and a row in the table."""
    package = Path(source_overlap.__file__).parent
    text = {p.name: p.read_text(encoding='utf-8') for p in package.glob('*.py')}
    writers = {name for name, body in text.items() if re.search(r'sdk\.record|\brecord_many\(', body)}
    assert writers == {'claudecode.py', 'cli.py', 'codex.py', 'opencode.py', 'otel.py', 'sdk.py'}
    prefixes = {m for body in text.values() for m in re.findall(r"""'([a-z]{2,10}-)(?:\{digest\}| ?' ?\+ ?hashlib)""", body)}
    assert prefixes - {'rq-'} == set(source_overlap.SOURCES.values())  # rq- hashes a request id, it is not an event id
    assert set(source_overlap.SOURCES) < set(source_overlap.FAMILIES)


@pytest.mark.docs
def test_overlap_table_lists_every_pair_and_real_tests():
    doc = (Path(__file__).parents[1] / 'docs' / 'source-overlap.md').read_text(encoding='utf-8')
    rows = [[c.strip() for c in line.strip('|').split('|')] for line in doc.split('## Pairs')[1].splitlines() if line.startswith('| `')]
    assert {r[0].strip('`') for r in rows} == {a + '/' + b for a, b in source_overlap.CROSS_PAIRS}
    here = Path(__file__).read_text(encoding='utf-8')
    for row in rows:
        tests = re.findall(r'`(test_\w+)`', row[-1])
        assert tests and all(f'def {t}(' in here for t in tests), row[0]


@pytest.mark.parametrize('agent', ['claude-code', 'codex', 'opencode'])
def test_re_reading_a_native_history_adds_nothing(tmp_path, agent):
    home, db, _ = NATIVE[agent](tmp_path)
    if agent == 'claude-code':
        assert claudecode.ingest(tmp_path / 'projects', home)['written'] == 0
    elif agent == 'codex':
        assert codex.ingest(tmp_path / 'codex', home, full=True)['written'] == 0
    else:
        assert opencode.ingest(tmp_path / 'data', home)['written'] == 0
    assert len(rows_of(db)) == 1
    assert source_overlap.cross_ledger_overlap(db)['ledgers_checked'] == 1


def test_a_replayed_hermes_hook_adds_nothing(tmp_path):
    home, row = tmp_path / 'home', call()
    db = by_hermes(tmp_path, home, row)
    with pytest.raises(AssertionError):  # core.record returns False: the replay has the same event id
        by_hermes(tmp_path, home, row)
    assert len(rows_of(db)) == 1


FOUR = ('cc-', 'cx-', 'oc-', 'otlp-')


def health_of(home, capsys):
    assert main(['health', '--home', str(home), '--json']) == 0
    return json.loads(capsys.readouterr().out)['possible_duplicates']


def copies(home, placed):
    """One request recorded once for each (ledger, event id prefix)."""
    row = call()
    for i, (agent, prefix) in enumerate(placed):
        assert record_other(home, agent, row, event_id=f'{prefix}{i}', request_id=None)


@pytest.mark.parametrize('layout', ['one ledger', 'across'])
@pytest.mark.parametrize('prefixes', [('cx-', 'otlp-'), ('cx-', 'oc-', 'otlp-'), FOUR], ids=['two', 'three', 'four'])
def test_health_counts_each_possibly_duplicated_row_once(tmp_path, layout, prefixes, capsys):
    """In one ledger native formats are only compared with OTLP, so their pairs are fewer than their rows (#198)."""
    copies(tmp_path, [('bot' if layout == 'one ledger' else f'bot{i}', p) for i, p in enumerate(prefixes)])
    assert health_of(tmp_path, capsys) == {'state': 'possible_overlap', 'rows': len(prefixes)}
    assert main(['health', '--home', str(tmp_path)]) == 0
    assert f'({len(prefixes)} rows each match at least one other row)' in capsys.readouterr().out


def test_one_agent_selected_counts_only_its_matched_rows(tmp_path, capsys):
    """The other row of a match may be in any ledger, but only the selected agent's rows are its number."""
    copies(tmp_path, [('bot', 'cx-'), ('second', 'cc-')])
    assert record_other(tmp_path, 'alone', call(input_tokens=500), event_id='cx-alone', request_id=None)
    for name, expected in (('bot', {'state': 'possible_overlap', 'rows': 1}), ('alone', {'state': 'none_detected', 'rows': 0})):
        assert main(['health', '--home', str(tmp_path), '--profile', 'agent:' + name, '--json']) == 0
        assert json.loads(capsys.readouterr().out)['possible_duplicates'] == expected
        shown = dict(dashboard_data.data_health(tmp_path, ['agent:' + name], 30)['sections'])['Possible double counting']
        assert ('(1 row matches' in shown[0]) == (expected['rows'] == 1), shown
    assert main(['health', '--home', str(tmp_path), '--profile', 'agent:bot']) == 0
    assert '(1 row matches at least one other row)' in capsys.readouterr().out
    assert health_of(tmp_path, capsys)['rows'] == 2


def test_a_row_matched_in_its_ledger_and_across_counts_once(tmp_path, capsys, monkeypatch):
    copies(tmp_path, [('bot', 'cx-'), ('bot', 'otlp-'), ('second', 'cc-')])
    assert health_of(tmp_path, capsys)['rows'] == 3
    report = doctor(sdk.ledger_path(tmp_path, 'bot'), capsys, monkeypatch)
    assert report['possible_source_overlap']['matched_rows'] == 2
    assert report['possible_cross_ledger_overlap']['matched_rows'] == 3


@pytest.mark.parametrize(('prefixes', 'rows', 'pairs'), [
    (('cx-', 'otlp-', 'otlp-', 'otlp-'), 4, {'codex/otlp': 1, 'otlp/otlp': 2}),
    (('cx-', 'cx-', 'cx-', 'otlp-'), 4, {'codex/otlp': 3}),
    (('otlp-', 'otlp-', 'otlp-'), 3, {'otlp/otlp': 2}),
    (('cx-', 'sdk-', 'sdk-', 'sdk-'), 4, {'codex/other-id': 1}),
    (('cx-', 'oc-'), 0, {}),  # two native formats in one ledger are not compared
])
def test_matched_rows_include_every_partner(tmp_path, prefixes, rows, pairs, capsys, monkeypatch):
    copies(tmp_path, [('bot', p) for p in prefixes])
    check = doctor(sdk.ledger_path(tmp_path, 'bot'), capsys, monkeypatch)['possible_source_overlap']
    assert check['matched_rows'] == rows and found(check) == pairs


def test_partners_looked_for_later_stay_inside_the_comparison_limit(tmp_path, capsys, monkeypatch):
    copies(tmp_path, [('bot', p) for p in ('cx-', 'sdk-', 'sdk-', 'sdk-')])  # other-id rows are not paired with each other
    monkeypatch.setattr('tokenscope.source_overlap.COMPARISON_LIMIT', 1)  # enough for the pair, not for every partner
    check = doctor(sdk.ledger_path(tmp_path, 'bot'), capsys, monkeypatch)['possible_source_overlap']
    assert found(check) == {'codex/other-id': 1}
    assert check['matched_rows'] == 2 and check['state'] == 'possible_overlap'
    assert check['limits_hit'] == [{'limit': 'comparisons', 'max': 1, 'skipped': 2, 'by_pair': {'codex/other-id': 2}}]
