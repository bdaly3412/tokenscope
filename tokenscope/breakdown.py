"""models / sessions / trend: read-only breakdowns of ledger rows. Weighted units are a proxy, not billing.
Unknown is not zero: a token sum covers only the rows that reported the field (None when none did)."""

import datetime
import math
import sys
from collections import defaultdict
from pathlib import Path

from . import projects
from .attrib import tree_ids, weighted_bounds, weighted_or_none
from .diagnose import DEFAULT_WEIGHTS, LABEL, _multiplier
from .measure import cache_read_share as _cache_share  # over the calls that reported both; used by mcpserver too
from .measure import (UNBOUNDED, add, answered, cache_write, figure, model_of, pct_range, pct_range_text, percent, plural, public, session_key,
                      session_meta, share_text, shared_ids, silent_writers, span_text, tally, usage_known)
from .sources import change_coverage, sid8

REBUILD_MIN = 30_000  # cache-write tokens that count as a rebuild (diagnose's rebuild_min)
MAX_POINTS = 48  # calls of one session sent to a chart, and as many cache rebuilds beside them
MAX_SIZES = 1000  # sessions sent to a chart, largest prompt first
FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
BARS = '▁▂▃▄▅▆▇█'
MAX_DAYS = 366
ASCII_BARS = '_.-=+*#@'  # when stdout cannot encode BARS
UTC = datetime.timezone.utc


def _model(row, meta):
    return model_of(row, meta) or 'unknown'


def _w(row, meta, mult):
    """Weighted units of a row, None when its usage is unknown (diagnose.usage_known)."""
    return weighted_or_none(row, DEFAULT_WEIGHTS, mult, meta)


def _price(rows, meta, mult):
    """Each row priced once: (_wsum's total, its count of unknown rows, _span's interval)."""
    spans = [weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta) for r in rows]
    ws = [s[0] for r, s in zip(rows, spans, strict=True) if usage_known(r)]  # a known row's interval is one point
    return (sum(ws) if ws or not rows else None), len(rows) - len(ws), add(spans)  # no call is 0, not unknown


def _wsum(rows, meta, mult):
    """(sum over rows with known usage, None when there are rows and none is known; count of unknown rows)."""
    return _price(rows, meta, mult)[:2]


def _span(rows, meta, mult):
    """Interval of the weighted total of rows, whatever they reported (measure.bounds)."""
    return add(weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta) for r in rows)


def _failed(rows):
    return sum(r.get('outcome') == 'failed' for r in rows)


def heaviest(entry):
    """Sort key, heaviest first, by the least an entry can have used. A sum of known usage would rank a session whose cache
    split went unreported below every other one, as if it had used nothing."""
    return -entry['weighted_bounds'][0], -(entry['weighted'] or 0)


def _pct(values, p):
    return round(sorted(values)[max(math.ceil(p * len(values)) - 1, 0)], 3) if values else None


def _sums(rows):
    known = {k: [r[k] for r in rows if r[k] is not None] for k in FIELDS}
    return ({k: sum(v) if v else None for k, v in known.items()},
            {k: len(rows) - len(v) for k, v in known.items()})


def models_report(rows, meta, multipliers=None, recorded=True):
    """`recorded`: whether these profiles have a ledger at all. No call in one is 0 units; without one the use is unknown."""
    groups = defaultdict(list)
    for r in rows:
        groups[_model(r, meta)].append(r)
    total, total_unknown, total_span = _price(rows, meta, multipliers)
    out = []
    for name, rs in groups.items():
        w, w_unknown, span = _price(rs, meta, multipliers)
        sums, unknown = _sums(rs)
        inputs = [r['input_tokens'] for r in rs if r['input_tokens'] is not None]
        lat = [r['ended_at'] - r['started_at'] for r in rs  # response time: other attempts have none
               if answered(r) and r['ended_at'] is not None and r['started_at'] is not None and r['ended_at'] >= r['started_at']]
        out.append(dict(model=name, calls=len(rs), failed_calls=_failed(rs), weighted_bounds=public(span), **sums, unknown_rows=unknown, cache_read_share=_cache_share(rs),
                        weighted=None if w is None else round(w), weighted_unknown_rows=w_unknown,
                        share_pct=percent(w, total, 1) if w is not None and total else None,
                        avg_prompt_tokens=round(sum(inputs) / len(inputs)) if inputs else None,
                        latency_p50_s=_pct(lat, 0.5), latency_p95_s=_pct(lat, 0.95),
                        kinds={k: sum(r['kind'] == k for r in rs) for k in ('main', 'auxiliary')}))
    out.sort(key=heaviest)
    return {'label': LABEL, 'calls': len(rows), 'failed_calls': _failed(rows),
            'weighted_bounds': public(total_span), 'weighted': None if total is None or not rows and not recorded else round(total),
            'weighted_unknown_rows': total_unknown, 'cache_read_share': _cache_share(rows), 'share_basis': 'known usage' if total_unknown else 'total', 'models': out}


