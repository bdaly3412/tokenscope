"""`tokenscope check`: budget gate for CI/cron. Read-only; weighted units are a proxy, not billing."""

import json
import math
import sys
import time
from pathlib import Path

from . import attrib, sources, summary
from .diagnose import DEFAULT_WEIGHTS, LABEL

CONTEXT_MAX_AGE_H = 24

OK, BREACH, CONFIG, UNKNOWN_STRICT = 0, 1, 3, 4  # 2 stays argparse's usage error
SPANS = {'5h': 5 * 3600, 'day': 86400, 'week': 7 * 86400}
ROUTE_KEYS = {f'max_weighted_{k}' for k in SPANS}
KEYS = ROUTE_KEYS | {'max_context_pct', 'max_cache_rebuilds_per_day', 'max_waste_tokens_per_day'}
REBUILD_MIN = 30_000
FLAGS = {'max_5h': 'max_weighted_5h', 'max_day': 'max_weighted_day', 'max_week': 'max_weighted_week',
         'max_context_pct': 'max_context_pct', 'max_rebuilds_per_day': 'max_cache_rebuilds_per_day',
         'max_waste_per_day': 'max_waste_tokens_per_day'}


class ConfigError(ValueError):
    pass


def _num(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ConfigError(f'{name}: expected a finite number >= 0')
    return value


def load_budgets(home):
    """<home>/tokenscope/budgets.json (read-only): {max_weighted_5h|day|week, max_context_pct, max_cache_rebuilds_per_day,
    max_waste_tokens_per_day, routes: {route: {max_weighted_5h|day|week}}}. Missing file => {}; invalid => ConfigError."""
    path = Path(home) / 'tokenscope' / 'budgets.json'
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path}: unreadable ({type(e).__name__})') from None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ConfigError(f'{path}: invalid JSON ({e})') from None
    if not isinstance(data, dict):
        raise ConfigError(f'{path}: expected a JSON object')
    unknown = sorted(set(data) - KEYS - {'routes'})
    if unknown:
        raise ConfigError(f'{path}: unknown keys {unknown}')
    out = {k: _num(data[k], k) for k in KEYS & set(data)}
    routes = data.get('routes', {})
    if not isinstance(routes, dict):
        raise ConfigError(f'{path}: routes must be an object of route -> limits')
    out['routes'] = {}
    for route, lim in routes.items():
        if not isinstance(lim, dict) or not lim or set(lim) - ROUTE_KEYS:
            raise ConfigError(f'{path}: routes.{route} must be a non-empty object with keys from {sorted(ROUTE_KEYS)}')
        out['routes'][route] = {k: _num(v, f'routes.{route}.{k}') for k, v in lim.items()}
    return out


def merge(file_budgets, args):
    """Flags win over the file, key by key."""
    out = dict(file_budgets)
    for flag, key in FLAGS.items():
        if getattr(args, flag, None) is not None:
            name = '--' + flag.replace('_', '-')
            try:
                v = float(getattr(args, flag))
            except ValueError:
                raise ConfigError(f'{name}: not a number') from None
            out[key] = _num(int(v) if v.is_integer() else v, name)
    return out


def _rule(rule, limit, observed, why_unknown, route=None, note=''):
    r = dict(rule=rule, route=route, limit=limit, observed=None if observed is None else round(observed, 2))
    if observed is None:
        r.update(status='unknown', reason=why_unknown)
    elif observed > limit:
        r.update(status='breach', reason=f'{r["observed"]:,} > limit {limit:,}{note}')
    else:
        r.update(status='ok', reason=f'{r["observed"]:,} <= limit {limit:,}{note}')
    return r


def window_used(w, now, span, route=None):
    """(sum of known weights or None if every row in the window is unknown, note about unknown rows) for the
    (row, weighted_or_none) pairs in `w` inside (now - span, now]; `route` limits it to one provider."""
    xs = [x for r, x in w if now - span < r['started_at'] <= now and (route is None or (r['provider'] or 'unknown') == route)]
    known = [x for x in xs if x is not None]
    note = f' ({len(xs) - len(known)} rows with unknown usage not counted)' if known and len(known) < len(xs) else ''
    return (sum(known) if known or not xs else None), note


def rebuild_count(day):
    """(calls with >= REBUILD_MIN cache-write tokens, calls with a known cache_write_tokens)."""
    known = [r for r in day if r['cache_write_tokens'] is not None]
    return sum(r['cache_write_tokens'] >= REBUILD_MIN for r in known), len(known)


def waste_tokens(day, results):
    """Non-heuristic waste finding tokens (findings can overlap: an upper bound)."""
    rep = attrib.waste_report(day, results, rebuild_min=REBUILD_MIN)
    return sum(f['tokens'] for f in rep['findings'] if not f.get('heuristic'))


