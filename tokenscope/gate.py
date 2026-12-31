"""`tokenscope check`: budget gate for CI/cron. Read-only; weighted units are a proxy, not billing."""

import json
import math
import sys
import time
from pathlib import Path

from . import attrib, capture, sources, summary
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .measure import UNBOUNDED, add, answered, cache_write, compliance, plural, silent_writers

CONTEXT_MAX_AGE_H = summary.STALE_S // 3600  # as old as `context` calls idle

# why a rule has its status: the two unknown states never pass --strict
COMPLIANT, BREACHED, UNCOVERED, UNMEASURED = 'compliant', 'breach', 'insufficient_coverage', 'measurement_unavailable'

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


def window_bounds(rows, now, span, route, meta, multipliers):
    """(interval of the weighted total, calls with no known ceiling) for the attempts in (now - span, now]."""
    spans = [attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta) for r in rows
             if now - span < r['started_at'] <= now and (route is None or (r['provider'] or 'unknown') == route)]
    return add(spans), sum(hi == UNBOUNDED for _, hi in spans)


def rebuild_count(day, silent):
    """(calls with >= REBUILD_MIN cache-write tokens, calls with a known cache write). `silent`: measure.silent_writers."""
    known = [w for w in (cache_write(r, silent) for r in day) if w is not None]
    return sum(w >= REBUILD_MIN for w in known), len(known)


def waste_tokens(day, results, silent):
    """(non-heuristic waste finding tokens, calls that may be an idle rebuild and did not report their cache write, repeated reads
    that held an image, whose size is not recorded). Findings can overlap: an upper bound of what has a size. A call without a session has no known gap before it, so it may be one."""
    rep = attrib.waste_report(day, results, rebuild_min=REBUILD_MIN, silent=silent)
    unseen = (sum(write is None for _, write in attrib.after_idle(day, silent))
              + sum(r['kind'] == 'main' and not r['session_id'] and cache_write(r, silent) is None for r in day))
    return sum(f['tokens'] for f in rep['findings'] if not f.get('heuristic')), unseen, sum(f.get('image_results', 0) for f in rep['findings'])


def _set_gaps(rule, gaps, most, amount):
    """Set known capture gaps against a rule: `ok` has to hold with all that they can add (`most`), and what is recorded is
    never raised by them, so a breach is not of their making. The reason names them, `amount` says how much."""
    if not gaps:
        return
    rule['capture_gap_sessions'], said = len(gaps), f'{capture.who(gaps)}, {amount}'
    if rule['status'] == 'ok' and most > rule['limit']:
        rule.update(status='unknown', reason=f"{rule['reason']}, but {said}")
    else:
        rule['reason'] += f'; {said}' + (', which still fits' if rule['status'] == 'ok' and most > rule['observed'] else '')


def context_rule(home, only, limit, now, max_age_h):
    """Judges the fullest fresh main chat of those `context` reads, and names it. A breach stands on that one reading; `ok`
    also needs every recently active ledger to have a reading, since one without could be fuller."""
    unread = []
    chats = summary.context_chats(home, only, now, limit=None, unread=unread)
    young = lambda x: x['age_s'] <= max_age_h * 3600
    worst = max((c for c in chats if young(c)), key=lambda c: c['context_tokens'] / c['cap'], default=None)
    blind = min((u for u in unread if young(u)), key=lambda u: u['age_s'], default=None)
    why = (f"{blind['profile']}: {blind['reason']}" if blind else
           f'latest main call is older than {max_age_h:g}h' if chats or unread else 'no main call recorded')
    pct = worst and worst['pct']
    exact = worst and 100 * worst['context_tokens'] / worst['cap']
    if worst and (pct > limit) != (exact > limit):  # the whole percent `context` shows is on the other side of the limit
        pct = max(round(exact, 2), limit + 0.01) if exact > limit else min(round(exact, 2), limit)
    rule = _rule('context_pct', limit, pct, f'{why} (context unknown)',
                 note=f" (profile {worst['profile']}, session {worst['session']})" if worst else '')
    if blind and rule['status'] == 'ok':
        rule.update(status='unknown', reason=f"{rule['reason']}, but {why} (context unknown)")
    return rule


