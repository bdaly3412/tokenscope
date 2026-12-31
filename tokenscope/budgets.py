"""`tokenscope budgets suggest|show`: propose a budgets.json for `tokenscope check` from your own history.

Observed values come from the same helpers `gate.evaluate` uses (gate.rebuild_count / waste_tokens), per rolling period ending at
now, now - span, now - 2 span, ... A ledger keeps calls for a week by default, so for weighted units per day and week the daily
history can say more. It holds sums of UTC days, so those periods are whole UTC days up to yesterday. A rule has one kind of
period, never both: a call is in one of them at most (docs/outcomes.md). Weighted units are a proxy, not billing. The only write
is `suggest --write` to <home>/tokenscope/budgets.json (explicit opt-in, never overwrites without --force).
"""

import bisect
import json
import math
import sys
import time
from decimal import ROUND_CEILING, Decimal
from fractions import Fraction
from pathlib import Path

from . import attrib, core, export, gate, history, sources
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .measure import add, answered, silent_writers

MIN_PERIODS = {'max_weighted_5h': 7, 'max_weighted_day': 7, 'max_weighted_week': 2,
               'max_cache_rebuilds_per_day': 7, 'max_waste_tokens_per_day': 7}
SPAN = {'max_weighted_5h': 5 * 3600, 'max_weighted_day': 86400, 'max_weighted_week': 7 * 86400,
        'max_cache_rebuilds_per_day': 86400, 'max_waste_tokens_per_day': 86400}
UNIT = {'max_weighted_5h': '5h periods', 'max_weighted_week': 'weeks'}
STORED_DAYS = {'max_weighted_day': 1, 'max_weighted_week': 7}  # rules whose value a day of the daily history holds, and its UTC days
ROLLING, UTC_DAYS = 'rolling', 'utc_days'  # what the periods of a rule are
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


def observe(home, only, now, days, multipliers=None, notes=None, more=None):
    """{key: (values of covered known periods, excluded_uncovered, excluded_unknown)}, from answered calls only. `check`
    also counts failed attempts, but leaving out every period with one would drop the busiest periods and bias the
    suggested limit down. A period with unanswered attempts only is unknown, not 0.

    The periods are rolling ones from the ledger, or for STORED_DAYS whole UTC days where the daily history gives more of them.
    `notes` receives the profiles not recorded for some period, how many attempts were left out and the days taken from the history;
    `more`, a dict, {key: dict(floors: what each period counted in excluded_unknown surely used, ...)}: see _rolling and _utc_days."""
    first = history.day_of(now) - int(days)
    loaded = [r for r in sources.load_attempts(home, only, since=first * history.DAY) if r['started_at'] <= now]
    every = [r for r in loaded if r['started_at'] >= now - days * 86400]
    starts, meta = sources.profile_starts(home, only), sources.load_sessions(home)
    found, past = _rolling(home, only, now, days, every, starts, meta, multipliers), None
    if any(found[k]['uncovered'] for k in STORED_DAYS):
        past = history.past_days(home, only, loaded, starts, first, now, meta, multipliers, gaps=True)
    used_days = {}
    for key, stored in _utc_days(past, first, now, multipliers, meta).items() if past and past['days'] else ():
        if len(stored['vals']) > len(found[key]['vals']):
            found[key], used_days = dict(stored, busiest=_busiest(loaded, SPAN[key], multipliers, meta)), past['days']
        elif len(found[key]['vals']) < MIN_PERIODS[key]:  # what holds the record of days back is what holds this rule back
            found[key].update({k: stored[k] for k in ('starts', 'used', 'marked', 'short', 'end')})
    if notes is not None:
        _, failed, other = sources.split_answered(past['rows'] if used_days else every)
        notes.update(not_recorded_profiles=sorted(set().union(*(f['short'] for f in found.values()))), failed_calls_left_out=failed,
                     other_attempts_left_out=other, daily_history=used_days, daily_history_ends=past['ends'] if past else {})
    if more is not None:
        more.update(found)
    return {k: (f['vals'], f['uncovered'], len(f['floors'])) for k, f in found.items()}


def _found(basis, end, starts, used):
    """What is known of one rule: when its newest period ends, values, periods not covered, the least of each unknown one, the profiles
    whose record is too short, the ones with calls and when their records begin, why days are marked in the history, the agents whose
    tool output was not read, and _busiest."""
    return dict(basis=basis, end=end, vals=[], uncovered=0, floors=[], short=set(), starts=starts, used=used, marked={}, unread=set(), busiest=None)


