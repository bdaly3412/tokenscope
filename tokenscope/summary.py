"""today / week summary, context meter and digest metrics. Report-only; weighted numbers are proxy, not billing."""

import datetime
import time
from collections import defaultdict

from . import codex, modelcaps
from .attrib import _weighted_total, least, pct_text, period_text, projects_report, tools_report, used_text, waste_report, waste_size, weighted_bounds, windows_report
from .diagnose import DEFAULT_WEIGHTS, LABEL, usage_known
from .diagnose import weighted as _weighted
from .measure import add, answered, model_of, pct_range, pct_range_text, percent, plural, public, share_text
from .sources import (NO_SIZE, change_coverage, latest_contexts, load_attempts, load_config, load_outputs, load_sessions,
                      not_checked_text, output_coverage, profile_starts, sid8, unreadable, unrecorded)

CAP = 160_000  # default reference size for the meter; set `cap` in <home>/tokenscope/alert-settings.json
SOON, NOW = 120_000, 150_000
STALE_S = 6 * 3600  # a chat whose last call is older than this is 'idle': shown dimmed, never hot, never recommended


def _shares(d, top):
    total = sum(d.values()) or 1
    return [(k, percent(v, total)) for k, v in sorted(d.items(), key=lambda kv: -kv[1])[:top]]


def _weigh(rows, meta, multipliers=None):
    by = dict(model=defaultdict(float), profile=defaultdict(float))
    for r in rows:
        if not usage_known(r):  # unknown is not zero: left out here, counted by the caller
            continue
        w = _weighted_total(r, DEFAULT_WEIGHTS, multipliers, meta)
        by['model'][model_of(r, meta) or 'unknown'] += w
        by['profile'][r['profile']] += w
    return by


def calendar_bounds(days, now):
    """(start of this local calendar day/week, start of the previous one). Week starts Monday, local time."""
    d = datetime.datetime.fromtimestamp(now)
    day = d.replace(hour=0, minute=0, second=0, microsecond=0)
    if days > 1:
        day -= datetime.timedelta(days=d.weekday())
    return day.timestamp(), (day - datetime.timedelta(days=7 if days > 1 else 1)).timestamp()