def _iso(t):
    return datetime.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _main_model(rs, meta, mult):
    """(the model that used the most, how many others there were). A session can change model, so its first one says little."""
    names = {m for r in rs if (m := model_of(r, meta))}
    if len(names) < 2:
        return next(iter(names), None), 0
    used = dict.fromkeys(sorted(names), 0.0)
    for r in rs:
        if m := model_of(r, meta):
            used[m] += weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta)[0]
    return max(used, key=used.get), len(names) - 1


def _session(key, rs, meta, mult, project, shared, silent):
    sid, m = key[1], session_meta(meta, key, shared)
    last = max(r['ended_at'] or r['started_at'] for r in rs)
    first = min(r['started_at'] for r in rs)
    w, w_unknown, span = _price(rs, meta, mult)
    peaks = [r['input_tokens'] for r in rs if r['input_tokens'] is not None]
    writes = [x for x in (cache_write(r, silent) for r in rs) if x is not None]
    model, others = _main_model(rs, meta, mult)
    return dict(session=sid8(sid), profile=rs[0]['profile'], model=model or (m or {}).get('model') or 'unknown', other_models=others,
                project=project[0] if m else 'unmatched', project_id=project[1], calls=len(rs), failed_calls=_failed(rs),
                weighted_bounds=public(span),
                weighted=None if w is None else round(w), weighted_unknown_rows=w_unknown,
                peak_prompt_tokens=max(peaks, default=None),
                first_call=_iso(first), last_call=_iso(last), duration_s=round(max(last - first, 0), 1),
                cache_rebuilds=sum(x >= REBUILD_MIN for x in writes) if writes else None,
                cache_write_unknown_calls=len(rs) - len(writes),  # above 0, cache_rebuilds is a lower bound
                delegated=bool(m and m['parent']))


def session_entry(key, rows, meta, multipliers=None, *, shared, silent):
    """The entry `sessions_report` has for one session, made of its calls alone. `shared` and `silent` are those of the whole
    ledger. The project is named by itself: see `project_labels`."""
    p = projects.of(meta).project(session_meta(meta, key, shared), Path.home())
    return _session(key, rows, meta, multipliers, (p.name, projects.of(meta).public(p)), shared, silent)


def project_labels(found, meta):
    """{session key: (project name, identifier)} from {session key: its metadata}, two projects of one name told apart."""
    folders = projects.of(meta)
    of = {k: folders.project(m, Path.home()) if m else None for k, m in found.items()}
    shown = projects.labels(p for p in of.values() if p)
    return {k: (shown.get(p.id, p.name), folders.public(p)) if p else ('unmatched', None) for k, p in of.items()}


def _rebuilt(row, silent):
    """Did this call rebuild the cache? None if what it wrote was not reported."""
    wrote = cache_write(row, silent)
    return None if wrote is None else wrote >= REBUILD_MIN


