import json
import sys

import pytest

from tokenscope import outcomes
from tokenscope.cli import main
from tokenscope.core import record
from tokenscope.diagnose import DEFAULT_WEIGHTS

NOW = 1_800_000_000.0
U = 1000 * DEFAULT_WEIGHTS['output']


def call(db, n, sid, model, start=NOW, out=1000, usage_known=True):
    usage = {'input_tokens': 0, 'cache_read_tokens': 0, 'cache_write_tokens': 0, 'output_tokens': out, 'prompt_tokens': 0}
    if not usage_known:
        usage = {}
    assert record(db, 'post_api_request', {'api_request_id': f'r{n}', 'session_id': sid, 'started_at': start,
                                           'ended_at': start + 1, 'usage': usage, 'provider': 'p', 'model': model})


@pytest.fixture
def home(tmp_path):
    h = tmp_path / 'hermes'
    db = h / 'tokenscope' / 'ledger.sqlite3'
    call(db, 1, 's1', 'big', NOW + 10)
    call(db, 2, 's2', 'small', NOW + 20)
    call(db, 3, 's3', 'big', NOW + 30)
    call(db, 4, 's3', 'small', NOW + 31)  # s3: 50/50 -> mixed
    call(db, 5, 's4', 'small', NOW + 40, usage_known=False)  # unknown usage only
    return h


def out_file(home):
    return home / 'tokenscope' / 'outcomes.jsonl'


def rec(capsys, home, *args):
    code = main(['outcome', 'record', '--home', str(home), *args])
    return code, capsys.readouterr().err


def report(capsys, *args):
    code = main(['outcomes', '--json', *map(str, args)])
    cap = capsys.readouterr()
    return code, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def write_results(tmp_path, rows):
    f = tmp_path / 'r.jsonl'
    f.write_text('\n'.join(json.dumps(o) for o in rows))
    return f


def test_record_happy_path_and_store_read(home, capsys):
    assert rec(capsys, home, '--id', 't1', '--passed', '--session', 's1', '--score', '0.5', '--kind', 'review',
               '--label', 'repo=x')[0] == 0
    assert rec(capsys, home, '--id', 't2', '--failed', '--session', 's2')[0] == 0
    line = json.loads(out_file(home).read_text().splitlines()[0])
    assert {k: line[k] for k in ('id', 'passed', 'session_id', 'score', 'kind', 'labels')} == dict(
        id='t1', passed=True, session_id='s1', score=0.5, kind='review', labels={'repo': 'x'})
    assert line['recorded_at'].endswith('Z')
    code, d, _ = report(capsys, '--home', home)
    assert code == 0 and d['tasks'] == 2 and d['passed'] == 1 and d['joined'] == 2
    assert d['scored_tasks'] == 1 and d['weighted_per_quality_point'] == round(U / 0.5, 2)


@pytest.mark.parametrize('args', [
    ['--id', 'a b', '--passed'], ['--id', 'x', '--passed', '--score', '1.5'], ['--id', 'x', '--passed', '--score', 'nan'],
    ['--id', 'x', '--passed', '--score', 'abc'], ['--id', 'x', '--passed', '--kind', 'vibes'],
    ['--id', 'x', '--passed', '--label', 'novalue'], ['--id', 'x', '--passed', '--label', 'k=two words'],
    ['--id', 'x', '--passed', '--label', 'bad key=v'], ['--id', 'x', '--passed', '--start', '1'],
    ['--id', 'x', '--passed', '--start', '5', '--end', '1'], ['--id', 'x', '--passed', '--start', 'zz', '--end', '1'],
    ['--id', 'x', '--passed', '--session', 's', '--start', '1', '--end', '2'],
    ['--id', 'x', '--passed'] + [a for i in range(17) for a in ('--label', f'k{i}=v')]])
def test_record_validation_errors_exit_3(home, capsys, args):
    code, err = rec(capsys, home, *args)
    assert code == 3 and err.startswith('tokenscope outcome:')
    assert not out_file(home).exists()