def build(home, only=None, days=1, now=None, home_dir=None, calendar=False, multipliers=None, light=False, scope_sessions=False):
    now = now or time.time()
    cfg = load_config(home)
    mult = {**(cfg.get('multipliers') or {}), **(multipliers or {})}  # explicit multipliers win over limits.json
    if calendar:  # local calendar day/week so far vs the same elapsed span of the previous one
        start, pstart = calendar_bounds(days, now)
        pend = pstart + (now - start)
    else:
        start, pstart, pend = now - days * 86400, now - 2 * days * 86400, now - days * 86400
    week = now - 7 * 86400  # `windows` always looks back that far, so one read serves both
    loaded = load_attempts(home, only, since=pstart if light else min(pstart, week))  # what was used, so failed attempts too
    rows = [r for r in loaded if r['started_at'] >= pstart]
    # a rolling window is (start, now], as in `windows` and `check`; a calendar day begins with its midnight, as in `trend`
    begun = (lambda t: t >= start) if calendar else (lambda t: t > start)
    cur = [r for r in rows if begun(r['started_at'])]
    prev = [r for r in rows if pstart <= r['started_at'] <= pend and not begun(r['started_at'])]
    meta = load_sessions(home, only if scope_sessions else None, rows=rows)  # scope_sessions: session metadata stays inside `only`
    results, read = ([], None) if light else load_outputs(home, only, since=start)  # light: the caller wants no tools/waste
    by = _weigh(cur, meta, mult)
    proj = projects_report(cur, meta, home_dir=home_dir, top=None, multipliers=mult)
    named = sorted((p for p in proj['projects'] if p['weighted'] is not None), key=lambda p: -p['weighted'])  # shares of known usage
    tools = dict(tools=[]) if light else tools_report(results, top=3)
    waste = dict(findings=[]) if light else waste_report(cur, results)  # as `waste` does: it keeps the answered calls
    total = sum(by['model'].values())
    ptotal = sum(_weighted_total(r, DEFAULT_WEIGHTS, mult, meta) for r in prev if usage_known(r))
    unknown, punknown = sum(not usage_known(r) for r in cur), sum(not usage_known(r) for r in prev)
    sizes = [prompt_size(r) for r in cur if r['kind'] == 'main' and answered(r)]
    span, pspan = (add(weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta) for r in rs) for rs in (cur, prev))
    # A period that began before a profile's first row is only partly recorded. Comparing it with a whole one would
    # report growth that is only the ledger filling up.
    starts = profile_starts(home, only)
    first = min(starts.values(), default=None)
    later = {r['profile'] for r in cur}
    uncovered, silent = change_coverage(starts, {r['profile'] for r in prev}, later, pstart)
    covered = first is not None and first <= start and not unrecorded(starts, later, start)
    prev_covered = first is not None and first <= pstart and not uncovered
    unweighed = {r['profile'] for r in cur} - set(by['profile'])
    out = dict(label=LABEL, days=days, calendar=calendar, calls=len(cur),
                failed_calls=sum(r['outcome'] == 'failed' for r in cur),
                weighted_bounds=public(span),
                profiles_of_unknown_usage=sorted(unweighed),  # made calls, but none that can be weighed: not in by_profile
                weighted=None if cur and unknown == len(cur) else round(total),  # all calls unknown: unknown, not 0
                unknown_usage_calls=unknown, prev_unknown_usage_calls=punknown,
                prev_weighted=round(ptotal) if prev and punknown < len(prev) else None,
                # a change computed over partly unknown periods could be an artefact of what went unreported
                change_pct=round(100 * (total - ptotal) / ptotal) if ptotal and prev_covered and not unknown and not punknown else None,
                covered=covered, prev_covered=prev_covered,  # False: the ledger starts inside the period
                change_pct_bounds=pct_range(pspan, span) if ptotal and prev_covered else None,  # what every possible value of the missing usage agrees on
                uncovered_profiles=uncovered, silent_profiles=silent,
                share_basis='known usage' if unknown else 'total',  # of by_model, by_profile and by_project
                by_model=_shares(by['model'], 3), by_profile=_shares(by['profile'], 3),
                by_project=[(p['project'], p['weighted']) for p in named[:3]],
                truncated=dict(by_model=len(by['model']) > 3, by_profile=len(by['profile']) > 3, by_project=len(proj['projects']) > 3),
                tools=tools['tools'], waste=waste['findings'], waste_unknown_calls=waste.get('unknown_cache_write_calls', 0),
                # no main call is 0; main calls that all reported nothing are unknown
                top_context=max((n for n in sizes if n is not None), default=None if sizes else 0),
                windows=[] if light else windows_report([r for r in loaded if r['started_at'] >= week], now,
                                                        multipliers=mult, meta=meta, route_limits=cfg.get('routes'))['routes'])
    if not light:  # as `waste` says it: without this an empty list reads as good news
        out['tool_output'] = output_coverage(cur, read)
    return out


NOT_ALL_CHECKED = 'no waste finding in what was read; tool output was not all checked'