def _profile_calls(rows, silent=()):
    """Bound chart payload per visible session. Keep observed endpoints, the peak and the calls that rebuilt the cache (the
    largest MAX_POINTS of them), never prompt content."""
    ordered = sorted(rows, key=lambda r: r['started_at'])
    last = len(ordered) - 1
    indices = {round(i * last / (MAX_POINTS - 2)) for i in range(MAX_POINTS - 1)} if last >= MAX_POINTS else set(range(last + 1))
    rebuilds = sorted((i for i in range(last + 1) if _rebuilt(ordered[i], silent)), key=lambda i: -ordered[i]['cache_write_tokens'])
    indices.update(rebuilds[:MAX_POINTS])
    indices.add(max(range(last + 1), key=lambda i: ordered[i]['input_tokens'] if ordered[i]['input_tokens'] is not None else -1))
    points = []
    for i in sorted(indices):
        r = ordered[i]
        points.append(dict(call=i + 1, at=_iso(r['started_at']), model=r.get('model'),
                           input=r['input_tokens'], output=r['output_tokens'], read=r['cached_input_tokens'],
                           write=cache_write(r, silent)))
    sums, missing = _sums(rows)
    return dict(points=points, tokens={k: v if not missing[k] else None for k, v in sums.items()},
                cache_share=_cache_share(rows))


def _sizes(sessions):
    """Where every session stands for the size chart: MAX_SIZES of them, largest prompt first, and how many are left out."""
    sized = sorted((s for s in sessions if s['peak_prompt_tokens'] is not None), key=lambda s: -s['peak_prompt_tokens'])
    keep = ('session', 'profile', 'first_call', 'peak_prompt_tokens')
    return dict(sessions=[{k: s[k] for k in keep} for s in sized[:MAX_SIZES]], left_out=len(sized[MAX_SIZES:]),
                size_unknown=len(sessions) - len(sized))


def sessions_report(rows, meta, multipliers=None, top=10, tree=False, home_dir=None, *, profile_calls=False):
    home_dir = home_dir or Path.home()
    by = defaultdict(list)
    for r in rows:
        if r['session_id']:
            by[session_key(r)].append(r)
    shared, folders, silent = shared_ids(by), projects.of(meta), silent_writers(rows)
    found = {key: folders.project(session_meta(meta, key, shared), home_dir) for key in by}
    shown = projects.labels(found.values())
    of = {key: (shown.get(p.id, p.name), folders.public(p)) for key, p in found.items()}
    # calls that name no session belong to none of the rows below; they are part of the total all the same
    loose = [r for r in rows if not r['session_id']]
    w, w_unknown = _wsum(loose, meta, multipliers)
    unattributed = dict(calls=len(loose), weighted=None if w is None else round(w), weighted_unknown_rows=w_unknown,
                        weighted_bounds=public(_span(loose, meta, multipliers)))
    if tree:
        groups = defaultdict(list)
        for key, root in tree_ids(by, meta).items():
            groups[root].append(key)
        out = []
        for root, sids in groups.items():
            rs = [r for s in sids for r in by[s]]
            own = [s for s in sids if root in (s, s[1])]  # the root session itself, when the ledger has rows for it
            lead = own[0] if own else max(sids, key=lambda s: _span(by[s], meta, multipliers)[0])
            root = lead[1] if own else root if isinstance(root, str) else root[1]
            e = _session(lead, rs, meta, multipliers, of[lead], shared, silent)  # root's attributes, summed over the whole tree
            e.update(session=sid8(root), delegated=False, sessions=len(sids), children=len(sids) - bool(own),
                     profile=by[lead][0]['profile'])
            out.append(e)
    elif profile_calls:
        ranked = [(_session(key, rs, meta, multipliers, of[key], shared, silent), rs) for key, rs in by.items()]
        ranked.sort(key=lambda pair: heaviest(pair[0]))
        out = [dict(summary, **_profile_calls(rs, silent)) for summary, rs in ranked[:top]]
        return {'label': LABEL, 'tree': False, 'total_sessions': len(ranked), 'sessions': out, 'sizes': _sizes([s for s, _ in ranked]),
                'unattributed': unattributed}
    else:
        out = [_session(key, rs, meta, multipliers, of[key], shared, silent) for key, rs in by.items()]
    out.sort(key=heaviest)
    return {'label': LABEL, 'tree': tree, 'total_sessions': len(out), 'sessions': out[:top], 'unattributed': unattributed}