def test_record_duplicate_and_replace(home, capsys):
    assert rec(capsys, home, '--id', 'd', '--passed')[0] == 0
    assert rec(capsys, home, '--id', 'e', '--passed')[0] == 0
    code, err = rec(capsys, home, '--id', 'd', '--failed')
    assert code == 2 and '--replace' in err
    assert rec(capsys, home, '--id', 'd', '--failed', '--replace')[0] == 0
    rows = [json.loads(x) for x in out_file(home).read_text().splitlines()]
    assert [(r['id'], r['passed']) for r in rows] == [('e', True), ('d', False)]


def test_outcomes_without_store_or_empty_exits_3(home, capsys):
    code, _, err = report(capsys, '--home', home)
    assert code == 3 and 'no outcome store' in err
    out_file(home).write_text('')
    assert report(capsys, '--home', home)[0] == 3


def test_since_filters_store_by_recorded_at(home, capsys):
    out_file(home).write_text('\n'.join(json.dumps(o) for o in [
        {'id': 'old', 'passed': True, 'session_id': 's1', 'recorded_at': '2000-01-01T00:00:00Z'},
        {'id': 'new', 'passed': True, 'session_id': 's2', 'recorded_at': '2999-01-01T00:00:00Z'}]))
    assert report(capsys, '--home', home)[1]['tasks'] == 2
    assert report(capsys, '--home', home, '--since', '7')[1]['tasks'] == 1
    assert report(capsys, '--home', home, '--since', '7', '--results', out_file(home))[0] == 3


def run_cmd(home, code_text, *extra):
    return main(['outcome', 'run', '--home', str(home), *extra, '--', sys.executable, '-c', code_text])


def test_run_passthrough_and_records(home):
    assert run_cmd(home, 'pass', '--id', 'ok') == 0
    assert run_cmd(home, 'import sys; sys.exit(7)', '--id', 'bad') == 7
    assert run_cmd(home, 'print(1)', '--label', 'a=b') == 0
    rows = {r['id']: r for r in map(json.loads, out_file(home).read_text().splitlines())}
    assert rows['ok']['passed'] is True and rows['bad']['passed'] is False
    assert rows['ok']['kind'] == 'exit' and rows['ok']['started_at'] <= rows['ok']['ended_at']
    auto = [r for i, r in rows.items() if i.startswith('run-')]
    assert len(auto) == 1 and auto[0]['labels'] == {'a': 'b'}


def test_run_missing_command_is_127_and_failed(home):
    assert main(['outcome', 'run', '--home', str(home), '--id', 'nf', '--', 'no-such-binary-tokenscope']) == 127
    assert json.loads(out_file(home).read_text())['passed'] is False
    assert run_cmd(home, 'pass', '--kind', 'bogus') == 3  # validated before anything runs


def test_scores_jsonl_and_promptfoo(home, tmp_path, capsys):
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'score': 0.75, 'kind': 'eval', 'labels': {'k': 'v'}}])
    assert outcomes.parse_jsonl(f.read_text())[0]['score'] == 0.75
    for bad in ({'score': 2}, {'score': True}, {'score': 'x'}, {'kind': 'z'}, {'labels': {'k': 'a b'}}, {'labels': []}):
        g = write_results(tmp_path, [dict(id='a', passed=True, **bad)])
        code, _, err = report(capsys, '--results', g, '--home', home)
        assert code == 3 and 'line 1' in err
    pf = tmp_path / 'p.json'
    pf.write_text(json.dumps({'results': [
        {'success': True, 'score': 0.5, 'metadata': {'hermes_session_id': 's1'}},
        {'success': True, 'score': 3.0, 'metadata': {'hermes_session_id': 's2'}},
        {'success': False, 'metadata': {'hermes_session_id': 's3'}}]}))
    code, d, _ = report(capsys, '--results', pf, '--home', home)
    assert code == 0 and d['score_out_of_range'] == 1 and d['scored_tasks'] == 1