def first_action(d):
    """One rule-based line; ranks candidate fixes by token volume (not dollars). `d`: build(), or its `waste`, `by_model`,
    `share_basis` and `waste_unknown_calls`. A share of known usage may be any smaller share of the total, so none is tested."""
    best = max(d['waste'], key=lambda f: f['tokens'], default=None)
    if best:
        return f"{best['kind'].replace('_', ' ')} ({waste_size(best)}, worst: {best['worst']}): {best['fix']}"
    if (d.get('tool_output') or {}).get('not_checked'):
        return NOT_ALL_CHECKED
    if d['by_model'] and d['by_model'][0][1] >= 50 and d.get('share_basis') != 'known usage':  # usage share alone is no evidence for a model change (optimise R05)
        model, pct = d['by_model'][0]
        if len(d['by_model']) > 1 and d['by_model'][1][1] == pct:
            return (f"{model} and {d['by_model'][1][0]} are level at {share_text(pct / 100)} of weighted use each; usage share alone does not "
                    'justify a model change (record outcomes, then run `tokenscope optimise`)')
        return (f'{model} is {share_text(pct / 100)} of weighted use; usage share alone does not justify a model change '
                '(record outcomes, then run `tokenscope optimise`)')
    if d.get('waste_unknown_calls'):
        return (f"no waste finding in what was reported; {d['waste_unknown_calls']:,} calls did not report cache writes, "
                'so idle rebuilds may be missing')
    return 'no waste finding in this period; nothing to change first'


def render(d, name):
    f = lambda xs: ', '.join(f'{k} {share_text(v / 100)}' for k, v in xs) or 'n/a'
    span = ('this local day so far' if d['days'] == 1 else 'this local week so far (Mon start)') if d.get('calendar') else f"last {d['days']}d"
    chg = (f"{d['change_pct']:+d}% vs same span of previous period" if d.get('calendar') else
           f"{d['change_pct']:+d}% vs previous {d['days']}d") if d['change_pct'] is not None else (
        f"no change figure: the ledger does not cover all of the previous period ({', '.join(d['uncovered_profiles'])} not recorded)"
        if d.get('uncovered_profiles') else
        f"some usage unknown: change is {pct_range_text(d['change_pct_bounds'])}" if (d.get('change_pct_bounds') or [-100])[0] > -100 else
        'no change figure: the ledger does not cover all of the previous period' if d['prev_weighted'] is not None and d.get('prev_covered') is False else
        'no change figure: some calls have unknown usage' if d.get('unknown_usage_calls') or d.get('prev_unknown_usage_calls')
        else 'no previous period')
    if d.get('silent_profiles'):
        chg += f"; no calls from {', '.join(d['silent_profiles'])} this period (stopped, or not recording)"
    wt = period_text(d['weighted'], d.get('unknown_usage_calls'), d['weighted_bounds'])
    cov = d.get('tool_output') or dict(status='checked', not_checked=[])
    none = dict(not_checked='not checked', partial='none found in what was read').get(cov['status'], 'none found')
    lines = [f"tokenscope {name}: {span}, {plural(d['calls'], 'call')}, {wt} weighted units"
             + (f" ({plural(d['unknown_usage_calls'], 'call')} with unknown usage"
                + (f", {d['failed_calls']:,} failed" if d.get('failed_calls') else '') + ')' if d.get('unknown_usage_calls') else '')
             + " "
             f"({d['label']}), {chg}",
             f"model:   {f(d['by_model'])}", f"profile: {f(d['by_profile'])}",
             f"project: {f([(k, percent(v, d['weighted'] or 0)) for k, v in d['by_project']])}",
             'tool re-read (est. tokens): ' + (', '.join(f"{t['tool']} {least(t, 'reread_tokens')}" for t in d['tools'])
                                                 or ('not checked' if cov['status'] == 'not_checked' else 'n/a'))]
    lines += [f"waste:   {w['kind']} x{w['count']} = {waste_size(w)}" for w in d['waste'][:3]] or [f'waste:   {none}']
    if d.get('waste_unknown_calls'):
        lines[-1] += f" ({plural(d['waste_unknown_calls'], 'call')} did not report cache writes: rebuilds may be missing)"
    if cov['not_checked']:
        lines.append(not_checked_text(cov))
    for route, w in d['windows'].items():
        if all(w[k]['limit'] == 'unknown' for k in ('5h', 'week')):  # no known limit: no budget text, show use vs own 7d peak
            def peak(k):  # peak_in_data is the highest rolling window total inside the loaded 7-day data, not an all-time peak
                return 'no peak data' if w[k]['pct_of_peak'] == 'unknown' else f"{pct_text(w[k], 'pct_of_peak')} of its peak {k} total in the last 7d of data"
            # only 7 days are loaded, so the rolling-week peak is that same week: no peak comparison is claimed for it
            lines.append(f"window:  {route}: 5h {used_text(w['5h'])} = {peak('5h')}, "
                         f"week {used_text(w['week'])} (only 7d of data loaded: no weekly peak comparison) (limits unknown)")
            continue
        lines.append(f"window:  {route}: 5h {used_text(w['5h'])} (limit {w['5h']['limit']}), "
                     f"week {used_text(w['week'])} (limit {w['week']['limit']}); "
                     f"background budget used 5h {pct_text(w['5h'], 'background_budget_pct')} "
                     f"week {pct_text(w['week'], 'background_budget_pct')}")
    lines.append('FIRST: ' + first_action(d))
    return '\n'.join(lines)