def _rolling(home, only, now, days, every, starts, meta, multipliers):
    """{key: _found} for the periods (now - span, now], (now - 2 span, now - span], ... of the calls in the ledger."""
    rows = [r for r in every if answered(r)]
    used = {r['profile'] for r in every}
    # a period must be recorded for everyone with calls in this history; with no calls at all, for the ledger
    start = max((starts[p] for p in used if p in starts), default=min(starts.values(), default=None))
    w = sorted(((r, attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows),
               key=lambda x: x[0]['started_at'])
    times, silent = [r['started_at'] for r, _ in w], silent_writers(rows)
    lost = sorted(r['started_at'] for r in every if not answered(r))
    results, read = None, None
    out = {}
    for key, span in SPAN.items():
        f = out[key] = _found(ROLLING, now, starts, used)
        for k in range(int(days * 86400 // span)):
            end = now - k * span
            if start is None or end - span < start:
                f['uncovered'] += 1
                f['short'].update(sources.unrecorded(starts, used, end - span))
                continue
            part = w[bisect.bisect_right(times, end - span):bisect.bisect_right(times, end)]  # (end - span, end]
            if not part and bisect.bisect_right(lost, end) > bisect.bisect_right(lost, end - span):
                f['floors'].append(0)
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
                unread = sources.output_coverage([r for r, _ in part], read)['not_checked']
                f['unread'].update(unread)
                v = None if any(unseen) or unread else floor
            if v is None:
                f['floors'].append(floor)
            else:
                f['vals'].append(v)
    return out


def _utc_days(past, first, now, multipliers, meta):
    """{key: _found} of STORED_DAYS for whole UTC days, the last one yesterday: from the ledger where it holds all calls of a day, else
    from the daily history (`past`: history.past_days with its gaps). Both are cut at midnight, so no call is in two periods."""
    today, begins = history.day_of(now), past['starts']
    marked = {}  # day: {why it is not wholly recorded: least units}, per profile
    for p, bad in past['gaps'].items():
        for d, (why, least) in bad.items():
            marked.setdefault(d, {})[p] = why, least
    calls, lost = {}, set()
    for r in past['rows']:
        d = history.day_of(r['started_at'])
        if first <= d < today and r['profile'] not in marked.get(d, ()):
            if answered(r):
                calls.setdefault(d, []).append((attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta),
                                                attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta)[0]))
            else:
                lost.add(d)
    # one whose history cannot be used, and that has no call in the ledger, is not known to have been idle
    used = {r['profile'] for r in past['rows']} | {p for bad in marked.values() for p in bad} | {p for p in past['ends'] if p not in begins}
    start = max((begins.get(p, math.inf) for p in used), default=min(begins.values(), default=math.inf))
    out = {}
    for key, n in STORED_DAYS.items():
        f = out[key] = _found(UTC_DAYS, today * history.DAY, begins, used)
        for k in range((today - first) // n):
            since = today - (k + 1) * n
            if start > since * history.DAY:
                f['uncovered'] += 1
                f['short'].update(sources.unrecorded(begins, used, since * history.DAY))
                continue
            period = range(since, since + n)
            part, bad = [x for d in period for x in calls.get(d, ())], [m for d in period for m in marked.get(d, {}).values()]
            for why, _ in bad:
                f['marked'][why] = f['marked'].get(why, 0) + 1
            if bad or any(v is None for v, _ in part) or not part and lost.intersection(period):
                f['floors'].append(sum(least for _, least in bad) + sum(lo for _, lo in part))
            else:
                f['vals'].append(sum(v for v, _ in part))
    return out


def _busiest(rows, span, multipliers, meta):
    """The largest total `check` could have seen in the calls still in the ledger: dict(weighted: least units, every attempt counted, that
    some `span` seconds used, until: when they ended). None without calls. A limit from whole days says nothing about it."""
    spans = sorted((r['started_at'], attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta)[0]) for r in rows)
    most, total, i = None, 0.0, 0
    for t, lo in spans:
        total += lo
        while spans[i][0] <= t - span:
            total -= spans[i][1]
            i += 1
        if most is None or total > most[0]:
            most = total, t
    return most and dict(weighted=round(most[0], 2), until=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(most[1])))


def _plural(n, unit):
    return f'{n} {unit[:-1] if n == 1 else unit}'


