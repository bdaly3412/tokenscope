"""models / sessions / trend: read-only breakdowns of ledger rows. Weighted units are a proxy, not billing.
Unknown is not zero: a token sum covers only the rows that reported the field (None when none did)."""

import datetime
import math
from collections import defaultdict
from pathlib import Path

from .attrib import _root, _weighted_total, project_key
from .diagnose import DEFAULT_WEIGHTS, LABEL
from .sources import sid8
from .summary import prompt_size

REBUILD_MIN = 30_000  # cache-write tokens that count as a rebuild (diagnose's rebuild_min)
FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
BARS = '▁▂▃▄▅▆▇█'
UTC = datetime.timezone.utc


def _model(row, meta):
    return row.get('model') or (meta.get(row.get('session_id')) or {}).get('model') or 'unknown'


def _w(row, meta, mult):
    return _weighted_total(row, DEFAULT_WEIGHTS, mult, meta)


def _cache_share(rows):
    """cached / input over rows where both are known (None if no such row or no input)."""
    both = [r for r in rows if r['input_tokens'] is not None and r['cached_input_tokens'] is not None]
    inp = sum(r['input_tokens'] for r in both)
    return round(sum(r['cached_input_tokens'] for r in both) / inp, 3) if inp else None


def _pct(values, p):
    return round(sorted(values)[max(math.ceil(p * len(values)) - 1, 0)], 3) if values else None


def _sums(rows):
    known = {k: [r[k] for r in rows if r[k] is not None] for k in FIELDS}
    return ({k: sum(v) if v else None for k, v in known.items()},
            {k: len(rows) - len(v) for k, v in known.items()})


def models_report(rows, meta, multipliers=None):
    groups = defaultdict(list)
    for r in rows:
        groups[_model(r, meta)].append(r)
    total = sum(_w(r, meta, multipliers) for r in rows)
    out = []
    for name, rs in groups.items():
        w = sum(_w(r, meta, multipliers) for r in rs)
        sums, unknown = _sums(rs)
        inputs = [r['input_tokens'] for r in rs if r['input_tokens'] is not None]
        lat = [r['ended_at'] - r['started_at'] for r in rs
               if r['ended_at'] is not None and r['started_at'] is not None and r['ended_at'] >= r['started_at']]
        out.append(dict(model=name, calls=len(rs), **sums, unknown_rows=unknown, cache_read_share=_cache_share(rs),
                        weighted=round(w), share_pct=round(100 * w / total, 1) if total else None,
                        avg_prompt_tokens=round(sum(inputs) / len(inputs)) if inputs else None,
                        latency_p50_s=_pct(lat, 0.5), latency_p95_s=_pct(lat, 0.95),
                        kinds={k: sum(r['kind'] == k for r in rs) for k in ('main', 'auxiliary')}))
    out.sort(key=lambda m: -m['weighted'])
    return {'label': LABEL, 'calls': len(rows), 'weighted': round(total), 'models': out}


def _iso(t):
    return datetime.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _session(sid, rs, meta, mult, home_dir):
    m = meta.get(sid)
    last = max(r['ended_at'] or r['started_at'] for r in rs)
    first = min(r['started_at'] for r in rs)
    return dict(session=sid8(sid), profile=rs[0]['profile'], model=next((r['model'] for r in rs if r['model']), None)
                or (m or {}).get('model') or 'unknown',
                project=project_key(m, home_dir) if m else 'unmatched', calls=len(rs),
                weighted=round(sum(_w(r, meta, mult) for r in rs)), peak_prompt_tokens=max(map(prompt_size, rs)),
                first_call=_iso(first), last_call=_iso(last), duration_s=round(max(last - first, 0), 1),
                cache_rebuilds=sum((r['cache_write_tokens'] or 0) >= REBUILD_MIN for r in rs),
                delegated=bool(m and m['parent']))


def sessions_report(rows, meta, multipliers=None, top=10, tree=False, home_dir=None):
    home_dir = home_dir or Path.home()
    by = defaultdict(list)
    for r in rows:
        if r['session_id']:
            by[r['session_id']].append(r)
    if tree:
        groups = defaultdict(list)
        for sid in by:
            groups[_root(sid, meta)].append(sid)
        out = []
        for root, sids in groups.items():
            rs = [r for s in sids for r in by[s]]
            lead = root if root in by else max(sids, key=lambda s: sum(_w(r, meta, multipliers) for r in by[s]))
            e = _session(lead, rs, meta, multipliers, home_dir)  # root's attributes, summed over the whole tree
            e.update(session=sid8(root), delegated=False, sessions=len(sids), children=len(sids) - (root in by),
                     profile=by[lead][0]['profile'])
            out.append(e)
    else:
        out = [_session(sid, rs, meta, multipliers, home_dir) for sid, rs in by.items()]
    out.sort(key=lambda s: -s['weighted'])
    return {'label': LABEL, 'tree': tree, 'total_sessions': len(out), 'sessions': out[:top]}