def prompt_size(row):
    """Total prompt tokens of one call. The ledger's input_tokens is already uncached + cache_read + cache_write
    (core._usage), so this is NOT the uncached part; adding the cache columns again would double-count.
    None when the call reported none, or 0: no prompt is empty, so a source that says 0 did not count it."""
    return row['input_tokens'] or None


def limits(home):
    """Meter cap and hand-off thresholds: the root's alert-settings.json (`tokenscope alert --cap/--soon/--now`),
    else the defaults above."""
    from pathlib import Path

    from .alert import settings  # lazy: alert imports this module

    s = settings(Path(home) / 'tokenscope')
    return dict(cap=s['cap'], soon=s['soon'], now=s['now'])


def ctx_status(tokens, lim=None):
    lim = lim or dict(soon=SOON, now=NOW)
    return 'handoff now' if tokens >= lim['now'] else 'handoff soon' if tokens >= lim['soon'] else 'ok'


def _chat(row, now=None, lim=None):
    lim = lim or dict(cap=CAP, soon=SOON, now=NOW)
    ctx, cap = prompt_size(row), lim['cap']
    out = dict(status=ctx_status(ctx, lim), context_tokens=ctx, cap=cap, pct=round(100 * ctx / cap), session=sid8(row['session_id']),
               profile=row['profile'], started_at=row['started_at'])
    if now is not None:
        out['age_s'] = max(0, round(now - row['started_at']))
        if out['age_s'] > STALE_S:
            out['status'] = 'idle'
    return out


