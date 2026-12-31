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
from .measure import add, answered, silent_writers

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


def observe(home, only, now, days, multipliers=None, notes=None, least=None):
    """{key: (values of covered known periods, excluded_uncovered, excluded_unknown)}, from answered calls only. `check`
    also counts failed attempts, but leaving out every period with one would drop the busiest periods and bias the
    suggested limit down. A period with unanswered attempts only is unknown, not 0. `notes` receives the profiles not
    recorded for some period and how many attempts were left out; `least`, a dict, {key: what each period counted in
    excluded_unknown surely used}."""
    starts = sources.profile_starts(home, only)
    every = [r for r in sources.load_attempts(home, only, since=now - days * 86400) if r['started_at'] <= now]
    rows, failed, other = sources.split_answered(every)
    used = {r['profile'] for r in every}
    # a period must be recorded for everyone with calls in this history; with no calls at all, for the ledger
    start = max((starts[p] for p in used if p in starts), default=min(starts.values(), default=None))
    meta = sources.load_sessions(home)
    w = sorted(((r, attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows),
               key=lambda x: x[0]['started_at'])
    times, silent = [r['started_at'] for r, _ in w], silent_writers(rows)
    lost = sorted(r['started_at'] for r in every if not answered(r))
    results, read, short = None, None, set()
    out = {}
    for key, span in SPAN.items():
        vals, uncovered, floors = [], 0, []
        for k in range(int(days * 86400 // span)):
            end = now - k * span
            if start is None or end - span < start:
                uncovered += 1
                short.update(sources.unrecorded(starts, used, end - span))
                continue
            part = w[bisect.bisect_right(times, end - span):bisect.bisect_right(times, end)]  # (end - span, end]
            if not part and bisect.bisect_right(lost, end) > bisect.bisect_right(lost, end - span):
                floors.append(0)
                continue
            if key.startswith('max_weighted'):
                # unlike `check` (which evaluates a mixed window on its known rows), a period with any unknown row is
                # excluded: a partial sum would bias the percentile down. An empty covered period is a genuine 0.
                floor = add(attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta) for r, _ in part)[0]
                v = None if any(x is None for _, x in part) else sum(x for _, x in part)
            elif key == 'max_cache_rebuilds_per_day':
                day = [r for r, _ in part]
                floor, known = gate.rebuild_count(day, silent)
                v = floor if known == len(day) else None
            else:
                if results is None:
                    results, read = sources.load_outputs(home, only, since=now - days * 86400)
                # an idle rebuild not reported, an image read again and output not read could both be waste: neither is a 0
                floor, *unseen = gate.waste_tokens([r for r, _ in part], [x for x in results if end - span < (x['ts'] or 0) <= end], silent)
                v = None if any(unseen) or sources.output_coverage([r for r, _ in part], read)['not_checked'] else floor
            if v is None:
                floors.append(floor)
            else:
                vals.append(v)
        out[key] = (vals, uncovered, len(floors))
        if least is not None:
            least[key] = floors
    if notes is not None:
        notes.update(not_recorded_profiles=sorted(short), failed_calls_left_out=failed, other_attempts_left_out=other)
    return out


def suggest(home, only, now, days, pct, headroom, multipliers=None, notes=None):
    """(budgets dict in load_budgets' schema, per-rule detail list)."""
    budgets, detail, notes, least = {}, [], {} if notes is None else notes, {}
    for key, (vals, uncovered, unknown) in observe(home, only, now, days, multipliers, notes, least).items():
        d = dict(key=key, periods_used=len(vals), excluded_not_covered=uncovered, excluded_unknown=unknown,
                 percentile_value=None, limit=None, reason=None, not_recorded_profiles=notes['not_recorded_profiles'])
        unit = UNIT.get(key, 'days')
        if len(vals) < MIN_PERIODS[key]:
            d['reason'] = f'not enough history: {len(vals)} covered {unit} (need {MIN_PERIODS[key]})'
        else:
            # over every covered period, with the unmeasured ones at the least they used: the real percentile is not below
            # that, and a limit taken from the measured ones alone may already have been broken
            pv = max(percentile(vals, pct), percentile(vals + least[key], pct))
            if pv <= 0 and unknown:  # only the quiet periods could be measured: that is not a 0 of use
                d['reason'] = f'unknown: {unknown} {unit} have unknown usage and the measured ones show 0'
                detail.append(d)
                continue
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
    from . import refresh  # it loads the readers of the agents' files

    home, now = sources.hermes_home(args.home), time.time()
    cfg, notes = sources.load_config(home), {}
    budgets, detail = suggest(home, args.profile, now, args.days, args.percentile, args.headroom, cfg.get('multipliers') or {},
                              notes)
    path, written = _target(home), None
    code = 0 if budgets else gate.CONFIG
    late = refresh.missing(refresh.behind(args))
    if args.write and budgets and late:  # the file is what `check` goes by from now on
        print(f'tokenscope budgets: not written: {late}', file=sys.stderr)
        code = gate.CONFIG
    elif args.write and budgets:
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
    from . import health

    found = health.trust(home, args.profile, now - args.days * 86400)
    if args.json:
        print(json.dumps(dict(label=LABEL, days=args.days, percentile=args.percentile, headroom=args.headroom,
                              budgets=budgets, rules=detail, written=written, data_trust=found, **notes), indent=2))
        return code
    if warn := health.line(found):
        print(warn)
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
    if notes['not_recorded_profiles']:
        print(f'  periods before a record began are not used: {", ".join(notes["not_recorded_profiles"])}')
    print(f'  {sources.left_out_text(notes["failed_calls_left_out"], notes["other_attempts_left_out"])}')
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
