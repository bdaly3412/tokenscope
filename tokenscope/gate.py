"""`tokenscope check`: budget gate for CI/cron. Read-only; weighted units are a proxy, not billing."""

import json
import math
import sys
import time
from pathlib import Path

from . import attrib, sources, summary
from .diagnose import DEFAULT_WEIGHTS, LABEL

OK, BREACH, UNKNOWN_STRICT, CONFIG = 0, 1, 2, 3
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
        if not isinstance(lim, dict) or set(lim) - ROUTE_KEYS:
            raise ConfigError(f'{path}: routes.{route} must be an object with keys from {sorted(ROUTE_KEYS)}')
        out['routes'][route] = {k: _num(v, f'routes.{route}.{k}') for k, v in lim.items()}
    return out


def merge(file_budgets, args):
    """Flags win over the file, key by key."""
    out = dict(file_budgets)
    for flag, key in FLAGS.items():
        if getattr(args, flag, None) is not None:
            name = '--' + flag.replace('_', '-')
            try:
                out[key] = _num(float(getattr(args, flag)), name)
            except ValueError:
                raise ConfigError(f'{name}: not a number') from None
    return out


def _rule(rule, limit, observed, why_unknown, route=None):
    r = dict(rule=rule, route=route, limit=limit, observed=None if observed is None else round(observed, 2))
    if observed is None:
        r.update(status='unknown', reason=why_unknown)
    elif observed > limit:
        r.update(status='breach', reason=f'{r["observed"]:,} > limit {limit:,}')
    else:
        r.update(status='ok', reason=f'{r["observed"]:,} <= limit {limit:,}')
    return r


def evaluate(home, only, budgets, now, multipliers=None):
    """List of rule results (status ok / breach / unknown) for the configured budgets."""
    rows = sources.load_requests(home, only, since=now - SPANS['week'])
    meta = sources.load_sessions(home)
    w = [(r, attrib._weighted_total(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows if r['started_at'] <= now]
    out = []

    def used(span, route=None):
        return sum(x for r, x in w if now - span < r['started_at'] and (route is None or (r['provider'] or 'unknown') == route))

    for key in sorted(ROUTE_KEYS & set(budgets)):
        out.append(_rule(key[4:], budgets[key], used(SPANS[key.rsplit('_', 1)[1]]) if w else None, 'no ledger rows in the last 7 days'))
    for route, lim in sorted(budgets.get('routes', {}).items()):
        has = any((r['provider'] or 'unknown') == route for r, _ in w)
        for key in sorted(lim):
            out.append(_rule(key[4:], lim[key], used(SPANS[key.rsplit('_', 1)[1]], route) if has else None,
                             f'no ledger rows for route {route} in the last 7 days', route))
    day = [r for r, _ in w if now - SPANS['day'] < r['started_at']]
    if 'max_context_pct' in budgets:
        m = summary.context_meter(home, only)
        out.append(_rule('context_pct', budgets['max_context_pct'], m['pct'], 'no ledger rows (context unknown)'))
    if 'max_cache_rebuilds_per_day' in budgets:
        known = [r for r in day if r['cache_write_tokens'] is not None]
        measurable = bool(known) or (bool(w) and not day)  # a quiet day is 0; rows without the field are unknown
        why = 'no ledger rows in the last 7 days' if not w else 'cache_write_tokens not recorded for the last day'
        out.append(_rule('cache_rebuilds_per_day', budgets['max_cache_rebuilds_per_day'],
                         sum(r['cache_write_tokens'] >= REBUILD_MIN for r in known) if measurable else None, why))
    if 'max_waste_tokens_per_day' in budgets:
        results = sources.load_tool_results(home, only, since=now - SPANS['day'])
        rep = attrib.waste_report(day, results, rebuild_min=REBUILD_MIN)
        tokens = sum(f['tokens'] for f in rep['findings'] if not f.get('heuristic'))
        out.append(_rule('waste_tokens_per_day', budgets['max_waste_tokens_per_day'], tokens if w or results else None,
                         'no ledger rows or tool results to measure'))
    return out


def exit_code(rules, strict):
    if any(r['status'] == 'breach' for r in rules):
        return BREACH
    return UNKNOWN_STRICT if strict and any(r['status'] == 'unknown' for r in rules) else OK


def run(args):
    home, now = sources.hermes_home(args.home), time.time()
    try:
        budgets = merge(load_budgets(home), args)
        if not any(k in budgets for k in KEYS) and not budgets.get('routes'):
            raise ConfigError(f'no budgets: pass --max-* flags or create {home / "tokenscope" / "budgets.json"}')
    except ConfigError as e:
        print(f'tokenscope check: config error: {e}', file=sys.stderr)
        return CONFIG
    cfg = sources.load_config(home)
    rules = evaluate(home, args.profile, budgets, now, cfg.get('multipliers') or {})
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