def test_quality_point_metric_and_undefined(home, tmp_path, capsys):
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1', 'score': 0.5},
                                 {'id': 'b', 'passed': False, 'session_id': 's2', 'score': 0.25},
                                 {'id': 'c', 'passed': True, 'session_id': 's3'}])  # unscored: out of the numerator too
    d = report(capsys, '--results', f, '--home', home)[1]
    assert d['scored_tasks'] == 2 and d['weighted_per_quality_point'] == round(2 * U / 0.75, 2)
    assert d['weighted_per_quality_point_ci95'] is not None
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1'}])
    d = report(capsys, '--results', f, '--home', home)[1]
    assert d['weighted_per_quality_point'] is None and d['weighted_per_quality_point_text'] == 'undefined: no scored tasks'
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1', 'score': 0}])
    d = report(capsys, '--results', f, '--home', home)[1]
    assert d['weighted_per_quality_point'] is None and d['weighted_per_quality_point_text'] == 'undefined: scores sum to 0'


def test_small_sample_flag_and_warning(home, tmp_path, capsys):
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1'}])
    assert report(capsys, '--results', f, '--home', home)[1]['small_sample'] is True and outcomes.MIN_RELIABLE_N == 30
    main(['outcomes', '--results', str(f), '--home', str(home)])
    assert 'WARNING small sample' in capsys.readouterr().out
    big = [dict(id=f'k{i}', passed=True, session_id='s1') for i in range(30)]
    assert report(capsys, '--results', write_results(tmp_path, big), '--home', home)[1]['small_sample'] is False


def groups(d):
    return {g['group']: g for g in d['group_by']['groups']}


def test_group_by_model_mixed_unjoined_and_unknown(home, tmp_path, capsys):
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1'},
                                 {'id': 'b', 'passed': False, 'session_id': 's2'},
                                 {'id': 'c', 'passed': True, 'session_id': 's3'},
                                 {'id': 'u', 'passed': True, 'session_id': 's4'},  # usage unknown
                                 {'id': 'n', 'passed': True}])
    g = groups(report(capsys, '--results', f, '--home', home, '--group-by', 'model')[1])
    assert set(g) == {'big', 'small', 'mixed', 'unjoined'}
    assert g['big']['weighted_per_success'] == U and g['big']['joined_successes'] == 1
    assert g['small']['joined_successes'] == 0 and g['small']['weighted_per_success'] is None  # undefined, not 0
    assert g['mixed']['tasks'] == 1 and g['mixed']['joined'] == 1
    assert g['unjoined']['tasks'] == 2 and g['unjoined']['joined'] == 0 and g['unjoined']['weighted_per_success'] is None
    assert report(capsys, '--results', f, '--home', home, '--group-by', 'model')[1]['group_by']['mixed_share_threshold'] == 0.8
    main(['outcomes', '--results', str(f), '--home', str(home), '--group-by', 'model'])
    out = capsys.readouterr().out
    assert 'grouped by model' in out and '  big: tasks 1' in out and '  unjoined: tasks 2' in out
    print(out)


def test_group_by_profile_kind_label(home, tmp_path, capsys):
    f = write_results(tmp_path, [{'id': 'a', 'passed': True, 'session_id': 's1', 'kind': 'review', 'labels': {'team': 'x'}},
                                 {'id': 'b', 'passed': True, 'session_id': 's2', 'labels': {'team': 'y'}},
                                 {'id': 'c', 'passed': False, 'session_id': 's3', 'kind': 'review'}])
    g = groups(report(capsys, '--results', f, '--home', home, '--group-by', 'profile')[1])
    assert len(g) == 1 and 'mixed' not in g
    g = groups(report(capsys, '--results', f, '--home', home, '--group-by', 'kind')[1])
    assert set(g) == {'review', 'unspecified'} and g['review']['tasks'] == 2 and g['review']['pass_rate'] == 0.5
    g = groups(report(capsys, '--results', f, '--home', home, '--group-by', 'label:team')[1])
    assert set(g) == {'x', 'y', '(none)'}
    with pytest.raises(SystemExit):
        main(['outcomes', '--results', str(f), '--home', str(home), '--group-by', 'label:a b'])