def _day(t, local):
    return (datetime.datetime.fromtimestamp(t) if local else datetime.datetime.fromtimestamp(t, UTC)).date()


def sparkline(values):
    """One bar per value; None (a day the ledger does not cover) is a blank, not a zero bar."""
    hi = max((v for v in values if v is not None), default=0)
    return ''.join(' ' if v is None else BARS[round(v / hi * (len(BARS) - 1))] if hi else BARS[0] for v in values)


def _midnight(day, local):
    return datetime.datetime.combine(day, datetime.time(), None if local else UTC).timestamp()


def _by_agent(rows, meta, mult):
    """{profile: its calls and weighted units}; a profile without calls is absent."""
    groups = defaultdict(list)
    for r in rows:
        groups[r['profile']].append(r)
    out = {}
    for name, rs in groups.items():
        w, unknown, span = _price(rs, meta, mult)
        out[name] = dict(calls=len(rs), weighted_bounds=public(span), weighted=None if w is None else round(w), weighted_unknown_rows=unknown)
    return out


def _cache_day(rows, meta, mult, silent):
    """What the calls of a day read from the cache and what they wrote to it again, in tokens and weighted units. A call
    counts for what it says of the two, also when it lacks another counter; one without a prompt size, or whose cache parts are
    larger than its prompt, says nothing. `unknown_calls` did not say what they read, so that is a lower bound when there are any.
    A rebuild shows only in a reported write: `rebuild_unknown_calls` could be one more, and the rebuild figures are None when no
    call could say."""
    fits = [r['input_tokens'] is not None and (r['cached_input_tokens'] or 0) + (r['cache_write_tokens'] or 0) <= r['input_tokens'] for r in rows]
    read = [r for r, ok in zip(rows, fits, strict=True) if ok and r['cached_input_tokens'] is not None]
    flags = [_rebuilt(r, silent) if ok else None for r, ok in zip(rows, fits, strict=True)]
    again, (rebuilds, unsaid) = [r for r, f in zip(rows, flags, strict=True) if f], tally(flags)
    said = lambda v: None if rebuilds is None else v

    def units(rs, field, weight):
        return round(sum(r[field] * DEFAULT_WEIGHTS[weight] * _multiplier(_model(r, meta), mult) for r in rs))
    return dict(read_units=units(read, 'cached_input_tokens', 'cache_read'), rebuilds=rebuilds,
                rebuilt_tokens=said(sum(r['cache_write_tokens'] for r in again)),
                rebuilt_units=said(units(again, 'cache_write_tokens', 'cache_write')),
                unknown_calls=len(rows) - len(read), rebuild_unknown_calls=unsaid)


