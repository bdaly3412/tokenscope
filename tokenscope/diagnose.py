"""Read-side diagnostics over a ledger: weighted proxy, context growth, cache rebuilds. No ledger schema change."""

import hashlib
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .core import reader

DEFAULT_WEIGHTS = {'uncached': 1.0, 'cache_read': 0.1, 'cache_write': 1.25, 'output': 5.0}
THRESHOLDS = (150_000, 200_000, 300_000)
GAP_BUCKETS = (('<=5min', 300), ('5-60min', 3600), ('>1h', None))
LABEL = 'proxy, not billing'


def state_models(state_db):
    """session_id -> model from Hermes state.db, read-only. Fails soft to {}."""
    try:
        path = Path(state_db).resolve()
        if not path.exists():
            return {}
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            return {sid: model for sid, model in db.execute('SELECT id, model FROM sessions') if model}
    except (OSError, sqlite3.Error):
        return {}


def _multiplier(model, multipliers):
    return next((m for key, m in (multipliers or {}).items() if model and key in model), 1.0)


def weighted(row, weights, mult=1.0):
    n = lambda k: row[k] or 0
    read, write = n('cached_input_tokens'), n('cache_write_tokens')
    parts = {'uncached': max(n('input_tokens') - read - write, 0), 'cache_read': read,
             'cache_write': write, 'output': n('output_tokens')}
    return {k: v * weights[k] * mult for k, v in parts.items()}


def _bucket(gap):
    if gap is None:
        return 'unknown'
    return next(name for name, hi in GAP_BUCKETS if hi is None or gap <= hi)


def _sid(session_id):
    return hashlib.sha256(session_id.encode()).hexdigest()[:8]


def diagnose(db_path, state_db=None, weights=None, multipliers=None, cap=200_000, rebuild_min=30_000):
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    models = state_models(state_db) if state_db else {}
    with reader(db_path) as db:
        if db is None:
            return {'ledger': 'not_initialized'}
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM requests WHERE outcome = 'success' ORDER BY started_at")]
    resolved = 0
    for r in rows:
        if r['model'] is None and r['session_id'] in models:
            r['model'], resolved = models[r['session_id']], resolved + 1
    by_model, total = defaultdict(lambda: defaultdict(float)), defaultdict(float)
    for r in rows:
        name = r['model'] or 'unknown'
        for k, v in weighted(r, weights, _multiplier(r['model'], multipliers)).items():
            by_model[name][k] += v
            total[k] += v
        by_model[name]['raw_input_tokens'] += r['input_tokens'] or 0
        by_model[name]['raw_output_tokens'] += r['output_tokens'] or 0
    grand = sum(total.values()) or 1
    compressions = defaultdict(int)
    sessions = defaultdict(list)
    for r in rows:
        if r['kind'] == 'auxiliary' and r['aux_task'] == 'compression' and r['session_id']:
            compressions[r['session_id']] += 1
        elif r['kind'] == 'main' and r['session_id']:
            sessions[r['session_id']].append(r)
    report_sessions = []
    rebuilds = {name: {'calls': 0, 'write_tokens': 0} for name in [b[0] for b in GAP_BUCKETS] + ['unknown']}
    calls_over = dict.fromkeys(THRESHOLDS, 0)
    for sid, calls in sessions.items():
        ctx = [c['input_tokens'] or 0 for c in calls]
        peak = max(ctx)
        over = {t: sum(x > t for x in ctx) for t in THRESHOLDS}
        for t in THRESHOLDS:
            calls_over[t] += over[t]
        for a, b in zip(calls, calls[1:]):
            if (b['cache_write_tokens'] or 0) >= rebuild_min:
                gap = b['started_at'] - a['ended_at'] if a['ended_at'] and b['started_at'] else None
                bucket = rebuilds[_bucket(gap)]
                bucket['calls'] += 1
                bucket['write_tokens'] += b['cache_write_tokens']
        report_sessions.append({
            'session': _sid(sid), 'calls': len(calls), 'first_context': ctx[0], 'peak_context': peak,
            'growth_factor': round(peak / ctx[0], 2) if ctx[0] else None,
            **{f'calls_over_{t // 1000}k': n for t, n in over.items()},
            'compression_events': compressions[sid],
            'flag_no_compression_over_cap': peak > cap and not compressions[sid]})
    report_sessions.sort(key=lambda s: -s['peak_context'])
    return {
        'weighted_units': {'label': LABEL, 'weights': weights, 'model_multipliers': multipliers or {},
                           'total': round(sum(total.values())),
                           'share': {k: round(v / grand, 3) for k, v in total.items()},
                           'by_model': {m: {k: round(v) for k, v in d.items()} for m, d in by_model.items()}},
        'model_resolved_from_state_db': resolved,
        'context': {'cap': cap, 'sessions': len(report_sessions), 'compression_events': sum(compressions.values()),
                    'calls_over': {f'{t // 1000}k': n for t, n in calls_over.items()},
                    'flagged_sessions': sum(s['flag_no_compression_over_cap'] for s in report_sessions),
                    'top_sessions': report_sessions[:10]},
        'cache_rebuilds': {'min_write_tokens': rebuild_min, 'by_idle_gap': rebuilds},
    }
