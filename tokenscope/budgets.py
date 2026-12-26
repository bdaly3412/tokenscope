"""`tokenscope budgets suggest|show`: propose a budgets.json for `tokenscope check` from your own history.

Observed values come from the same helpers `gate.evaluate` uses (gate.window_used / rebuild_count / waste_tokens), per
rolling period ending at now, now - span, now - 2 span, ... Weighted units are a proxy, not billing. The only write is
`suggest --write` to <home>/tokenscope/budgets.json (explicit opt-in, never overwrites without --force).
"""

import bisect
import json
import math
import sys
import time
from decimal import ROUND_CEILING, Decimal
from fractions import Fraction
from pathlib import Path

from . import attrib, export, gate, sources
from .diagnose import DEFAULT_WEIGHTS, LABEL

MIN_PERIODS = {'max_weighted_5h': 7, 'max_weighted_day': 7, 'max_weighted_week': 2,
               'max_cache_rebuilds_per_day': 7, 'max_waste_tokens_per_day': 7}
SPAN = {'max_weighted_5h': 5 * 3600, 'max_weighted_day': 86400, 'max_weighted_week': 7 * 86400,
        'max_cache_rebuilds_per_day': 86400, 'max_waste_tokens_per_day': 86400}
UNIT = {'max_weighted_5h': '5h periods', 'max_weighted_week': 'weeks'}
COUNTS = {'max_cache_rebuilds_per_day'}  # whole numbers: round the limit up to an integer
NOT_SUGGESTED = {'max_context_pct': 'a current reading, not a per-period quantity; set it yourself'}


def round_up_2sf(x, integer=False):
    """Smallest value >= x with 2 significant figures (a whole number for counts); ints stay ints."""
    d = Decimal(repr(round(x, 9)))
    q = d.quantize(Decimal(1).scaleb(max(d.adjusted() - 1, 0 if integer else -9)), rounding=ROUND_CEILING)
    return int(q) if q == q.to_integral_value() else float(q)


def percentile(values, p):
    """Nearest-rank percentile: an observed value. The rank is computed exactly (no float rounding)."""
    xs = sorted(values)
    return xs[max(math.ceil(Fraction(str(p)) * len(xs) / 100), 1) - 1]