def _limits_for(row, lim, windows):
    """(cap, soon, now, where the cap is from) for one call. Hermes profiles keep the meter's own numbers. Another agent's
    cap is its model's size where one is recorded, never a guess, with the hand-off points at the same share of it."""
    source = 'default' if lim['cap'] == CAP else 'setting'
    agent = row['profile'].removeprefix('agent:')
    if agent != row['profile']:
        size, source_of_size = windows['set'].get(row['model']), 'model'
        if not size and agent == 'codex':
            size, source_of_size = codex.context_windows(codex.default_dir(), row['session_id']).get(row['model']), 'recorded'
        if size:
            return dict(cap=size, soon=size * lim['soon'] // lim['cap'], now=size * lim['now'] // lim['cap']), source_of_size
    return lim, source


def context_chats(home, only=None, now=None, limit=3, unread=None):
    """The latest main chat of each ledger: at most `limit` Hermes profiles, and every other agent. Fresh chats come first
    (the `default` profile, the hub chat, pinned first and flagged main=True, then by recency); idle chats (last call >
    STALE_S ago, status 'idle') follow, so an old chat never leads. A ledger with no readable size goes into `unread`
    (a list) as dict(profile, reason, started_at, age_s) instead. Session ids are sid8 only."""
    now = now or time.time()
    lim, windows = limits(home), dict(set=modelcaps.load(home)['explicit'])
    chats = []
    for row, why in latest_contexts(home, only):
        why = why or (NO_SIZE if prompt_size(row) is None else None)
        if why:
            if unread is not None:
                unread.append(dict(profile=row['profile'], reason=why, started_at=row['started_at'],
                                   age_s=max(0, round(now - row['started_at']))))
            continue
        own, source = _limits_for(row, lim, windows)
        chats.append(dict(_chat(row, now, own), main=row['profile'] == 'default', cap_source=source,
                          handoff_soon=own['soon'], handoff_now=own['now']))
    chats.sort(key=lambda c: (c['status'] == 'idle', not c['main'], -c['started_at']))
    hermes = [c for c in chats if not c['profile'].startswith('agent:')][:limit]
    return [c for c in chats if c['profile'].startswith('agent:') or c in hermes]


def context_meter(home, only=None, now=None):
    """The newest of ``context_chats``, with all of them and the ledgers that could not be read beside it. Unknown when
    the newest call of a chat reported no size: an older reading is not the current one."""
    unread = []
    chats = context_chats(home, only, now, unread=unread)
    last = max(chats, key=lambda c: c['started_at'], default=None)
    if not last or any(u['reason'] == NO_SIZE and u['started_at'] > last['started_at'] for u in unread):
        last = dict(status='unknown', context_tokens=None, cap=limits(home)['cap'], pct=None, session=None)
    return dict(last, chats=chats, unread=unread)


def digest_metrics(home, only, days, now):
    """Pinned-baseline metrics: same definitions every run so before/after diffs are comparable."""
    # full local calendar days only: the last `days` days ending at local midnight today (today is partial, excluded)
    end_day = datetime.datetime.fromtimestamp(now).date()
    first = end_day - datetime.timedelta(days=days)
    start = datetime.datetime.combine(first, datetime.time()).timestamp()
    end = datetime.datetime.combine(end_day, datetime.time()).timestamp()
    rows = [r for r in load_attempts(home, only, since=start) if r['started_at'] < end]
    day, day_calls = defaultdict(float), defaultdict(int)
    prof = defaultdict(lambda: dict(weighted=0.0, calls=0, unknown_usage_calls=0))
    for r in rows:
        d = datetime.datetime.fromtimestamp(r['started_at']).date()
        day_calls[d] += 1
        prof[r['profile']]['calls'] += 1
        if not usage_known(r):  # unknown is not zero: counted, never summed as 0
            prof[r['profile']]['unknown_usage_calls'] += 1
            continue
        w = sum(_weighted(r, DEFAULT_WEIGHTS).values())
        day[d] += w
        prof[r['profile']]['weighted'] += w
    # a day (or profile) with calls but none of known usage is None; a day with no calls is 0 only when every profile's
    # record reaches it (on or after the local day of its first row), else None: not covered is unknown, not zero.
    starts = profile_starts(home, only)
    first_covered = max((datetime.datetime.fromtimestamp(t).date() for t in starts.values()), default=None)
    daily, uncovered = [], 0
    for i in range(days):
        d = first + datetime.timedelta(days=i)
        if d in day:
            daily.append(day[d])
        elif day_calls.get(d):
            daily.append(None)
        elif first_covered is None or d <= first_covered:  # a record starts within that day
            daily.append(None)
            uncovered += 1
        else:
            daily.append(0.0)
    known = [x for x in daily if x is not None]
    unknown_usage_calls = sum(v['unknown_usage_calls'] for v in prof.values())
    rnd = lambda f, xs: round(f(xs)) if xs else None
    return dict(label=LABEL, multipliers='none (default weights only)', start=start, end=end, days=days, calls=len(rows),
                unknown_usage_calls=unknown_usage_calls, uncovered_days=uncovered,
                record_start=starts,  # per profile, for diff_metrics: who was recorded for the whole period
                selected=sorted(only) if only else None,  # the profiles asked for; None = all of them
                **({'unreadable_ledgers': lost} if (lost := unreadable(home, only, start)) else {}),
                weighted=None if not known or (rows and len(rows) == unknown_usage_calls) else round(sum(known)),
                daily_min=rnd(min, known), daily_max=rnd(max, known),
                profiles={k: dict(weighted=None if v['unknown_usage_calls'] == v['calls'] else round(v['weighted']),
                                  calls=v['calls'], unknown_usage_calls=v['unknown_usage_calls'])
                          for k, v in sorted(prof.items())})


def _recorded(doc, profile):
    """Was `profile` recorded from the start of this digest's period? A baseline pinned before the digest said so counts
    as recorded for the profiles it lists."""
    if 'record_start' not in doc or 'uncovered_days' not in doc:
        return profile in doc['profiles']
    return not unrecorded(doc['record_start'], [profile], doc['start'])


def diff_metrics(base, cur):
    """Compare weighted units per covered day over every profile both digests looked at; report interval of the baseline
    days. A profile is in the figure whatever it reported: missing usage, a profile not recorded for either whole period,
    or an unreadable ledger withhold the change figure and are named. A side with missing usage or an unreadable ledger
    also has no per-day figure or daily range: what is left of it covers less than the other side."""
    active_b, active_c = set(base['profiles']), set(cur['profiles'])
    # a digest looked at the profiles it was asked for; one it could have seen and did not list had no calls
    looked = lambda d, p: p in d['profiles'] or d.get('selected') is None or p in d['selected']
    included = sorted(p for p in active_b | active_c if looked(base, p) and looked(cur, p))
    sides = [[d['profiles'].get(p, dict(weighted=0, calls=0, unknown_usage_calls=0)) for p in included] for d in (base, cur)]
    unknown = [p for p, x, y in zip(included, *sides) if x['weighted'] is None or y['weighted'] is None]
    both = active_b & active_c
    common = [p for p in included if p in both and p not in unknown]
    partly = [p for p, x, y in zip(included, *sides)
              if p not in unknown and (x.get('unknown_usage_calls') or y.get('unknown_usage_calls'))]
    # everyone with calls now must have been recorded for both periods; a silent profile is named, not decided
    uncovered = [p for p in included if p in active_c and not (_recorded(base, p) and _recorded(cur, p))]
    ub, uc = base.get('uncovered_days', 0), cur.get('uncovered_days', 0)

    def short(doc, figures):
        return bool(doc.get('unreadable_ledgers')) or any(
            x['weighted'] is None or x.get('unknown_usage_calls') for x in figures)

    def per_day(doc, side, skipped):
        n = doc['days'] - skipped
        return sum(x['weighted'] for x in side) / n if n and side and not short(doc, side) else None

    def daily_range(doc):  # taken over every profile of the digest, so also none when some of them are not compared
        comparable = not short(doc, doc['profiles'].values()) and set(doc['profiles']) <= set(included)
        return [doc['daily_min'], doc['daily_max']] if comparable else [None, None]

    b, c = per_day(base, sides[0], ub), per_day(cur, sides[1], uc)
    lost = sorted(set(base.get('unreadable_ledgers', ())) | set(cur.get('unreadable_ledgers', ())))
    return dict(common_profiles=len(common), excluded=sorted((active_b | active_c) - set(included)),
                unknown_usage_profiles=unknown, uncovered_days=[ub, uc],
                uncovered_profiles=uncovered, silent_profiles=sorted(active_b.intersection(included) - active_c),
                baseline_unknown_usage_calls=sum(x.get('unknown_usage_calls', 0) for x in sides[0]),
                current_unknown_usage_calls=sum(x.get('unknown_usage_calls', 0) for x in sides[1]),
                baseline_per_day=None if b is None else round(b), current_per_day=None if c is None else round(c),
                # a profile with some calls of unknown usage is a lower bound on that side: no change figure from those
                partly_unknown_profiles=partly,
                change_pct=round(100 * (c - b) / b)
                if b and c is not None and not (ub or uc or partly or unknown or uncovered or lost) else None,
                baseline_daily_range=daily_range(base), current_daily_range=daily_range(cur))