def _day(t, local):
    return (datetime.datetime.fromtimestamp(t) if local else datetime.datetime.fromtimestamp(t, UTC)).date()


def sparkline(values):
    """One bar per value; None (a day the ledger does not cover) is a blank, not a zero bar."""
    hi = max((v for v in values if v is not None), default=0)
    return ''.join(' ' if v is None else BARS[round(v / hi * (len(BARS) - 1))] if hi else BARS[0] for v in values)


def trend_report(rows, meta, days=14, now=0, multipliers=None, local=False, covered_from=0):
    """Daily buckets. `covered_from` is the epoch of the earliest ledger row (sources.ledger_start); None means no
    ledger. Days before it are unknown (calls/weighted/tokens None, covered False), and change_pct needs all 14 days."""
    today = _day(now, local)
    dates = [today - datetime.timedelta(days=days - 1 - i) for i in range(days)]
    first = None if covered_from is None else _day(covered_from, local)
    by = {d: [] for d in dates}
    for r in rows:
        if r['started_at'] is not None and _day(r['started_at'], local) in by:
            by[_day(r['started_at'], local)].append(r)
    out = []
    for d in dates:
        rs = by[d]
        if not rs and (first is None or d < first):
            out.append(dict(day=d.isoformat(), covered=False, calls=None, weighted=None, input_tokens=None,
                            output_tokens=None, cache_read_share=None))
            continue
        sums, _ = _sums(rs)
        out.append(dict(day=d.isoformat(), covered=True, calls=len(rs),
                        weighted=round(sum(_w(r, meta, multipliers) for r in rs)),
                        input_tokens=sums['input_tokens'] if rs else 0, output_tokens=sums['output_tokens'] if rs else 0,
                        cache_read_share=_cache_share(rs)))
    change = None
    if days >= 14 and all(b['covered'] for b in out[-14:]):
        last, prev = (sum(sum(_w(r, meta, multipliers) for r in by[d]) for d in dates[a:b]) for a, b in
                      ((-7, days), (-14, -7)))
        change = round(100 * (last - prev) / prev) if prev else None
    return {'label': LABEL, 'days': days, 'timezone': 'local' if local else 'UTC', 'change_pct': change,
            'sparkline': sparkline([d['weighted'] for d in out]), 'buckets': out}


def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _share(v):
    return 'unknown' if v is None else f'{v:.0%}'


def render_models(d):
    return '\n'.join([f"models ({d['label']}): {d['calls']:,} calls, {d['weighted']:,} weighted units"] + [
        f"{m['model']:<28} calls {m['calls']:>6,} (main {m['kinds']['main']}, aux {m['kinds']['auxiliary']})  "
        f"in {_n(m['input_tokens'])}  out {_n(m['output_tokens'])}  cached {_n(m['cached_input_tokens'])}  "
        f"cache-write {_n(m['cache_write_tokens'])}  reasoning {_n(m['reasoning_tokens'])} "
        f"(unknown rows {m['unknown_rows']['reasoning_tokens']})  cache-read {_share(m['cache_read_share'])}  "
        f"weighted {m['weighted']:,} ({m['share_pct']}%)  avg prompt {_n(m['avg_prompt_tokens'])}  "
        f"p50 {_n(m['latency_p50_s'])}s p95 {_n(m['latency_p95_s'])}s" for m in d['models']])


def render_sessions(d):
    tree = d['tree']
    return '\n'.join([f"sessions ({d['label']}), top {len(d['sessions'])} of {d['total_sessions']}"
                      f"{' by delegation tree' if tree else ''}"] + [
        f"{s['session']} {s['profile']}/{s['model']} {s['project']}  calls {s['calls']:,}  weighted {s['weighted']:,}  "
        f"peak {s['peak_prompt_tokens']:,}  {s['first_call']}..{s['last_call']} ({s['duration_s']:g}s)  "
        f"rebuilds {s['cache_rebuilds']}" + (f"  tree of {s['sessions']}" if tree else '  delegated' * s['delegated'])
        for s in d['sessions']])


def render_trend(d):
    chg = '' if d['change_pct'] is None else f"; last 7d vs previous 7d {d['change_pct']:+d}%"
    return '\n'.join([f"trend ({d['label']}), {d['days']} days ({d['timezone']}){chg}", d['sparkline']] + [
        f"{b['day']}  not covered by the ledger (unknown)" if not b['covered'] else
        f"{b['day']}  calls {b['calls']:>5,}  weighted {b['weighted']:>10,}  in {_n(b['input_tokens'])}  "
        f"out {_n(b['output_tokens'])}  cache-read {_share(b['cache_read_share'])}" for b in d['buckets']])