def observe(home, only, now, days, multipliers=None):
    """{key: (values of covered known periods, excluded_uncovered, excluded_unknown)}, from answered calls only. `check`
    also counts failed attempts, but leaving out every period with one would drop the busiest periods and bias the
    suggested limit down."""
    start = sources.ledger_start(home, only)
    rows = sources.load_requests(home, only, since=now - days * 86400)
    meta = sources.load_sessions(home)
    w = sorted(((r, attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows if r['started_at'] <= now),
               key=lambda x: x[0]['started_at'])
    times = [r['started_at'] for r, _ in w]
    results = None
    out = {}
    for key, span in SPAN.items():
        vals, uncovered, unknown = [], 0, 0
        for k in range(int(days * 86400 // span)):
            end = now - k * span
            if start is None or end - span < start:
                uncovered += 1
                continue
            part = w[bisect.bisect_right(times, end - span):bisect.bisect_right(times, end)]  # (end - span, end]
            if key.startswith('max_weighted'):
                # unlike `check` (which evaluates a mixed window on its known rows), a period with any unknown row is
                # excluded: a partial sum would bias the percentile down. An empty covered period is a genuine 0.
                v = None if any(x is None for _, x in part) else sum(x for _, x in part)
            elif key == 'max_cache_rebuilds_per_day':
                day = [r for r, _ in part]
                n, known = gate.rebuild_count(day)
                v = n if known == len(day) else None
            else:
                if results is None:
                    results = sources.load_tool_results(home, only, since=now - days * 86400)
                blind = any(r['cache_write_tokens'] is None for r, _ in part)  # each could be a rebuild: not a 0
                v = None if blind else gate.waste_tokens([r for r, _ in part],
                                                         [x for x in results if end - span < (x['ts'] or 0) <= end])
            if v is None:
                unknown += 1
            else:
                vals.append(v)
        out[key] = (vals, uncovered, unknown)
    return out


def suggest(home, only, now, days, pct, headroom, multipliers=None):
    """(budgets dict in load_budgets' schema, per-rule detail list)."""
    budgets, detail = {}, []
    for key, (vals, uncovered, unknown) in observe(home, only, now, days, multipliers).items():
        d = dict(key=key, periods_used=len(vals), excluded_not_covered=uncovered, excluded_unknown=unknown,
                 percentile_value=None, limit=None, reason=None)
        unit = UNIT.get(key, 'days')
        if len(vals) < MIN_PERIODS[key]:
            d['reason'] = f'not enough history: {len(vals)} covered {unit} (need {MIN_PERIODS[key]})'
        else:
            pv = percentile(vals, pct)
            d['percentile_value'] = round(pv, 2)
            limit = round_up_2sf(pv * headroom, key in COUNTS)
            if limit <= 0:
                d['reason'] = f'observed p{pct:g} is 0 over {len(vals)} {unit}; a budget of 0 would never be suggested'
            else:
                d['limit'] = budgets[key] = limit
        detail.append(d)
    for key, why in NOT_SUGGESTED.items():
        detail.append(dict(key=key, periods_used=0, excluded_not_covered=0, excluded_unknown=0, percentile_value=None,
                           limit=None, reason=f'not suggested: {why}'))
    return budgets, detail


def _target(home):
    return Path(home) / 'tokenscope' / 'budgets.json'


def _suggest(args):
    home, now = sources.hermes_home(args.home), time.time()
    cfg = sources.load_config(home)
    budgets, detail = suggest(home, args.profile, now, args.days, args.percentile, args.headroom, cfg.get('multipliers') or {})
    path, written = _target(home), None
    code = 0 if budgets else gate.CONFIG
    if args.write and budgets:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            export.write_atomic(path, json.dumps(budgets, indent=2) + '\n', args.force)
            written = str(path)
        except FileExistsError:
            print(f'tokenscope budgets: {path} exists; pass --force to overwrite it', file=sys.stderr)
            code = 2
        except OSError as e:
            print(f'tokenscope budgets: cannot write {path}: {e}', file=sys.stderr)
            code = gate.CONFIG
    elif args.write:
        print('tokenscope budgets: nothing to write: no rule has enough history', file=sys.stderr)
    if args.json:
        print(json.dumps(dict(label=LABEL, days=args.days, percentile=args.percentile, headroom=args.headroom,
                              budgets=budgets, rules=detail, written=written), indent=2))
        return code
    print(f'tokenscope budgets suggest: weighted units are a proxy, not billing ({LABEL})')
    print(f'history: last {args.days} days, p{args.percentile:g} of each rolling period x {args.headroom:g} headroom, '
          'rounded up to 2 significant figures')
    for d in detail:
        if d['limit'] is None:
            print(f'  {d["key"]}: no suggestion ({d["reason"]}); {d["excluded_not_covered"]} periods not covered by the '
                  f'ledger, {d["excluded_unknown"]} unknown')
        else:
            print(f'  {d["key"]}: {d["limit"]:,} (p{args.percentile:g} {d["percentile_value"]:,} x {args.headroom:g}; '
                  f'{d["periods_used"]} periods used, {d["excluded_not_covered"]} not covered by the ledger, '
                  f'{d["excluded_unknown"]} unknown excluded)')
    if budgets:
        print(json.dumps(budgets, indent=2))
    print(f'wrote {written}' if written else f'not written (use --write to create {path}; the only file this command writes)')
    return code


def _show(args):
    home = sources.hermes_home(args.home)
    path = _target(home)
    doc = dict(path=str(path), exists=False, valid=None, budgets=None, error=None)
    try:
        budgets = gate.load_budgets(home)
        if not path.exists():  # nothing to validate
            pass
        elif not gate.has_rules(budgets):  # `check` exits 3 on this too
            doc.update(exists=True, valid=False, error='no rule configured')
        else:
            doc.update(exists=True, valid=True, budgets=budgets)
    except gate.ConfigError as e:
        doc.update(exists=True, valid=False, error=str(e))
    code = gate.OK if doc['valid'] and doc['exists'] else gate.CONFIG
    if args.json:
        print(json.dumps(doc, indent=2))
    elif not doc['exists']:
        print(f'tokenscope budgets: no budgets.json (expected at {path}); `tokenscope budgets suggest --write` can create one',
              file=sys.stderr)
    elif not doc['valid']:
        print(f'tokenscope budgets: invalid: {doc["error"]}', file=sys.stderr)
    else:
        print(f'{path}: valid')
        print(json.dumps(doc['budgets'], indent=2))
    return code


def run(args):
    return _suggest(args) if args.action == 'suggest' else _show(args)
