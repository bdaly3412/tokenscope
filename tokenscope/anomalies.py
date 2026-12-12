"""`tokenscope anomalies`: days and sessions that are unusual compared with your recent baseline (robust median/MAD
score). Descriptive only: a flag says a value is far from its baseline, never why. Weighted units are a proxy, not billing.
Unknown is not zero: a day or session with any unknown-usage row has no weighted value and is listed, never scored."""

import datetime
import math
import statistics

from . import breakdown
from .diagnose import LABEL

METHOD = 'modified z (median/MAD); sessions on a log1p scale'
BASELINE_DAYS = 28
MAD_K, MEANAD_K = 0.6745, 1.2533
STORM_MIN = 3  # cache rebuilds in one session before it can count as a rebuild storm
DAY_METRICS = (('weighted_units', 'weighted'), ('calls', 'calls'), ('cache_read_share', 'cache_read_share'))
SESSION_METRICS = (('weighted_units', 'weighted'), ('peak_prompt_tokens', 'peak_prompt_tokens'), ('calls', 'calls'),
                   ('cache_rebuild_rate', 'cache_rebuild_rate'))
RATE_MIN_CALLS = 10  # a rebuild rate over fewer calls is too noisy to score or to be baseline


def score(x, base):
    """(baseline median, modified z of x or None). 0.6745*(x-med)/MAD; MAD 0 -> (x-med)/(1.2533*mean abs dev);
    both 0 -> None (flat baseline)."""
    med = statistics.median(base)
    dev = [abs(b - med) for b in base]
    mad = statistics.median(dev)
    if mad:
        return med, MAD_K * (x - med) / mad
    mean = sum(dev) / len(dev)
    return (med, (x - med) / (MEANAD_K * mean)) if mean else (med, None)


def _metric(x, base, threshold, min_baseline, floor=None, log=False):
    """One metric entry: value, baseline median/size, score, direction, flagged, reason when not scored.
    log=True scores log1p(value) against log1p(baseline): per-session usage is heavy-tailed (spans orders of magnitude),
    and a raw-scale MAD flags most of the long tail. Value and baseline median stay in raw units."""
    out = dict(value=x, baseline_median=None, baseline_days=len(base), score=None, direction=None, flagged=False,
               reason=None)
    if len(base) < min_baseline:
        out['reason'] = 'not enough history'
        return out
    if log:
        _, s = score(math.log1p(x), [math.log1p(b) for b in base])
        med = statistics.median(base)
    else:
        med, s = score(x, base)
    out['baseline_median'] = round(med, 3)
    if s is None:
        out['reason'] = 'flat baseline'
        return out
    out.update(score=round(s, 2), direction='high' if s > 0 else 'low',
               flagged=abs(s) >= threshold and (floor is None or x >= floor))
    return out


def _dayval(b, key):
    if key == 'weighted':  # known only when no row of the day lacks usage
        return None if b['weighted'] is None or b['weighted_unknown_rows'] else b['weighted']
    return b[key]


