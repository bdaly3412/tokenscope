"""Independent native history + external OTLP span overlaps (not TokenScope export)."""
import json
import sqlite3

import pytest

from tokenscope import codex, opencode, otel, sdk
from tokenscope.cli import main
from test_codex import meta, ctx, use as codex_use, write as write_codex
from test_opencode import assistant, write_default
from test_otel import kv, span_doc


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


def test_missing_ledger_doctor_unchanged(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr('tokenscope.cli._shim_problem', lambda: None)
    assert main(['--db', str(tmp_path / 'missing.sqlite3'), 'doctor']) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['integrity'] == 'not_checked'
    assert 'possible_source_overlap' not in report