def _advice(home, key, f, days):
    """What holds a rule without enough history back, and what the user can do about it."""
    need, span, unit = MIN_PERIODS[key], SPAN[key], UNIT.get(key, 'days')
    if int(days * 86400 // span) < need:
        return f'--days {days} has room for {_plural(int(days * 86400 // span), unit)}: ask for --days {math.ceil(need * span / 86400)} or more'
    if not f['used'] and not f['starts']:
        return 'no call is recorded yet: `tokenscope health` shows what each agent records'
    said = []
    blocked = sorted(p for p in f['used'] if f['starts'].get(p, math.inf) > f['end'] - need * span)
    keeps, folders = history.keeps(home, blocked) if blocked else {}, dict(sources.profile_dirs(Path(home), blocked)) if blocked else {}
    for p in blocked:
        keep, begin = keeps.get(p, (None,))[0], f['starts'].get(p)
        short = keep is not None and keep <= need * span  # its ledger never holds enough periods, however long it is in use
        kept = short and f'the ledger of {p} keeps calls for {round(keep / 86400, 1):g} days'
        stored = history.path_of(folders[p] / 'tokenscope' / 'ledger.sqlite3').is_file() if p in folders else False
        if short and key not in STORED_DAYS:
            said.append(f'{kept}, and the daily history has no such figure: keep them longer ({core.RETENTION}={(need + 1) * span} or more, '
                        'set where the agent runs), or set this limit yourself')
        elif short and not stored:
            said.append(f'{kept}, and there is no daily history beside it to go on from: run `tokenscope history update`, at least weekly if '
                        'nothing else updates it')
        elif p in f['lost']:
            said.append(f"{p}: the daily history goes back no further. {f['lost'][p]}")
        elif begin is None:
            said.append(f'when the record of {p} begins is not known')
        else:
            whole = math.ceil(begin / 86400)
            said.append(f'{p} is wholly recorded from {history.day_text(whole)} on: enough at the earliest on '
                        f'{history.day_text(whole + math.ceil(need * span / 86400))}')
    if blocked and (rest := sorted(f['used'] - set(blocked))):
        said.append(f"or leave {'it' if len(blocked) == 1 else 'them'} out, here and in `check`: {' '.join(f'--profile {p}' for p in rest)}")
    if f['marked']:
        said.append('the daily history marks days as not wholly recorded (' + '; '.join(sorted(f['marked'])) + '), and later days will do')
    elif f['unread']:
        said.append(f"the tool output of {', '.join(sorted(f['unread']))} was not all read, and without it the waste of a day is not known")
    elif f['floors']:
        what = 'their cache writes' if key == 'max_cache_rebuilds_per_day' else 'all that waste is counted from' if key == 'max_waste_tokens_per_day' else 'their usage'
        said.append(f"in {_plural(len(f['floors']), unit)} some calls did not report {what}: `tokenscope health` shows which agent")
    return '; '.join(said) or None


def suggest(home, only, now, days, pct, headroom, multipliers=None, notes=None):
    """(budgets dict in load_budgets' schema, per-rule detail list)."""
    budgets, detail, notes, more = {}, [], {} if notes is None else notes, {}
    for key, (vals, uncovered, unknown) in observe(home, only, now, days, multipliers, notes, more).items():
        f = dict(more[key], lost=notes['daily_history_ends'])
        d = dict(key=key, periods_used=len(vals), excluded_not_covered=uncovered, excluded_unknown=unknown,
                 percentile_value=None, limit=None, reason=None, advice=None, periods=f['basis'], busiest_rolling=f['busiest'],
                 not_recorded_profiles=sorted(f['short']))
        unit = UNIT.get(key, 'days')
        if len(vals) < MIN_PERIODS[key]:
            d['reason'] = f'not enough history: {len(vals)} covered {unit} (need {MIN_PERIODS[key]})'
            d['advice'] = _advice(home, key, f, days)
        else:
            # over every covered period, with the unmeasured ones at the least they used: the real percentile is not below
            # that, and a limit taken from the measured ones alone may already have been broken
            pv = max(percentile(vals, pct), percentile(vals + f['floors'], pct))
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
                           limit=None, reason=f'not suggested: {why}', advice=None, periods=None, busiest_rolling=None))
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
    earlier = dict(earlier='only the rules that say UTC days count earlier ones, from the daily history') if notes['daily_history'] else {}
    if warn := health.line(found, **earlier):
        print(warn)
    print(f'tokenscope budgets suggest: weighted units are a proxy, not billing ({LABEL})')
    print(f'history: last {args.days} days, p{args.percentile:g} of the periods x {args.headroom:g} headroom, rounded up to 2 significant '
          'figures. Rolling periods that end now, unless a rule says UTC days')
    for d in detail:
        utc = d['periods'] == UTC_DAYS
        where = 'the ledger or the daily history' if utc else 'the ledger'
        if d['limit'] is None:
            print(f'  {d["key"]}: no suggestion ({d["reason"]}); {d["excluded_not_covered"]} periods not covered by '
                  f'{where}, {d["excluded_unknown"]} unknown')
            if d['advice']:
                print(f'    {d["advice"]}')
        else:
            print(f'  {d["key"]}: {d["limit"]:,} (p{args.percentile:g} {d["percentile_value"]:,} x {args.headroom:g}; '
                  f'{d["periods_used"]} periods{" of whole UTC days" if utc else ""} used, {d["excluded_not_covered"]} not covered by '
                  f'{where}, {d["excluded_unknown"]} unknown excluded)')
            if (peak := d['busiest_rolling']) and peak['weighted'] > d['limit']:
                print(f'    `check` would have reported a breach of this limit: the {"24 hours" if SPAN[d["key"]] == 86400 else "7 days"} up to '
                      f'{peak["until"]} used at least {peak["weighted"]:,}. A higher --headroom leaves room for that')
    for p, (a, b) in notes['daily_history'].items():
        print(f'  {p}: days {a}..{b} come from the daily history, because their calls have expired')
        if p in notes['daily_history_ends']:
            print(f'  {p}: the daily history goes back no further. {notes["daily_history_ends"][p]}')
    if notes['not_recorded_profiles']:
        print(f'  periods that are not recorded in full are not used: {", ".join(notes["not_recorded_profiles"])}')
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