def report(rows, meta, now, days=BASELINE_DAYS, multipliers=None, local=False, *, covered_from, threshold=3.5,
           min_baseline=7, recent_days=7):
    """`rows` must reach back days + 29 days (BASELINE_DAYS + today). Today is partial and is neither scored nor baseline."""
    days = max(1, min(int(days), breakdown.MAX_DAYS - BASELINE_DAYS - 1))
    t = breakdown.trend_report(rows, meta, days + BASELINE_DAYS + 1, now, multipliers, local, covered_from=covered_from)
    bs = t['buckets'][:-1]
    out_days, uncovered, unknown_days, partial = [], [], [], []
    start_day = None if covered_from is None else breakdown._day(covered_from, local).isoformat()  # partial: no baseline
    for i in range(len(bs) - days, len(bs)):
        b = bs[i]
        if not b['covered']:
            uncovered.append(b['day'])
            continue
        if b['day'] == start_day:  # the ledger started part-way through it: a low total would be an artefact
            partial.append(b['day'])
            continue
        prior = [p for p in bs[max(i - BASELINE_DAYS, 0):i] if p['covered'] and p['day'] != start_day]
        metrics = {}
        for name, key in DAY_METRICS:
            x = _dayval(b, key)
            if x is None:
                if key == 'weighted' and b['weighted_unknown_rows']:
                    unknown_days.append(b['day'])
                    metrics[name] = dict(value=None, score=None, flagged=False, reason='unknown usage')
                continue
            base = [v for v in (_dayval(p, key) for p in prior) if v is not None]
            metrics[name] = _metric(x, base, threshold, min_baseline)
        out_days.append(dict(day=b['day'], metrics=metrics))
    # sessions: everything started in the window; the recent ones are scored against all of them
    start = now - (days + 1) * 86400
    srep = breakdown.sessions_report([r for r in rows if r['started_at'] is not None and r['started_at'] >= start],
                                     meta, multipliers, top=10**9)['sessions']
    for s in srep:
        if s['weighted_unknown_rows']:
            s['weighted'] = None  # a partial sum is withheld
        # a raw rebuild count mostly tracks session length; a storm is a high rebuild RATE
        s['cache_rebuild_rate'] = (round(s['cache_rebuilds'] / s['calls'], 4) if s['cache_rebuilds'] is not None
                                   and s['calls'] >= RATE_MIN_CALLS else None)
    recent = [s for s in srep if s['last_call'] >= _iso(now - recent_days * 86400)]
    out_sessions, unscored = [], 0
    for s in recent:
        metrics = {}
        for name, key in SESSION_METRICS:
            if s[key] is None:
                continue
            base = [o[key] for o in srep if o[key] is not None]
            if key == 'cache_rebuild_rate':  # bounded 0..1: raw scale; flag only with STORM_MIN rebuilds or more
                m = _metric(s[key], base, threshold, min_baseline)
                m['flagged'] = m['flagged'] and s['cache_rebuilds'] >= STORM_MIN
                m['cache_rebuilds'] = s['cache_rebuilds']
            else:
                m = _metric(s[key], base, threshold, min_baseline, log=True)
            metrics[name] = m
        unscored += not any(m['score'] is not None for m in metrics.values())
        if any(m['flagged'] and m['direction'] == 'high' for m in metrics.values()):
            out_sessions.append(dict(session=s['session'], profile=s['profile'], model=s['model'], last_call=s['last_call'],
                                     metrics={k: m for k, m in metrics.items() if m['flagged']}))
    scored = [m for d in out_days for m in d['metrics'].values()]
    reasons = {}
    for m in scored:
        if m['reason']:
            reasons[m['reason']] = reasons.get(m['reason'], 0) + 1
    return {'label': LABEL, 'method': METHOD, 'threshold': threshold, 'min_baseline': min_baseline,
            'window': {'days': days, 'from': out_days[0]['day'] if out_days else None,
                       'to': out_days[-1]['day'] if out_days else None, 'timezone': 'local' if local else 'UTC',
                       'baseline_days': BASELINE_DAYS, 'recent_days': recent_days},
            'days': out_days, 'sessions': out_sessions,
            'excluded': {'uncovered': uncovered, 'partial_start_day': partial[0] if partial else None,
                         'unknown_usage': {'days': sorted(set(unknown_days)),
                                           'sessions': sum(bool(s['weighted_unknown_rows']) for s in recent)}},
            'summary': {'metrics_scored': sum(m['score'] is not None for m in scored),
                        'metrics_not_scored': reasons, 'days_flagged': sum(any(m['flagged'] for m in d['metrics'].values())
                                                                           for d in out_days),
                        'sessions_considered': len(recent), 'sessions_unscored': unscored,
                        'sessions_flagged': len(out_sessions)},
            'notes': ['unusual compared with your recent baseline; descriptive, not a cause',
                      'today is partial and not scored', 'weighted units are a proxy, not billing',
                      'cache-read share covers calls that reported cache fields']}


def _iso(t):
    return datetime.datetime.fromtimestamp(t, breakdown.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def has_high(d):
    return any(m['flagged'] and m['direction'] == 'high' for x in d['days'] + d['sessions'] for m in x['metrics'].values())


def _val(name, v):
    return f'{v:.0%}' if name in ('cache_read_share', 'cache_rebuild_rate') else f'{v:,.0f}' if abs(v) >= 100 else f'{v:g}'


def _line(who, name, m):
    return (f"{who}  {name.replace('_', ' ')} {_val(name, m['value'])} is {m['direction']}: unusual compared with your "
            f"recent baseline (median {_val(name, m['baseline_median'])}, score {m['score']:+.2f}, "
            f"{m['baseline_days']} baseline values)")


def render(d):
    w = d['window']
    span = f"{w['from']}..{w['to']}" if w['from'] else 'no covered days'
    lines = [f"anomalies ({d['label']}): {w['days']} days {span} ({w['timezone']}), {d['method']}, "
             f"flag at |score| >= {d['threshold']:g}, baseline = previous {w['baseline_days']} days (min {d['min_baseline']})"]
    flags = [_line(x['day'], n, m) for x in d['days'] for n, m in x['metrics'].items() if m['flagged']]
    flags += [_line(f"session {s['session']}", n, m) for s in d['sessions'] for n, m in s['metrics'].items()]
    lines += flags or ['no day or session is unusual compared with your recent baseline']
    s, ex = d['summary'], d['excluded']
    lines.append(f"scored {s['metrics_scored']} day values; not scored: "
                 + (', '.join(f'{v} {k}' for k, v in sorted(s['metrics_not_scored'].items())) or 'none')
                 + f"; sessions considered {s['sessions_considered']} (unscored {s['sessions_unscored']})")
    if ex['uncovered']:
        lines.append(f"not covered by the ledger (ignored): {len(ex['uncovered'])} days, {ex['uncovered'][0]}..{ex['uncovered'][-1]}")
    if ex.get('partial_start_day'):
        lines.append(f"ledger started part-way through {ex['partial_start_day']}: that day is not scored")
    if ex['unknown_usage']['days'] or ex['unknown_usage']['sessions']:
        lines.append(f"left out of weighted scores (some calls lack usage): days {', '.join(ex['unknown_usage']['days']) or 'none'}; "
                     f"{ex['unknown_usage']['sessions']} sessions")
    return '\n'.join(lines + d['notes'][:1])