def trend_report(rows, meta, days=14, now=0, multipliers=None, local=False, *, covered_from, seen=None, detail=False):
    """Daily buckets. `covered_from` is sources.profile_starts ({profile: epoch of its first row}), or one epoch for
    every profile; None or {} means no ledger (required: pass 0 to treat every day as covered). A day without calls
    that some profile's record does not reach is unknown (calls/weighted/tokens None, covered False); one with calls
    keeps them as a lower bound and names the missing profiles. A day whose rows all lack usage has weighted None.
    change_pct compares the last 7 days, today so far, with the 7 before to the same time of day (sources.change_coverage). `seen`, a dict, receives
    {day: profiles with calls} from the same pass. `detail` adds `agents` and `cache` to each covered day, for a chart."""
    days = max(1, min(int(days), MAX_DAYS))
    today = _day(now, local)
    dates = [today - datetime.timedelta(days=days - 1 - i) for i in range(days)]
    starts = covered_from if isinstance(covered_from, dict) else None
    if starts is not None:
        covered_from = min(starts.values(), default=None)
    first = None if covered_from is None else _day(covered_from, local)
    dawn = {d: _midnight(d, local) for d in dates}
    begins = {p: _day(t, local) for p, t in (starts or {}).items()}
    by = {d: [] for d in dates}
    for r in rows:
        if r['started_at'] is not None and _day(r['started_at'], local) in by:
            by[_day(r['started_at'], local)].append(r)
    out, priced, mute = [], {}, silent_writers(rows) if detail else ()
    for d in dates:
        # on the day a record starts, the profile is recorded from its first call on, but not when that is no call: then others were deleted
        rs, missing = by[d], sorted(p for p, begin in begins.items() if begin > d or begin == d and starts[p] > dawn[d] and starts[p] != min(
            (r['started_at'] for r in by[d] if r.get('profile') == p), default=None))
        if seen is not None and rs:
            seen[d.isoformat()] = {r.get('profile') for r in rs}
        if not rs and (first is None or d < first or d == first and covered_from > dawn[d] or missing):
            out.append(dict(day=d.isoformat(), covered=False, calls=None, failed_calls=None, weighted_bounds=None, weighted=None, weighted_unknown_rows=None,
                            input_tokens=None, output_tokens=None, cache_read_share=None,
                            **({'unrecorded_profiles': missing} if missing else {})))
            continue
        sums, unreported = _sums(rs)
        unreported = {k: unreported[k] for k in ('input_tokens', 'output_tokens') if unreported[k]}
        w, w_unknown, span = priced[d] = _price(rs, meta, multipliers)
        out.append(dict(day=d.isoformat(), covered=True, calls=len(rs), failed_calls=_failed(rs),
                        weighted_bounds=public((span[0], UNBOUNDED) if missing else span),
                        weighted=None if w is None else round(w), weighted_unknown_rows=w_unknown,
                        input_tokens=sums['input_tokens'] if rs else 0, output_tokens=sums['output_tokens'] if rs else 0,
                        cache_read_share=_cache_share(rs), **({'unrecorded_profiles': missing} if missing else {}),
                        **({'unknown_rows': unreported} if unreported else {}),  # calls without the field: its sum is a lower bound
                        **(dict(agents=_by_agent(rs, meta, multipliers), cache=_cache_day(rs, meta, multipliers, mute)) if detail else {})))
    pct, pct_bounds, uncovered, silent = None, None, [], []
    if days >= 14:
        # today is not over: the day a week before it counts to the same time of day, or steady use would read as a fall
        week_ago = _midnight(dates[-8], local) + now - _midnight(today, local)
        by[dates[-8]] = [r for r in by[dates[-8]] if r['started_at'] <= week_ago]
        if dates[-8] in priced:
            priced[dates[-8]] = _price(by[dates[-8]], meta, multipliers)
        earlier, later = ({r['profile'] for d in part for r in by[d]} for part in (dates[-14:-7], dates[-7:]))
        since = _midnight(dates[-14], local)
        if starts is not None:
            uncovered, silent = change_coverage(starts, earlier, later, since)
        # the record as a whole must reach the earlier period too
        if not uncovered and covered_from is not None and covered_from <= since:
            sides = [[priced[d] for d in part if d in priced] for part in (dates[-7:], dates[-14:-7])]
            # a change figure compares full sums only: no call with unknown usage
            if all(w is not None and not unknown for side in sides for w, unknown, _ in side):
                last, prev = (sum(w for w, _, _ in side) for side in sides)
                pct = round(100 * (last - prev) / prev) if prev else None
            last, prev = (add(span for _, _, span in side) for side in sides)
            pct_bounds = pct_range(prev, last)  # with usage missing, only what every possible value agrees on
    return {'label': LABEL, 'days': days, 'timezone': 'local' if local else 'UTC', 'change_pct': pct, 'change_pct_bounds': pct_bounds,
            'uncovered_profiles': uncovered, 'silent_profiles': silent,
            'sparkline': sparkline([d['weighted'] for d in out]), 'buckets': out}


def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _field(d, key):
    """The sum of one counter: 'at least N' when some calls did not report it."""
    return figure(d[key], (d.get('unknown_rows') or {}).get(key))


def _wt(m):
    """A point only when the interval is one: otherwise 'at least N' or 'between N and M'."""
    if m.get('weighted_bounds') and (m.get('weighted_unknown_rows') or m.get('unrecorded_profiles')):
        return span_text(m['weighted_bounds'])
    return 'unknown' if m['weighted'] is None else f"{m['weighted']:,}"


