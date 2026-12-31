"""The class behind every "unknown read as 0" defect: in a ledger where NO call reported usage, no report may print 0 for
anything that depends on a counter. Every 0 any report prints must be named below, with the reason it is a fact."""
import json
import sqlite3
import time
from contextlib import closing

from test_measurement_integrity import DAY, Ledger

from tokenscope import dashboard_data, summary, webdash
from tokenscope.cli import main
from tokenscope.mcpserver import RUN, call_tool

# Path suffix -> why a 0 there is true although no call reported usage. List items are named by rule or key.
# Two more shapes are facts without a name here: the lower end of [0, null] ("at least 0"), and anything inside an object
# that says `calls: 0`, which describes no calls.
FACTS = {
    # counts of attempts, days, periods, tasks and tool results: none of these reads a usage counter
    'failed_calls': 'attempts by outcome', 'failed_calls_left_out': 'attempts by outcome',
    'other_attempts_left_out': 'attempts by outcome', 'other_attempts': 'attempts by outcome',
    'failed_attempts.rate_limited': 'attempts by error class', 'failed_attempts.server_error': 'attempts by error class',
    'timing.ok': 'timestamps', 'timing.invalid': 'timestamps', 'timing.not_streamed': 'timestamps',
    'timing.retried': 'timestamps', 'ttfc_s.n': 'timestamps', 'retried_ttfc_s.n': 'timestamps',
    'output_tokens_per_s.n': 'no call was streamed, so none was a candidate for a rate',
    'output_tokens_per_s.output_unknown': 'counts streamed calls only', 'output_tokens_per_s.too_short': 'timestamps',
    'baseline_days': 'days', 'days_scored': 'days', 'idle_days': 'days', 'uncovered_days': 'days', 'uncovered_days[]': 'days',
    'excluded_not_covered': 'periods', 'excluded_unknown': 'periods', 'periods_used': 'periods',
    'metrics_scored': 'how much could be scored', 'project_days.judged': 'how much could be judged', 'common_profiles': 'how much could be compared',
    'counts.ok': 'rules', 'compression_events': 'auxiliary calls', 'compression_experiments': 'stored experiments',
    'data_trust.undated_calls': 'rows by whether they have a usable start time; no usage counter',
    'model_resolved_from_state_db': 'calls', 'fingerprint_rows': 'calls', 'offset_s': 'a time',
    'calls_without_a_session': 'calls by whether they have a session id',
    'other_models': 'models by the names in the calls; no usage counter',
    'children': 'sessions in the tree', 'unjoined': 'tasks tied to no call', 'overlapping_tasks': 'tasks',
    'anomalies: outcomes.tasks_with_deleted_calls': 'tasks by what the ledgers noted when they deleted calls; no usage counter',
    'attribution_sessions.inferred': 'sessions by how their project is known', 'attribution_sessions.explicit': 'sessions',
    'attribution_sessions.unavailable': 'sessions',
    'bounded_results': 'tool results', 'cce_calls': 'tool results', 'cce_calls_mcp': 'tool results',
    'cce_calls_terminal': 'tool results', 'image_results': 'tool results that held an image',
    # subsets that sit beside the count of calls that did not report
    'known_calls': 'calls that reported usage: none did, and unknown_usage_calls says so',
    'cache_unreported_calls': 'of the calls that reported usage, those without cache counters',
    'not_a_bust.no_cache_read_before': 'pairs skipped for this reason; cache_fields_missing holds the others',
    'not_a_bust.below_threshold': 'pairs skipped for this reason; cache_fields_missing holds the others',
    'cachebust: pairs_from_reads_only': 'pairs that were judged, by reads alone; `busts_unknown` holds the pairs nobody could judge',
    # optimise: exclusion reasons and candidates that no task or session has
    'excluded.mixed_profile_or_model': 'tasks', 'excluded.no_project': 'tasks', 'excluded.partially_unknown_usage': 'tasks',
    'excluded.unjoined': 'tasks', 'verified.unjoined_tasks': 'tasks', 'verified.inferred_tasks': 'tasks',
    '[R07].observation.successful_calls_after_retries': 'event ids, not counters',
    '[R07].observed.successful_calls_after_retries': 'event ids, not counters',
    '[R07].sessions_affected': 'the finding lists no session', '[R10].sessions_affected': 'the finding lists no session',
    '[R16].sessions_affected': 'the finding lists no session',
    '[R16].impact.value': 'tasks that qualify, which needs reported usage; excluded.unknown_usage counts the others',
    '[R16].observation.strata': 'as above', '[R16].observed.strata': 'as above',
    '[R16].observation.strata_below_minimum': 'as above', '[R16].observed.strata_below_minimum': 'as above',
    '[R16].observation.joined_outcomes_in_strata': 'as above', '[R16].observed.joined_outcomes_in_strata': 'as above',
    'coverage.outcomes_joined': 'the dashboard and MCP never load the shared outcome store',
    # not this area's file: outcomes.report calls a task without usage unjoined and totals none as 0
    'profile: outcomes.joined': 'outcomes.py', 'profile: outcomes.joined_successes': 'outcomes.py',
    'profile: outcomes.total_weighted': 'outcomes.py',
}