def evaluate(home, only, budgets, now, multipliers=None, context_max_age_h=CONTEXT_MAX_AGE_H):
    """List of rule results (status ok / breach / unknown) for the configured budgets. Rows whose usage is unknown
    (diagnose.usage_known) are never counted as 0: a window of only such rows is unknown, a mixed window is
    evaluated on the known rows and says how many were left out."""
    rows = sources.load_requests(home, only, since=now - SPANS['week'])
    meta = sources.load_sessions(home)
    w = [(r, attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows if r['started_at'] <= now]
    out = []

    def used(span, route=None):
        return window_used(w, now, span, route)

    def weighted_rule(key, route=None, present=True):
        obs, note = used(SPANS[key.rsplit('_', 1)[1]], route) if present else (None, '')
        lim = budgets['routes'][route][key] if route else budgets[key]
        why = (f'no ledger rows for route {route} in the last 7 days' if route else 'no ledger rows in the last 7 days'
               ) if not present else 'every call in the window has unknown usage'
        out.append(_rule(key[4:], lim, obs, why, route, note))

    for key in sorted(ROUTE_KEYS & set(budgets)):
        weighted_rule(key, present=bool(w))
    for route, lim in sorted(budgets.get('routes', {}).items()):
        has = any((r['provider'] or 'unknown') == route for r, _ in w)
        for key in sorted(lim):
            weighted_rule(key, route, has)
    day = [r for r, _ in w if now - SPANS['day'] < r['started_at']]
    if 'max_context_pct' in budgets:
        last = sources.latest_main(home, only)
        age = None if last is None else now - last['started_at']
        stale = age is not None and age > context_max_age_h * 3600
        m = summary.context_meter(home, only)
        why = ('latest main call reported no prompt size' if last is not None and last['input_tokens'] is None
               else f'latest main call is older than {context_max_age_h:g}h' if stale else 'no main call recorded')
        out.append(_rule('context_pct', budgets['max_context_pct'], None if stale else m['pct'], f'{why} (context unknown)'))
    if 'max_cache_rebuilds_per_day' in budgets:
        rebuilds, known = rebuild_count(day)
        # a quiet day is 0; any row without the field could be a rebuild, so it is unknown unless known rows already breach
        measurable = bool(w) and (known == len(day) or rebuilds > budgets['max_cache_rebuilds_per_day'])
        why = ('no ledger rows in the last 7 days' if not w
               else f'cache_write_tokens not recorded for {len(day) - known} of {len(day)} calls in the last day')
        out.append(_rule('cache_rebuilds_per_day', budgets['max_cache_rebuilds_per_day'], rebuilds if measurable else None, why,
                         note='' if known == len(day) else f' ({len(day) - known} calls without cache_write_tokens not counted)'))
    if 'max_waste_tokens_per_day' in budgets:
        results = sources.load_tool_results(home, only, since=now - SPANS['day'])
        tokens = waste_tokens(day, results)
        out.append(_rule('waste_tokens_per_day', budgets['max_waste_tokens_per_day'], tokens if w or results else None,
                         'no ledger rows or tool results to measure'))
    return out


def exit_code(rules, strict):
    if any(r['status'] == 'breach' for r in rules):
        return BREACH
    return UNKNOWN_STRICT if strict and any(r['status'] == 'unknown' for r in rules) else OK


def has_rules(budgets):
    """True when a budgets dict sets at least one rule (shared by `check` and `budgets show`)."""
    return any(k in budgets for k in KEYS) or bool(budgets.get('routes'))


def run(args):
    home, now = sources.hermes_home(args.home), time.time()
    try:
        budgets = merge(load_budgets(home), args)
        if not has_rules(budgets):
            raise ConfigError(f'no budgets: pass --max-* flags or create {home / "tokenscope" / "budgets.json"}')
    except ConfigError as e:
        print(f'tokenscope check: config error: {e}', file=sys.stderr)
        return CONFIG
    cfg = sources.load_config(home)
    rules = evaluate(home, args.profile, budgets, now, cfg.get('multipliers') or {}, args.context_max_age_hours)
    if not rules:
        print('tokenscope check: config error: the budgets configure no rule to evaluate', file=sys.stderr)
        return CONFIG
    code = exit_code(rules, args.strict)
    counts = {s: sum(r['status'] == s for r in rules) for s in ('ok', 'breach', 'unknown')}
    if args.json:
        print(json.dumps(dict(label=LABEL, strict=bool(args.strict), exit_code=code, counts=counts, rules=rules), indent=2))
    else:
        print(f'tokenscope check: weighted units are a proxy, not billing ({LABEL})')
        for r in rules:
            name = r['rule'] + (f' [{r["route"]}]' if r['route'] else '')
            print(f'{r["status"].upper():<8}{name:<34}{r["reason"]}')
        print(f'result: {counts["ok"]} ok, {counts["breach"]} breach, {counts["unknown"]} unknown; exit {code}')
    return code