def render_models(d):
    return '\n'.join([f"models ({d['label']}): {plural(d['calls'], 'call')}, {_wt(d)} weighted units"
                      + (f"; shares are of known usage ({plural(d['weighted_unknown_rows'], 'call')} unknown)" if d['weighted_unknown_rows'] else '')] + [
        f"{m['model']:<28} calls {m['calls']:>6,} (main {m['kinds']['main']}, aux {m['kinds']['auxiliary']})  "
        f"in {_field(m, 'input_tokens')}  out {_field(m, 'output_tokens')}  cached {_field(m, 'cached_input_tokens')}  "
        f"cache-write {_field(m, 'cache_write_tokens')}  reasoning {_n(m['reasoning_tokens'])} "
        f"(unknown rows {m['unknown_rows']['reasoning_tokens']})  cache-read {share_text(m['cache_read_share'])}  "
        f"weighted {_wt(m)} ({share_text(None if m['share_pct'] is None else m['share_pct'] / 100, 1)})  avg prompt {_n(m['avg_prompt_tokens'])}  "
        f"p50 {_n(m['latency_p50_s'])}s p95 {_n(m['latency_p95_s'])}s" for m in d['models']])


def render_sessions(d):
    tree = d['tree']
    more = lambda s: f" (+{s['other_models']} other)" if s['other_models'] else ''
    return '\n'.join([f"sessions ({d['label']}), top {len(d['sessions'])} of {d['total_sessions']}"
                      f"{' by delegation tree' if tree else ''}"] + [
        f"{s['session']} {s['profile']}/{s['model']}{more(s)} {s['project']}  calls {s['calls']:,}  weighted {_wt(s)}  "
        f"peak {_n(s['peak_prompt_tokens'])}  {s['first_call']}..{s['last_call']} ({s['duration_s']:g}s)  "
        f"rebuilds {figure(s['cache_rebuilds'], s['cache_write_unknown_calls'])}" + (f"  tree of {s['sessions']}" if tree else '  delegated' * s['delegated'])
        for s in d['sessions']] + ([f"no session id: {d['unattributed']['calls']:,} calls, weighted {_wt(d['unattributed'])}"]
                                   if d['unattributed']['calls'] else []))


def _printable(text):
    """Sparkline bars degrade to ASCII when stdout (e.g. a Windows codepage) cannot encode them."""
    try:
        text.encode(getattr(sys.stdout, 'encoding', None) or 'ascii')
        return text
    except (UnicodeEncodeError, LookupError):
        return text.translate(str.maketrans(BARS, ASCII_BARS))


def render_trend(d):
    chg = '' if d['change_pct'] is None else f"; last 7d vs previous 7d to the same time of day {d['change_pct']:+d}%"
    if not chg and (d.get('change_pct_bounds') or [-100])[0] > -100:  # "at least -100%" says nothing
        chg = f"; last 7d vs previous 7d to the same time of day: some usage unknown, change is {pct_range_text(d['change_pct_bounds'])}"
    if d.get('uncovered_profiles'):
        chg = f"; no change figure: {', '.join(d['uncovered_profiles'])} not recorded for all of the previous 7d"
    if d.get('silent_profiles'):
        chg += f"; no calls from {', '.join(d['silent_profiles'])} in the last 7d"
    return '\n'.join([f"trend ({d['label']}), {d['days']} days ({d['timezone']}){chg}", _printable(d['sparkline'])] + [
        f"{b['day']}  not covered by the ledger (unknown)" if not b['covered'] else
        f"{b['day']}  calls {b['calls']:>5,}  weighted {_wt(b):>10}  in {_field(b, 'input_tokens')}  "
        f"out {_field(b, 'output_tokens')}  cache-read {share_text(b['cache_read_share'])}"
        + (f"  ({', '.join(b['unrecorded_profiles'])} not recorded yet)" if b.get('unrecorded_profiles') else '')
        for b in d['buckets']])