def evaluate(home, only, budgets, now, multipliers=None, context_max_age_h=CONTEXT_MAX_AGE_H, behind=()):
    """List of rule results for the configured budgets, over every request attempt. `breach` and `ok` are both proven:
    breach when even the lowest possible total is over the limit, ok when even the highest is within it. Anything else
    is `unknown`, with the average cost per unreported call that would use up the budget (docs/measurement.md). `state` says
    which unknown: the record does not reach back over the whole window, or something in it could not be measured. Use that a
    source counted and stored no call for is in the highest total of every window its session touches, and may be of any route. `behind`:
    refresh.behind, the agents whose newest usage is not in the ledger yet."""
    rows = [r for r in sources.load_attempts(home, only, since=now - SPANS['week']) if r['started_at'] <= now]
    meta = sources.load_sessions(home)
    w = [(r, attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows]
    loose = [(r['provider'] or 'unknown', attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta)[1]) for r in sources.load_undated(home, only)]
    names, out = {name for name, _ in sources.profile_dirs(home, only)}, []
    gaps = capture.load(home, mult=multipliers, hashed=True)

    def touching(gaps, span):  # the clock's own second is inside
        return capture.within(gaps, names, now - span, math.nextafter(now, math.inf))

    def used(span, route=None):
        return window_used(w, now, span, route)

    def weighted_rule(key, route=None, present=True):
        obs, note = used(SPANS[key.rsplit('_', 1)[1]], route) if present else (None, '')
        lim = budgets['routes'][route][key] if route else budgets[key]
        why = (f'no ledger rows for route {route} in the last 7 days' if route else 'no ledger rows in the last 7 days'
               ) if not present else 'every call in the window has unknown usage'
        rule, short = _rule(key[4:], lim, obs, why, route, note), touching(gaps, SPANS[key.rsplit('_', 1)[1]])
        beyond, hi = sum(short.values()), UNBOUNDED
        if present:
            (lo, hi), open_calls = window_bounds(rows, now, SPANS[key.rsplit('_', 1)[1]], route, meta, multipliers)
            rule.update(status=compliance((lo, hi), lim), observed_max=None if hi == UNBOUNDED else round(hi, 2),
                        unknown_usage_calls=open_calls)
            if rule['status'] == 'breach' and lo != obs:
                rule['reason'] = f'at least {lo:,.0f} > limit {lim:,}{note}'
            elif rule['status'] == 'unknown' and open_calls and obs is not None:
                each = rule['headroom_per_unknown_call'] = round((lim - lo) / open_calls, 2)
                rule['reason'] = (f'at least {lo:,.0f} of limit {lim:,}; {plural(open_calls, "call")} reported no usage and would '
                                  f'exceed it at an average of {each:,.0f} each')
            elif rule['status'] == 'unknown' and hi != UNBOUNDED:
                rule['reason'] = f'between {lo:,.0f} and {hi:,.0f}, limit {lim:,}: some calls did not report their cache use'
            most = [m for p, m in loose if route in (None, p)]
            if most:  # each may have begun in this window: `ok` has to hold with all of them in it
                hi = add([(0, hi), *((0, m) for m in most)])[1]
                rule['observed_max'] = None if hi == UNBOUNDED else round(hi, 2)
                if rule['status'] == 'ok' and hi > lim:
                    rule.update(status='unknown', reason=f"{rule['reason']}, but {len(most)} call{'s' if len(most) > 1 else ''} "
                                'without a usable start time may belong to this window')
            if short:
                hi += beyond
                rule.update(observed_max=None if hi == UNBOUNDED else round(hi, 2), capture_gap_at_most=None if beyond == UNBOUNDED else round(beyond, 2))
        _set_gaps(rule, short, hi, 'by an amount that is not known' if beyond == UNBOUNDED else
                  f"up to {beyond:,.0f} units" + (' that may be of this route' if route else ''))
        out.append(rule)

    for key in sorted(ROUTE_KEYS & set(budgets)):
        weighted_rule(key, present=bool(w))
    for route, lim in sorted(budgets.get('routes', {}).items()):
        has = any((r['provider'] or 'unknown') == route for r, _ in w)
        for key in sorted(lim):
            weighted_rule(key, route, has)
    day = [r for r, _ in w if now - SPANS['day'] < r['started_at']]
    waste_day, silent = [r for r in day if answered(r)], silent_writers(rows)
    if 'max_context_pct' in budgets:
        out.append(context_rule(home, only, budgets['max_context_pct'], now, context_max_age_h))
    written = touching(capture.writes(home, silent), SPANS['day']) if {'max_cache_rebuilds_per_day', 'max_waste_tokens_per_day'} & set(budgets) else {}
    if 'max_cache_rebuilds_per_day' in budgets:
        rebuilds, known = rebuild_count(day, silent)
        # a quiet day is 0; any row without the field could be a rebuild, so it is unknown unless known rows already breach
        measurable = bool(w) and (known == len(day) or rebuilds > budgets['max_cache_rebuilds_per_day'])
        why = ('no ledger rows in the last 7 days' if not w
               else f'cache_write_tokens not recorded for {len(day) - known} of {len(day)} calls in the last day')
        out.append(_rule('cache_rebuilds_per_day', budgets['max_cache_rebuilds_per_day'], rebuilds if measurable else None, why,
                         note='' if known == len(day) else f' ({len(day) - known} calls without cache_write_tokens not counted)'))
        most = sum(w if w == UNBOUNDED else w // REBUILD_MIN for w in written.values())  # a missing call may be a rebuild
        _set_gaps(out[-1], written, rebuilds + most, 'which may be rebuilds, how many is not known' if most == UNBOUNDED
                  else f'enough for {most:,} rebuild{"s" if most > 1 else ""}' if most else 'too little for a rebuild')
    if 'max_waste_tokens_per_day' in budgets:
        results, read = sources.load_outputs(home, only, since=now - SPANS['day'])
        limit = budgets['max_waste_tokens_per_day']
        tokens, blind, images = waste_tokens(waste_day, results, silent)
        # output that was not read (or a damaged state.db, with or without calls) is unknown waste, not 0
        unread = sorted(set(sources.output_coverage(day, read)['not_checked'])
                        | {n for n, d in sources.profile_dirs(home, only, agents=False) if (d / 'state.db').exists()} - read['hermes'])
        # what was seen can prove a breach; within the limit needs all of it, and no call that may be an unreported idle rebuild or image read again
        seen = tokens > limit or (w and not blind and not images and not unread)
        hermes, agents = ([n.removeprefix('agent:') for n in unread if n.startswith('agent:') == agent] for agent in (False, True))
        missing = ([f"no readable state.db with the tool results of {', '.join(hermes)}"] if hermes else []) + (
            [f"tool output of {', '.join(agents)} was not all read, so not checked"] if agents else []) + (
            [f'{images} repeated file reads held images, whose size is not recorded'] if images else [])
        out.append(_rule('waste_tokens_per_day', limit, tokens if seen else None,
                         f'cache_write_tokens not recorded for {blind} of {len(waste_day)} calls, which may be idle rebuilds' if blind
                         else 'no ledger rows in the last 7 days' if not w else '; '.join(missing)))
        # A missing call may be an idle rebuild. The tool output of a session is checked for the sessions with stored calls only.
        held = {(r['profile'], capture.digest(r['session_id'])) for r in day if r['session_id']}
        most = sum(w if key in held else UNBOUNDED for key, w in written.items() if key not in held or w >= REBUILD_MIN)
        _set_gaps(out[-1], written, tokens + most, 'whose waste is not known' if most == UNBOUNDED
                  else f'with up to {most:,} tokens of idle rebuilds' if most else 'too little for a rebuild')
    starts = sources.profile_starts(home, only)
    for r in out:  # a breach on recorded use stands; `ok` needs the whole window, since the rest is unknown and not 0
        span = next((s for k, s in SPANS.items() if r['rule'].endswith(f'_{k}')), None)
        if not span or r['observed'] is None or not starts:
            continue
        short = sources.unrecorded(starts, starts, now - span)  # recorded for only part of the window
        if short:  # one whose earlier calls expired was recorded before it
            older = capture.expired_before(home, short, now - span, now)
            short = [p for p in short if p not in older]
        if not short:
            continue
        whole = len(short) == len(starts)  # nothing was recorded at the start of the window
        since = min(starts.values()) if whole else max(starts[p] for p in short)
        r.update(covered_hours=round((now - since) / 3600, 1), partly_recorded_profiles=short)
        who = 'the ledger covers' if whole else f"{', '.join(short)} recorded for"
        r['reason'] += f"; {who} only the last {r['covered_hours']:g} of {span / 3600:g} hours"
        if 'observed_max' in r:
            r['observed_max'] = None  # nothing bounds the use before the record starts
        if r['status'] == 'ok':
            r.update(status='unknown', state=UNCOVERED, reason=r['reason'] + ', too little to confirm the limit holds')
    lost = sources.unreadable(home, only)
    for r in out:
        # more usage can only push a rule towards breach: a breach stands, an ok does not
        if lost and (r['status'] == 'ok' or r.get('state') == UNCOVERED):
            r.update(status='unknown', state=UNMEASURED,
                     reason=f"{r['reason']}, but the ledger of {', '.join(lost)} could not be read")
            r.update({k: None for k in ('observed_max',) if k in r})
        if behind and r['status'] != 'breach':
            r.update(status='unknown', state=UNMEASURED,
                     reason=f"{r['reason']}, but the newest usage of {', '.join(e['label'] for e in behind)} is missing")
            r.update({k: None for k in ('observed_max', 'headroom_per_unknown_call') if k in r})
    for r in out:
        r.setdefault('state', {'ok': COMPLIANT, 'breach': BREACHED}.get(r['status'], UNMEASURED))
    return out


def exit_code(rules, strict):
    if any(r['status'] == 'breach' for r in rules):
        return BREACH
    return UNKNOWN_STRICT if strict and any(r['status'] == 'unknown' for r in rules) else OK


def has_rules(budgets):
    """True when a budgets dict sets at least one rule (shared by `check` and `budgets show`)."""
    return any(k in budgets for k in KEYS) or bool(budgets.get('routes'))


def run(args):
    from . import refresh  # it loads the readers of the agents' files

    home, now = sources.hermes_home(args.home), time.time()
    try:
        budgets = merge(load_budgets(home), args)
        if not has_rules(budgets):
            raise ConfigError(f'no budgets: pass --max-* flags or create {home / "tokenscope" / "budgets.json"}')
    except ConfigError as e:
        print(f'tokenscope check: config error: {e}', file=sys.stderr)
        return CONFIG
    cfg = sources.load_config(home)
    late = refresh.behind(args)
    rules = evaluate(home, args.profile, budgets, now, cfg.get('multipliers') or {}, args.context_max_age_hours, late)
    if not rules:
        print('tokenscope check: config error: the budgets configure no rule to evaluate', file=sys.stderr)
        return CONFIG
    from . import health

    code = exit_code(rules, args.strict)
    found = health.trust(home, args.profile, now - 7 * 86400)  # the longest window a rule covers
    counts = {s: sum(r['status'] == s for r in rules) for s in ('ok', 'breach', 'unknown')}
    if args.json:
        print(json.dumps(dict(label=LABEL, strict=bool(args.strict), exit_code=code, counts=counts, rules=rules, not_up_to_date=late,
                              data_trust=found), indent=2))
    else:
        if warn := health.line(found):
            print(warn)
        print(f'tokenscope check: weighted units are a proxy, not billing ({LABEL})')
        for r in rules:
            name = r['rule'] + (f' [{r["route"]}]' if r['route'] else '')
            print(f'{r["status"].upper():<8}{name:<34}{r["reason"]}')
        print(f'result: {counts["ok"]} ok, {counts["breach"]} breach, {counts["unknown"]} unknown; exit {code}')
    return code