def population(tmp_path):
    """16 days of answered calls without any usage (main and auxiliary, idle gaps, two profiles), failed attempts,
    tool results in state.db, outcomes tied to sessions, a route budget."""
    home, now = tmp_path / 'h', time.time()
    a, b = Ledger(home), Ledger(home, 'b')
    messages, sessions = [], []
    for day in range(16):
        for led, name in ((a, 'a'), (b, 'b')):
            sid, t = f'{name}{day}', now - day * DAY - 4000
            for i in range(3):
                led.ok(sid, t + i * 1200, None)
            led.fail(sid, t + 3700)
            led.rows.append(('post_auxiliary_call', dict(api_request_id=f'aux-{sid}', session_id=sid, started_at=t + 3800,
                                                         ended_at=t + 3801, provider='p', model='m', aux_task='title_generation')))
            if name == 'a':
                sessions.append((sid, 'm', '/w/proj', '/w/proj', None, t))
                for i in range(2):
                    call = json.dumps([dict(id=f'{sid}-{i}', function=dict(name='read_file', arguments='{"path": "x.py"}'))])
                    messages.append((sid, 'assistant', 'ok', None, call, None, t + i * 1200 + 1))
                    messages.append((sid, 'tool', 'word ' * 100, f'{sid}-{i}', None, 'read_file', t + i * 1200 + 2))
    a.write(), b.write()
    with closing(sqlite3.connect(home / 'state.db')) as db, db:
        db.execute('CREATE TABLE sessions (id, model, cwd, git_repo_root, parent_session_id, started_at)')
        db.executemany('INSERT INTO sessions VALUES (?,?,?,?,?,?)', sessions)
        db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id, role, content, tool_call_id, tool_calls, '
                   'tool_name, timestamp)')
        db.executemany('INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp) '
                       'VALUES (?,?,?,?,?,?,?)', messages)
    (home / 'tokenscope' / 'outcomes.jsonl').write_text(''.join(
        json.dumps(dict(id=f't{i}', session_id=f'a{i}', passed=bool(i % 2), recorded_at=now - 100)) + '\n' for i in range(6)),
        encoding='utf-8')
    (home / 'tokenscope' / 'limits.json').write_text(json.dumps({'routes': {'p': {'5h': 1000, 'week': 5000}}}), encoding='utf-8')
    return home, a.path, now


def reports(home, db, now, capsys):
    """{report name: parsed JSON} for every report of totals, counts and coverage."""
    out = {}

    def run(name, *args):
        main([str(x) for x in args])
        out[name] = json.loads(capsys.readouterr().out)

    for cmd in ('today', 'week', 'models', 'sessions', 'projects', 'tools', 'waste', 'windows', 'latency', 'optimise', 'profile'):
        run(cmd, cmd, '--home', home, '--json')
    run('trend', 'trend', '--home', home, '--days', 14, '--json')
    run('sessions --tree', 'sessions', '--home', home, '--tree', '--json')
    run('optimise --project', 'optimise', '--home', home, '--project', 'proj', '--json')
    run('profile --session', 'profile', '--home', home, '--session', 'a1', '--json')
    run('anomalies', 'anomalies', '--home', home, '--by-project', '--outcomes', home / 'tokenscope' / 'outcomes.jsonl', '--json')
    run('diagnose', '--db', db, 'diagnose', '--ttl-split')
    run('cachebust', '--db', db, 'cachebust', '--json')
    run('check', 'check', '--home', home, '--max-5h', 1000, '--max-day', 1000, '--max-week', 1000, '--max-context-pct', 50,
        '--max-rebuilds-per-day', 5, '--max-waste-per-day', 5, '--json')
    run('budgets', 'budgets', 'suggest', '--home', home, '--json')
    for name in RUN:
        out[f'mcp {name}'] = call_tool(home, name, {}, now)['structuredContent']
    for name in ('overview', 'models', 'sessions', 'trend', 'anomalies_report', 'tools', 'waste', 'optimise',
                 'recommendations', 'context', 'windows'):
        out[f'dashboard {name}'] = getattr(dashboard_data, name)(home, now=now)
    out['dashboard headline'] = webdash.headline(out['dashboard models'])
    digest = summary.digest_metrics(home, None, 7, now)
    out['digest'], out['digest diff'] = digest, summary.diff_metrics(digest, digest)
    return out


def zeros(value, path=''):
    if isinstance(value, dict):
        if value.get('calls') == 0:
            return
        for k, v in value.items():
            if str(k).endswith('_bounds') and v == [0, None]:
                continue
            yield from zeros(v, f'{path}.{k}' if path else str(k))
    elif isinstance(value, list):
        for v in value:
            name = str(v.get('rule') or v.get('primary') or '').split('-')[0] if isinstance(v, dict) else ''
            yield from zeros(v, f'{path}[{name}]')
    elif type(value) in (int, float) and value == 0:
        yield path


def allowed(name, path):
    full = f'{name}: {path}'
    return any(full.endswith(k) and (k.startswith('[') or ': ' in k or full[-len(k) - 1] in '. ') for k in FACTS)


def test_no_report_prints_zero_for_usage_nobody_reported(tmp_path, capsys):
    home, db, now = population(tmp_path)
    found = reports(home, db, now, capsys)
    bad = sorted({f'{name}: {path}' for name, doc in found.items() for path in zeros(doc) if not allowed(name, path)})
    assert not bad, '\n'.join(bad)


def test_the_population_reaches_the_reports(tmp_path, capsys):
    """Guard for the guard: an empty report would pass above."""
    home, db, now = population(tmp_path)
    found = reports(home, db, now, capsys)
    assert found['models']['calls'] == 7 * 2 * 5 and found['models']['weighted'] is None
    assert found['profile']['calls'] > 0 and found['profile']['failed_calls_left_out'] > 0
    assert found['optimise']['observed']['calls'] > 0 and found['optimise']['coverage']['outcomes']['joined'] > 0
    assert found['tools']['tool_results'] > 0 and found['check']['rules']
