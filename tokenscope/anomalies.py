"""`tokenscope anomalies`: days and sessions that are unusual compared with your recent baseline (robust median/MAD
score). Descriptive only: a flag says a value is far from its baseline, never why. Weighted units are a proxy, not billing.
Unknown is not zero: a day or session with any unknown-usage row has no weighted value and is listed, never scored.
Every baseline member is an interval (lo, hi) of what its counters allow, and a flag must hold for every value inside them,
so removing usage cannot create one (docs/measurement.md, "Claims")."""

import bisect
import datetime
import json
import math
import statistics
from pathlib import Path

from . import attrib, breakdown, outcomes, projects
from .diagnose import LABEL
from .gate import ConfigError, _num
from .sources import left_out_text, sid8, split_answered
from .measure import UNBOUNDED, cache_read_known, session_key, plural, session_meta, shared_ids

METHOD = 'modified z (median/MAD); sessions on a log1p scale'
BASELINE_DAYS = 28
SEASONAL_WEEKS = 8  # --seasonal: same weekday over this many previous weeks
SEASONAL_METHOD = METHOD + f'; baseline = same weekday, previous {SEASONAL_WEEKS} weeks'
MIN_BASELINE, MIN_BASELINE_SEASONAL = 7, 4
MAX_CONFIG_BYTES = 1 << 20
QUALITY_MIN_TASKS = 5  # per side; fewer is too few to compare
UNMATCHED = '(unmatched)'
MAD_K, MEANAD_K = 0.6745, 1.2533
STORM_MIN = 3  # cache rebuilds in one session before it can count as a rebuild storm
DAY_METRICS = (('weighted_units', 'weighted'), ('calls', 'calls'), ('cache_read_share', 'cache_read_share'))
SESSION_METRICS = (('weighted_units', 'weighted'), ('peak_prompt_tokens', 'peak_prompt_tokens'), ('calls', 'calls'),
                   ('cache_rebuild_rate', 'cache_rebuild_rate'))
PROJECT_METRICS = (('weighted_units', 'weighted'),)
# Per-metric consumption floors (raw units). A baseline median under NEAR_ZERO * floor is 'zero/near-zero': no ratio or
# z-score against it means anything, so a value is new_activity only when it reaches the floor, else it abstains.
# A high flag against a real baseline also needs an absolute rise >= ABS_FRAC * floor and a relative rise >= REL_MIN.
FLOORS = {'weighted_units': 5000, 'calls': 10, 'peak_prompt_tokens': 20000, 'cache_rebuild_rate': 0.2}
NEAR_ZERO, ABS_FRAC, REL_MIN = 0.1, 0.25, 0.5
RATE_MIN_CALLS = 10  # a rebuild rate over fewer calls is too noisy to score or to be baseline
UNCERTAIN = 'too uncertain: unknown usage'
UNPLACED = 'too uncertain: calls without a session or project'
UNREAD = 'a ledger could not be read'
SHORT = 'not enough history'


def _ends(v):
    return v if isinstance(v, tuple) else (v, v)


class Baseline:
    """What every score against one baseline needs, computed once: sessions share theirs, and there can be thousands."""

    def __init__(self, base):
        self.items = list(base)
        self.pairs = [_ends(b) for b in self.items]
        lows, highs = sorted(p[0] for p in self.pairs), sorted(p[1] for p in self.pairs)
        self.ml, self.mh = statistics.median(lows), statistics.median(highs)
        self.flat = len({*self.items}) == 1 and lows[0] == highs[-1]
        self.top = highs[-1], highs[-2] if len(highs) > 1 else 0
        self._lows, self._highs, self._logged = lows, highs, None

    def logged(self):
        if self._logged is None:
            self._logged = Baseline((math.log1p(lo), math.log1p(hi)) for lo, hi in self.pairs)
        return self._logged

    def spread(self):
        """(MAD, mean deviation if the true MAD can be 0 else None, can all be equal), none below what the values allow."""
        if not hasattr(self, '_spread'):
            dev = [max(abs(v - m) for v in p for m in (self.ml, self.mh)) for p in self.pairs]
            # the true MAD can be 0 only if more than half the values can be one and the same
            same = max(bisect.bisect_right(self._lows, c) - bisect.bisect_left(self._highs, c) for c in self._lows)
            zero = same > len(dev) // 2
            self._spread = statistics.median(dev), sum(dev) / len(dev) if zero else None, same == len(dev)
        return self._spread


def score(x, base):
    """(baseline median, modified z of x or None). 0.6745*(x-med)/MAD; MAD 0 -> (x-med)/(1.2533*mean abs dev);
    both 0 -> None (flat baseline).

    x and each base value may be an interval (lo, hi). The z returned is then the weakest one any values inside them give:
    the nearer end of x against the nearer end of the median's range, over a spread no smaller than the true MAD (or mean
    deviation). None when no direction holds for all of them."""
    base = base if isinstance(base, Baseline) else Baseline(base)
    ml, mh = base.ml, base.mh
    xlo, xhi = _ends(x)
    if mh == UNBOUNDED:
        return ml, None
    if xlo > mh:
        x, med = xlo, mh
    elif xhi < ml:
        x, med = xhi, ml
    elif xlo == xhi == ml == mh:
        x = med = ml
    else:
        return ml, None
    mad, mean_dev, all_equal = base.spread()
    zs = [MAD_K * (x - med) / mad] if mad else []
    if mean_dev is not None:  # the true MAD can be 0; then the mean deviation decides
        if all_equal:  # possibly a flat baseline
            return med, None
        zs.append((x - med) / (MEANAD_K * mean_dev))
    z = min(zs, key=abs)
    return med, None if z == 0 and x != med else z


def _metric(value, own, base, threshold, min_baseline, floor=None, log=False, self_in_base=False):
    """One metric entry: value, baseline median/size, score, direction, flagged, reason when not scored, and `state`:
    insufficient_baseline | new_activity | expected_variability | unexpected_deviation (_days may upgrade to
    repeated_deviation). floor = consumption floor for the metric (FLOORS), see above.
    `own` and each of `base` are intervals (lo, hi); `value` is what is shown. Whatever is flagged holds for every value
    inside them, so the median shown is the end that was hardest to beat.
    log=True scores log1p(value) against log1p(baseline): per-session usage is heavy-tailed (spans orders of magnitude),
    and a raw-scale MAD flags most of the long tail. Value and baseline median stay in raw units."""
    size = len(base.pairs if isinstance(base, Baseline) else base)
    out = dict(value=value, baseline_median=None, baseline_days=size, score=None, direction=None, flagged=False,
               reason=None, state='expected_variability')
    if size < min_baseline:
        out.update(reason=SHORT, state='insufficient_baseline')
        return out
    base = base if isinstance(base, Baseline) else Baseline(base)
    ml, mh = base.ml, base.mh
    near = lambda m: m <= 0 or bool(floor and m < NEAR_ZERO * floor)  # no ratio or z means anything against it
    if near(ml):  # the baseline is, or may be, about zero
        # sessions: the value is part of its own baseline; the comparison is with the largest of the others
        others = base.top[1] if self_in_base and own[1] == base.top[0] else base.top[0]
        new = bool(floor) and own[0] >= floor and own[0] > (1 + REL_MIN) * others
        if near(mh):
            out['baseline_median'] = round(ml, 3)
            if new:  # and not a sparse workload's usual peak
                out.update(direction='high', flagged=True, state='new_activity', reason='new activity: baseline is ~0')
            else:
                out['reason'] = 'zero baseline' if mh <= 0 else 'near-zero baseline'
            return out
        if not new:  # it may be about zero or not: a flag has to pass both tests
            out['reason'] = UNCERTAIN
            return out
    _, s = score((math.log1p(own[0]), math.log1p(own[1])), base.logged()) if log else score(own, base)
    if s is None:
        if base.flat:
            out.update(baseline_median=round(ml, 3), reason='flat baseline')
        else:
            out['reason'] = UNCERTAIN
        return out
    med = mh if s > 0 else ml
    out.update(baseline_median=round(med, 3), score=round(s, 2), direction='high' if s > 0 else 'low',
               flagged=abs(s) >= threshold and (s > 0 or not near(ml)))
    if out['flagged'] and s > 0 and floor and not (own[0] - med >= ABS_FRAC * floor and own[0] >= (1 + REL_MIN) * med):
        out['flagged'] = False  # statistically far but too small to matter
    if out['flagged']:
        out['state'] = 'unexpected_deviation'
    return out


def loose_calls(rows, mult, meta):
    """What the calls without a session id could add to sessions: {metric: (least of one call, all of them)}, and per profile
    how many there are. None without any. Auxiliary calls routinely have no id, so they are not counted (outcomes._stray)."""
    loose = [r for r in rows if outcomes.sessionless(r)]
    if not loose:
        return None
    up = lambda hi: UNBOUNDED if hi is None else hi
    spans = [attrib.weighted_bounds(r, attrib.DEFAULT_WEIGHTS, mult, meta) for r in loose]
    prompts = [UNBOUNDED if r['input_tokens'] is None else r['input_tokens'] for r in loose]
    by = {}
    for r in loose:
        by[r['profile']] = by.get(r['profile'], 0) + 1
    return dict(calls=len(loose), by_profile=by, weighted=(min(lo for lo, _ in spans), sum(up(hi) for _, hi in spans)),
                peak_prompt_tokens=(min(prompts), max(prompts)), count=(1, len(loose)), cache_rebuild_rate=(0.0, 1.0))


def with_loose(items, loose, key):
    """The baselines a session is compared with. items: [(profile, (lo, hi))]. The first is as recorded. With loose calls two
    more follow: they were sessions of their own, or belong to the lowest of the sessions of their profile. A flag must hold
    against each, so losing session ids cannot make a session unusual."""
    out = [[v for _, v in items]]
    if not loose:
        return out
    least, most = loose['count' if key == 'calls' else key]
    out.append(out[0] + [(least, most)] * loose['calls'])
    left, raised = dict(loose['by_profile']), []
    for p, (lo, hi) in sorted(items, key=lambda x: x[1][1]):
        if left.get(p):
            left[p] -= 1
            hi = max(hi, most) if key in ('peak_prompt_tokens', 'cache_rebuild_rate') else hi + most
        raised.append((lo, hi))
    return out + [raised]


def _withdraw(m, reason=UNPLACED):
    m.update(flagged=False, score=None, direction=None, reason=reason, state='expected_variability')


def _dayval(b, key):
    """The interval of a day bucket's metric, None when the day has no such figure."""
    if key == 'weighted':  # a point only when no row of the day lacks usage
        if b['weighted'] is None or b['weighted_unknown_rows']:
            lo, hi = b['weighted_bounds']
            return lo, UNBOUNDED if hi is None else hi
    elif key == 'cache_read_share' and 'share_bounds' in b:
        return b['share_bounds']
    return None if b[key] is None else (b[key], b[key])


def _share_bounds(rows, local):
    """{day: (lo, hi)} of the cache-read share for the days on which some call lacks the input or cache-read counter, or
    contradicts itself."""
    by = {}
    for r in rows:
        if r['started_at'] is not None:
            by.setdefault(breakdown._day(r['started_at'], local).isoformat(), []).append(r)
    out = {}
    for day, rs in by.items():
        if all(map(cache_read_known, rs)):
            continue
        inp = sum(r['input_tokens'] or 0 for r in rs)
        # a prompt of unknown size, or one smaller than its own cache parts, can carry any share
        if not inp or any(r['input_tokens'] is None or (r['cached_input_tokens'] is not None and not cache_read_known(r)) for r in rs):
            out[day] = (0.0, 1.0)
            continue
        lo = sum(r['cached_input_tokens'] or 0 for r in rs)
        more = sum(max(r['input_tokens'] - (r['cache_write_tokens'] or 0), 0) for r in rs if r['cached_input_tokens'] is None)
        out[day] = (round(min(lo / inp, 1), 3), round(min((lo + more) / inp, 1), 3))
    return out


def load_config(home):
    """<home>/tokenscope/anomalies.json (read-only): {threshold, min_baseline, projects: {name: {threshold, min_baseline}}}.
    Missing file => {}; invalid => ConfigError (strict, like budgets.json)."""
    path = Path(home) / 'tokenscope' / 'anomalies.json'
    try:
        with path.open('rb') as f:
            raw = f.read(MAX_CONFIG_BYTES + 1)
        text = raw.decode('utf-8') if len(raw) <= MAX_CONFIG_BYTES else None
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path}: unreadable ({type(e).__name__})') from None
    if text is None:
        raise ConfigError(f'{path}: larger than {MAX_CONFIG_BYTES} bytes')
    try:
        data = json.loads(text)
    except RecursionError:
        raise ConfigError(f'{path}: invalid JSON (nested too deeply)') from None
    except ValueError as e:
        raise ConfigError(f'{path}: invalid JSON ({e})') from None
    try:
        return _validate(path, data)
    except ConfigError as e:
        if str(e).startswith(str(path)):
            raise
        raise ConfigError(f'{path}: {e}') from None


def _validate(path, data):
    if not isinstance(data, dict):
        raise ConfigError(f'{path}: expected a JSON object')
    if set(data) - {'threshold', 'min_baseline', 'projects'}:
        raise ConfigError(f"{path}: unknown keys {sorted(set(data) - {'threshold', 'min_baseline', 'projects'})}")

    def knobs(d, where):
        if set(d) - {'threshold', 'min_baseline'}:
            raise ConfigError(f"{path}: {where}: unknown keys {sorted(set(d) - {'threshold', 'min_baseline'})}")
        out = {k: _num(d[k], f'{where}{k}') for k in d}
        if 'threshold' in out and out['threshold'] <= 0:
            raise ConfigError(f'{where}threshold: expected a finite number > 0')
        if 'min_baseline' in out and (isinstance(d['min_baseline'], float) or out['min_baseline'] < 1):
            raise ConfigError(f'{where}min_baseline: expected an integer >= 1')
        return out

    out = knobs({k: v for k, v in data.items() if k != 'projects'}, '')
    projects = data.get('projects', {})
    if not isinstance(projects, dict):
        raise ConfigError(f'{path}: projects must be an object of project name -> {{threshold, min_baseline}}')
    out['projects'] = {}
    for name, d in projects.items():
        if not isinstance(d, dict):
            raise ConfigError(f'{path}: projects.{name} must be an object')
        out['projects'][name] = knobs(d, f'projects.{name}.')
    return out


def _days(bs, days, start_day, seasonal, threshold, min_baseline, metrics, sparse=False, *, seen=None, begins=None, more=None):
    """Score the last `days` buckets of `bs` (today already dropped). -> days, uncovered, unknown, partial, baseline days.
    `seen` = {day: profiles with calls}, `begins` = {profile: day of its first row}: a day is compared only with days
    that every profile with calls on it was already recorded for (docs/measurement.md, "Coverage is per profile").
    `more` = {day: units that may belong here as well}: a flag must hold with and without them."""
    seen, begins, more = seen or {}, begins or {}, more or {}
    out_days, uncovered, unknown_days, partial, priors = [], [], [], [], {}
    for i in range(len(bs) - days, len(bs)):
        b = bs[i]
        if b['day'] == start_day:  # the ledger started part-way through it: a low total, or none, would be an artefact
            partial.append(b['day'])
            continue
        if not b['covered']:
            uncovered.append(b['day'])
            continue
        cand = ([bs[i - 7 * k] for k in range(1, SEASONAL_WEEKS + 1) if i - 7 * k >= 0] if seasonal
                else bs[max(i - BASELINE_DAYS, 0):i])
        prior = [p for p in cand if p['covered'] and p['day'] != start_day]
        active = seen.get(b['day'], set())
        need = max((begins[p] for p in active if p in begins), default='')  # that day itself is only partly recorded
        dropped = [p['day'] for p in prior if p['day'] <= need]
        prior = [p for p in prior if p['day'] > need]
        short = sorted(p for p in active if dropped and begins.get(p, '') >= min(dropped))
        silent = sorted(set().union(*(seen.get(p['day'], set()) for p in prior)) - active)
        priors[b['day']] = [p['day'] for p in prior]
        ms = {}
        for name, key in metrics:
            if key == 'weighted' and b['weighted_unknown_rows']:  # a partial sum is withheld
                unknown_days.append(b['day'])
                ms[name] = dict(value=None, score=None, flagged=False, reason='unknown usage')
                continue
            x = b[key]
            if x is None:
                continue
            own = _dayval(b, key)
            base = [v for v in (_dayval(p, key) for p in prior) if v is not None]
            if sparse:  # idle (zero) days are counted, never baseline: a weekly-used project is not 'unusual' every week
                if x == 0:
                    ms[name] = dict(value=0, baseline_median=None, baseline_days=0, score=None, direction=None,
                                    flagged=False, reason='idle', state='expected_variability')
                    continue
                base = [v for v in base if v[1] > 0]  # a day of unknown size was not idle
            ms[name] = _metric(x, own, base, threshold, min_baseline, FLOORS.get(name))
            if ms[name]['flagged'] and more and key == 'weighted':
                wide = [(lo, hi + more.get(p['day'], 0)) for p in prior if (v := _dayval(p, key)) is not None for lo, hi in [v]]
                wide = [v for v in wide if v[1] > 0 or not sparse]
                again = _metric(x, (own[0], own[1] + more.get(b['day'], 0)), wide, threshold, min_baseline, FLOORS.get(name))
                if not again['flagged'] or again['direction'] != ms[name]['direction']:
                    _withdraw(ms[name])
            if sparse and ms[name]['reason'] == SHORT:
                ms[name]['reason'] = 'not enough active history'
        for name, m in ms.items():  # same metric high on the previous scored day too: repeated, not a one-off
            pm = out_days[-1]['metrics'].get(name) if out_days and out_days[-1]['day'] == _prev(b['day']) else None
            if pm and m.get('state') == 'unexpected_deviation' and m['direction'] == 'high' and pm.get('flagged') \
                    and pm.get('direction') == 'high':
                m['state'] = 'repeated_deviation'
        out_days.append(dict(day=b['day'], metrics=ms, **({'uncovered_profiles': short} if short else {}),
                             **({'silent_profiles': silent} if silent else {})))
    return out_days, uncovered, unknown_days, partial, priors



def _prev(day):
    return (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()


def _stats(tasks):
    n, k = len(tasks), sum(bool(t['passed']) for t in tasks)
    return dict(tasks=n, passed=k, pass_rate=round(k / n, 4) if n else None,
                wilson95=[round(v, 4) for v in outcomes.wilson(k, n)] if n else None)


def newcombe(k1, n1, k2, n2):
    """Newcombe hybrid-score 95% interval for p1 - p2 (Wilson limits of each side)."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = outcomes.wilson(k1, n1)
    l2, u2 = outcomes.wilson(k2, n2)
    d = p1 - p2
    return d - math.hypot(p1 - l1, u2 - p2), d + math.hypot(u1 - p1, p2 - l2)


def _task_days(t, at, loose, local):
    """(first day, last day, day shown, stray) a task may have begun on, as ISO dates; '' and '~' when open on that side. The day
    shown is that of its first call; None without calls. Earlier calls may be lost, so the calls that survive only say it
    began no later: its session's recorded start or its own times say how much earlier it can be. `stray`: only a call
    without a session id can make it earlier."""
    day = lambda x: breakdown._day(x, local).isoformat()
    ts = [at[k] for k in t['rowbounds'] if at.get(k) is not None]
    began = t['start'] if t['link'] == 'window' or not ts and t['start'] is not None else t['began']
    if ts:
        first = min(ts)
        sure = t['link'] == 'session' and not t['lost_session'] and t['covered'] not in (False, outcomes.MAYBE)
        stray = began is None and sure and bool(loose) and loose[0] < first
        lo = day(min(began, first)) if began is not None else '' if not sure else day(loose[0] if stray else first)
        return lo, day(first), day(first), stray
    end = t['end'] if t['end'] is not None else t.get('recorded_at')
    return '' if began is None else day(began), '~' if end is None else day(end), None, False


def _corner(k, n, doubt, soft, free, up):
    """(pass rate, Wilson limit) of k of n tasks, both at their highest (`up`) or lowest, over every choice of the uncertain
    ones. doubt, soft: (accepted, rejected) tasks that may be here, or may not; of `soft` at most `free` may change from how
    they were counted: soft = (accepted to gain, rejected to lose) going up, (rejected to gain, accepted to lose) going down.
    An accepted task more raises both numbers and a rejected one lowers both, so only the split of `free` has to be tried."""
    k, n = (k + doubt[0], n + doubt[0]) if up else (k, n + doubt[1])
    ends = []
    for gain in range(max(0, free - soft[1]), min(free, soft[0]) + 1):
        lose = min(free - gain, soft[1])
        a, b = (k + gain, n + gain - lose) if up else (k - lose, n + gain - lose)
        ends.append((a / b, outcomes.wilson(a, b)[up]))
    pick = max if up else min
    return pick(p for p, _ in ends), pick(w for _, w in ends)


def _quality(day, prior, placed, strays=0):
    """Quality of the tasks of a flagged day against its baseline days pooled. Descriptive; never 'quality held'.
    placed: [(task, _task_days)]. A task that may have begun on another day is put, by turns, where it speaks most against
    each answer; what does not hold then is not said. `strays` calls without a session id doubt at most as many tasks."""
    prior, on, off, doubt, soft = set(prior), [], [], [], []
    first = min(prior | {day})
    for t, (lo, hi, at, stray) in placed:
        side = 'on' if at == day else 'off' if at in prior else 'out'
        {'on': on, 'off': off}.get(side, []).append(t)
        may = {side for side, ok in (('on', lo <= day <= hi), ('off', any(lo <= d <= hi for d in prior)), ('out', lo < first or hi > day)) if ok}
        if len(may) > 1:
            (soft if stray else doubt).append((t, may, side))
    q, base, free = _stats(on), _stats(off), min(strays, len(soft))
    out = dict(q, baseline=base, unplaced_tasks=len(doubt) + free)

    def corner(side, up):
        """_corner of the tasks on `side`. A task that must be on it is no doubt; one doubted has other places in `may`."""
        unsettled = {id(t) for t, _, _ in doubt}
        sure = [t for t in (on if side == 'on' else off) if id(t) not in unsettled]
        count = lambda xs, passed: sum(bool(t['passed']) == passed for t in xs)
        may_be = [t for t, may, _ in doubt if side in may]
        gain, lose = [t for t, may, at in soft if at != side and side in may], [t for t, _, at in soft if at == side]
        s = (count(gain, True), count(lose, False)) if up else (count(gain, False), count(lose, True))
        return _corner(count(sure, True), len(sure), (count(may_be, True), count(may_be, False)), s, min(free, sum(s)), up)

    def end(good):
        """The end of the Newcombe interval for day - baseline that no placement goes beyond. It rises with the day's rate
        and Wilson limit and falls with the baseline's, so each is put at its own extreme."""
        (p1, w1), (p2, w2) = corner('on', good), corner('off', not good)
        return p1 - p2 + (1 if good else -1) * math.hypot(w1 - p1, w2 - p2)

    unsure = lambda side: sum(x[2] == side for x in doubt) + min(free, sum(x[2] == side for x in soft))
    if min(len(on) - unsure('on'), len(off) - unsure('off')) < QUALITY_MIN_TASKS:
        return dict(out, verdict='record incomplete' if out['unplaced_tasks'] else 'too few tasks' if on else 'no quality data')
    worst, best = end(False), end(True)
    v = ('pass rate lower than baseline' if best < 0 else 'pass rate higher than baseline' if worst > 0 else
         'record incomplete' if out['unplaced_tasks'] else 'no detectable change')
    if out['unplaced_tasks']:
        return dict(out, verdict=v)
    return dict(out, verdict=v, difference=round(q['pass_rate'] - base['pass_rate'], 4), difference_ci95=[round(worst, 4), round(best, 4)])


def _projects(rows, meta, now, days, mult, local, covered_from, seasonal, threshold, min_baseline, cfg, home_dir, names,
              span, begins, every_day):
    by, found, unmatched = {}, {}, []
    shared, folders = shared_ids(session_key(r) for r in rows if r['session_id']), projects.of(meta)
    for r in rows:
        m = session_meta(meta, session_key(r), shared) if r['session_id'] else None
        if not m:
            unmatched.append(r)
        else:
            p = folders.project(m, home_dir)
            by.setdefault(p.id, []).append(r)
            found[p.id] = min(p, found.get(p.id, p), key=lambda x: x.sort)
    shown, own = projects.labels(found.values()), {}  # own: the settings given for each project, one for its identifier last
    for name, c in sorted((cfg or {}).get('projects', {}).items(), key=lambda kv: '~' in kv[0]):
        own.update(dict.fromkeys((p.id for p in projects.match(name, found.values())), c) if name != projects.NO_PROJECT else {None: c})
    more = {}  # day -> the most its unmatched calls used: any of them may be any project's
    for r in unmatched:
        if r['started_at'] is not None:
            if not r['session_id'] and not outcomes.sessionless(r):
                continue  # an auxiliary call: it routinely has no id
            d, hi = breakdown._day(r['started_at'], local).isoformat(), attrib.weighted_bounds(r, attrib.DEFAULT_WEIGHTS, mult, meta)[1]
            more[d] = more.get(d, 0) + (UNBOUNDED if hi is None else hi)
    out = []
    for n, (key, p) in enumerate(sorted(found.items(), key=lambda kv: kv[1].sort), 1):
        c, name = own.get(key, {}), shown.get(key, p.name)
        if key and not names:
            name = key[:projects.TAG] if folders.stable else f'project {n}'  # without a key the identifier is new in every report
        th, mb = c.get('threshold', threshold), c.get('min_baseline', min_baseline)
        rs = by[key]
        first = min((r['started_at'] for r in rs if r['started_at'] is not None), default=covered_from)
        seen = {}
        t = breakdown.trend_report(rs, meta, span, now, mult, local, covered_from=first, seen=seen)
        start_day = None if first is None else breakdown._day(first, local).isoformat()
        d, unc, unk, part, _ = _days(t['buckets'][:-1], days, start_day, seasonal, th, mb, PROJECT_METRICS, sparse=True,
                                     seen=seen, begins=begins, more=more)
        every_day += [x['metrics'] for x in d if x['metrics']['weighted_units']['reason'] != 'idle']
        wm = [x['metrics']['weighted_units'] for x in d if 'baseline_days' in x['metrics']['weighted_units']]
        out.append(dict(project=name, project_id=folders.public(p), threshold=th, min_baseline=mb,
                        active_baseline_days=next((m['baseline_days'] for m in reversed(wm) if m['reason'] != 'idle'),
                                                  None),
                        idle_days=sum(m['reason'] == 'idle' for m in wm),
                        days_scored=sum(m['score'] is not None for x in d for m in x['metrics'].values()),
                        unknown_usage_days=sorted(set(unk)), days=[x for x in d if any(m['flagged'] for m in x['metrics'].values())]))
    return out, dict(rows=len(unmatched), sessions=len({r['session_id'] for r in unmatched if r['session_id']}))


def _judged(name, m):
    """Whether a metric entry says that its value is unusual or that it is not. Without a score it does so only against a baseline of
    about zero (what is not new activity there is too small to matter) or a flat one that the value is equal to."""
    return (m['score'] is not None or m['flagged'] or m['reason'] == 'flat baseline' and m['value'] == m['baseline_median']
            or m['reason'] in ('zero baseline', 'near-zero baseline') and (name in FLOORS or not m['value']))


def _kind(items, unusual, what, needs, recent=None, lost=False, **more):
    """What was judged of one kind (days, sessions, project days): {of, judged, unusual, not_judged: {why: how many}, partly:
    {metric: how many of the judged ones it was not judged on}, said}. items: a dict of metric entries each, or the reason why there
    are none. An item is judged when one of its metrics is. `unusual` is None, not 0, when weighted units were judged on none."""
    items, whys, partly, judged, blind = [UNREAD] * len(items) if lost else items, {}, {}, 0, None
    for ms in items:
        if isinstance(ms, dict) and any(_judged(*x) for x in ms.items()):
            judged += 1
            for name, m in ms.items():
                if not _judged(name, m):
                    partly[name] = partly.get(name, 0) + 1
                    blind = m['reason'] if name == 'weighted_units' else blind
            continue
        found = [ms] if isinstance(ms, str) else [m['reason'] for m in ms.values()] or ['unknown usage']
        why = next((w for w in found if w.startswith('not enough')), found[0])
        whys[why] = whys.get(why, 0) + 1
    not_judged = ', '.join(f'{v} {k}' + (f' (needs {needs})' if k.startswith('not enough') else '') for k, v in sorted(whys.items()))
    unweighed = not unusual and judged and partly.get('weighted_units') == judged
    if not items:
        said = f'no {what}s' + (f' {recent}' if recent else '')
    elif not judged:
        said = f'no {what} could be judged: {not_judged}'
    else:
        said = ((f'weighted units could be judged on no {what} ({blind}); by what could be, ' if unweighed else '')
                + (f"the only {what} judged is {'' if unusual else 'not '}unusual" if judged == 1 else
                   f"{unusual or 'none'} of the {judged} {what}s judged {'is' if (unusual or 1) == 1 else 'are'} unusual")
                + ' compared with your recent baseline'
                + (f" ({', '.join(f'{k} not judged on {v}'.replace('_', ' ') for k, v in partly.items())})" if partly and not unweighed else '')
                + (f'; not judged: {not_judged}' if whys else ''))
    return dict(of=len(items), judged=judged, unusual=unusual if judged and not unweighed else None, not_judged=whys, partly=partly, said=said, **more)


def not_judged(d, strict=False):
    """What `d` cannot call usual, in words: each kind of which nothing could be judged, or no weighted units, and, when `strict`,
    the last whole day unless both its weighted units and its calls were."""
    kinds = d.get('judged', {})
    out = [f"{k.replace('_', ' ')}: {x['said']}" for k, x in kinds.items() if x['unusual'] is None and (x['of'] or k == 'days')]
    if strict and kinds['days']['unusual'] is not None and kinds['days']['last_day_not_judged']:
        out.append(f"days: the last one could not be judged: {kinds['days']['last_day_not_judged']}")
    return out


def _alerts(d):
    """High flags only, in report order: days, sessions, projects."""
    def one(scope, key, name, m):
        return dict(scope=scope, key=key, metric=name, value=m['value'], baseline_median=m['baseline_median'], score=m['score'],
                    state=m['state'])
    hi = lambda m: m['flagged'] and m['direction'] == 'high'
    return ([one('day', x['day'], n, m) for x in d['days'] for n, m in x['metrics'].items() if hi(m)]
            + [one('session', s['session'], n, m) for s in d['sessions'] for n, m in s['metrics'].items() if hi(m)]
            + [one('project', f"{p['project']}@{x['day']}", n, m) for p in d.get('projects', []) for x in p['days']
               for n, m in x['metrics'].items() if hi(m)])


def past_of(home, only, rows, starts, now, days, *, meta=None, multipliers=None, seasonal=False):
    """`past` for report(), given the same rows and starts."""
    from . import history
    first = history.day_of(now) - int(days) - (SEASONAL_WEEKS * 7 if seasonal else BASELINE_DAYS)
    return history.past_days(home, only, rows, starts, first, now, meta, multipliers)


def report(rows, meta, now, days=BASELINE_DAYS, multipliers=None, local=False, *, covered_from, threshold=3.5,
           min_baseline=None, recent_days=7, seasonal=False, by_project=False, project_cfg=None, tasks=None,
           include_projects=False, home_dir=None, task_rows=None, lost=(), past=None, deleted=None):
    """`rows` must reach back days + 29 days (days + 58 with seasonal). Today is partial and is neither scored nor baseline.
    min_baseline None: 7 (rolling) or 4 (seasonal). tasks: outcomes.load_tasks result, for the quality view.
    task_rows: every attempt of every profile, to place the tasks by (default: `rows`). deleted: outcomes.Deleted.load; a task that
    lost calls may have begun on an earlier day than those that are left say.
    lost: profiles whose ledger should be in `rows` but could not be read. Their calls belong in every baseline, so nothing
    is flagged and how many are unusual is unknown.
    past: history.past_days of `rows`, for UTC days. It holds sums of a day, so only days are judged by it.
    `covered_from` is as in breakdown.trend_report. Answered calls are scored; other attempts in `rows` are counted."""
    every, (rows, _, _) = rows, split_answered(rows)
    attempts, day_rows, day_starts = (past['rows'], split_answered(past['rows'])[0], past['starts']) if past else (every, rows, covered_from)
    stored = {d for a, b in (past['days'] if past else {}).values() for d in _between(a, b)}
    starts = covered_from if isinstance(covered_from, dict) else {}
    if isinstance(covered_from, dict):
        covered_from = min(covered_from.values(), default=None)
    begins = {p: breakdown._day(t, local).isoformat() for p, t in starts.items()}
    day_begins, day_from = begins, covered_from
    if past:
        day_begins = {p: breakdown._day(t, local).isoformat() for p, t in day_starts.items()}
        day_from = min(day_starts.values(), default=None)
    reach = SEASONAL_WEEKS * 7 if seasonal else BASELINE_DAYS
    min_baseline = min_baseline or (MIN_BASELINE_SEASONAL if seasonal else MIN_BASELINE)
    days = max(1, min(int(days), breakdown.MAX_DAYS - reach - 1))
    seen = {}
    t = breakdown.trend_report(day_rows, meta, days + reach + 1, now, multipliers, local, covered_from=day_from, seen=seen)
    bs = t['buckets'][:-1]
    shares = _share_bounds(day_rows, local)
    for b in bs:
        if b['covered'] and b['day'] in shares:
            b['share_bounds'] = shares[b['day']]
    start_day = None if day_from is None else breakdown._day(day_from, local).isoformat()  # partial: no baseline
    out_days, uncovered, unknown_days, partial, priors = _days(bs, days, start_day, seasonal, threshold, min_baseline,
                                                               DAY_METRICS, seen=seen, begins=day_begins)
    quality = None
    if tasks is not None:
        task_rows, mine = every if task_rows is None else task_rows, {r['profile'] for r in every}
        joined = outcomes.join(tasks, task_rows, meta, multipliers, deleted=deleted)  # a task whose calls all failed is still a task of that day
        at = {outcomes._key(r): r['started_at'] for r in task_rows}
        whose = {outcomes._key(r): r['profile'] for r in task_rows}
        loose_at = sorted(r['started_at'] for r in task_rows if outcomes.sessionless(r))
        # a task is on a day because of its calls, whether or not they reported usage; one of other profiles only is on none.
        # When one of its sessions has no calls, those may have been of `mine`, and the rest do not say on which day it was
        placed = []
        for j in joined:
            if j['rowbounds'] and not any(whose.get(k) in mine for k in j['rowbounds']):
                if not j['silent']:
                    continue
                j = dict(j, rowbounds={})
            placed.append((j, _task_days(j, at, loose_at, local)))
        quality = dict(tasks=len(joined), joined=sum(bool(j['rowbounds']) for j in joined))
        quality['unjoined'] = quality['tasks'] - quality['joined']
        quality['tasks_with_deleted_calls'] = sum(bool(j['deleted']) for j in joined)
        for x in out_days:
            if any(m['flagged'] and m['direction'] == 'high' for m in x['metrics'].values()):
                x['quality'] = _quality(x['day'], [d for d in priors[x['day']] if d not in stored], placed, len(loose_at))  # tasks are placed by their calls
    # sessions: everything started in the window; the recent ones are scored against all of them
    start = now - (days + 1) * 86400
    lately = [r for r in rows if r['started_at'] is not None and r['started_at'] >= start]
    loose = loose_calls(lately, multipliers, meta)
    srep = breakdown.sessions_report(lately, meta, multipliers, top=10**9)['sessions']
    # sessions with a call of unknown prompt size: their peak has no upper end
    open_peak = {(r['profile'], sid8(r['session_id'])) for r in rows if r['session_id'] and r['input_tokens'] is None}
    for s in srep:
        if s['weighted_unknown_rows']:
            s['weighted'] = None  # a partial sum is withheld
        # a raw rebuild count mostly tracks session length; a storm is a high rebuild RATE
        s['cache_rebuild_rate'] = (round(s['cache_rebuilds'] / s['calls'], 4) if s['cache_rebuilds'] is not None
                                   and s['calls'] >= RATE_MIN_CALLS else None)
        # what each metric can be, whatever the calls did not report: every session stays in every baseline
        lo, hi = s['weighted_bounds']
        peak, rebuilds = s['peak_prompt_tokens'] or 0, s['cache_rebuilds'] or 0
        s['ends'] = dict(
            weighted=(lo, UNBOUNDED if hi is None else hi) if s['weighted'] is None else (s['weighted'],) * 2,
            calls=(s['calls'],) * 2,
            peak_prompt_tokens=(peak, UNBOUNDED if (s['profile'], s['session']) in open_peak else peak))
        if s['calls'] >= RATE_MIN_CALLS:
            s['ends']['cache_rebuild_rate'] = (round(rebuilds / s['calls'], 4),
                                               round((rebuilds + s['cache_write_unknown_calls']) / s['calls'], 4))
    recent = [s for s in srep if s['last_call'] >= _iso(now - recent_days * 86400)]
    out_sessions, unscored, session_metrics = [], 0, []
    bases = {key: [Baseline(b) for b in with_loose([(o['profile'], o['ends'][key]) for o in srep if key in o['ends']], loose, key)]
             for _, key in SESSION_METRICS if any(key in o['ends'] for o in srep)}
    for s in recent:
        metrics = {}
        for name, key in SESSION_METRICS:
            if s[key] is None:
                continue
            own, (base, *others) = s['ends'][key], bases[key]
            if key == 'cache_rebuild_rate':  # bounded 0..1: raw scale; flag only with STORM_MIN rebuilds or more
                m = _metric(s[key], own, base, threshold, min_baseline, FLOORS.get(name), self_in_base=True)
                m['flagged'] = m['flagged'] and s['cache_rebuilds'] >= STORM_MIN
                if not m['flagged'] and m['state'] in ('unexpected_deviation', 'new_activity'):
                    m['state'] = 'expected_variability'
                    if m['direction'] == 'high' and m['score'] is None:
                        m['direction'] = None
                m['cache_rebuilds'] = s['cache_rebuilds']
            else:
                m = _metric(s[key], own, base, threshold, min_baseline, FLOORS.get(name), log=True, self_in_base=True)
            if m['flagged'] and others:  # wherever the calls without a session id belong, this one included
                if key == 'cache_rebuild_rate':
                    own = round(s['cache_rebuilds'] / (s['calls'] + loose['by_profile'].get(s['profile'], 0)), 4), own[1]
                same = [_metric(s[key], own, b, threshold, min_baseline, FLOORS.get(name), log=key != 'cache_rebuild_rate', self_in_base=True)
                        for b in others]
                if m['direction'] != 'high' or not all(x['flagged'] and x['direction'] == 'high' for x in same):
                    _withdraw(m)
            metrics[name] = m
        session_metrics.append(metrics if 'weighted_units' in metrics else dict(metrics, weighted_units=dict(score=None, flagged=False, reason='unknown usage')))
        unscored += not any(m['score'] is not None for m in metrics.values())
        if any(m['flagged'] and m['direction'] == 'high' for m in metrics.values()):
            out_sessions.append(dict(session=s['session'], profile=s['profile'], model=s['model'], last_call=s['last_call'],
                                     metrics={k: m for k, m in metrics.items() if m['flagged']}))
    projects, project_days = None, []
    if by_project:
        projects, unmatched = _projects(rows, meta, now, days, multipliers, local, covered_from, seasonal, threshold, min_baseline,
                                        project_cfg, home_dir or Path.home(), include_projects, days + reach + 1, begins, project_days)
    if lost:
        for m in (m for x in [*out_days, *(x for p in projects or () for x in p['days'])] for m in x['metrics'].values() if m['flagged']):
            _withdraw(m, UNREAD)
        out_sessions = []
        for p in projects or ():
            p['days'] = []
    scored = [m for d in out_days for m in d['metrics'].values()]
    reasons = {}
    for m in scored:
        if m['reason']:
            reasons[m['reason']] = reasons.get(m['reason'], 0) + 1
    days_flagged = sum(any(m['flagged'] for m in d['metrics'].values()) for d in out_days)
    scored_count = sum(m['score'] is not None for m in scored)
    for x in out_days:
        x['judged'] = not lost and any(_judged(*m) for m in x['metrics'].items())
    last = next((x['metrics'] for x in out_days if x['day'] == bs[-1]['day']), None)
    last_why = UNREAD if lost else 'not recorded' if last is None else next(
        (last[k]['reason'] for k in ('weighted_units', 'calls') if not _judged(k, last[k])), None)
    same = ' of the same weekday' if seasonal else ''
    judged = dict(
        days=_kind([x['metrics'] for x in out_days] + ['not recorded'] * len(uncovered) + ['only partly recorded'] * len(partial), days_flagged, 'day',
                   f'{min_baseline} earlier days{same}', lost=lost, last_day_not_judged=last_why),
        sessions=_kind(session_metrics, len(out_sessions), 'session', f'{min_baseline} sessions', f'in the last {recent_days} days', lost))
    if by_project:
        judged['project_days'] = _kind(project_days, sum(len(p['days']) for p in projects), 'project day', f'{min_baseline} earlier days{same} on which it was used', lost=lost)
    out = {'label': LABEL, 'method': SEASONAL_METHOD if seasonal else METHOD, 'threshold': threshold,
           'min_baseline': min_baseline,
            'window': {'days': days, 'from': out_days[0]['day'] if out_days else None,
                       'to': out_days[-1]['day'] if out_days else None, 'timezone': 'local' if local else 'UTC',
                       'baseline_days': reach, 'baseline': 'seasonal' if seasonal else 'rolling',
                       'recent_days': recent_days},
            'days': out_days, 'sessions': out_sessions, 'calls_without_a_session': loose['calls'] if loose else 0,
            'excluded': {'uncovered': uncovered, 'partial_start_day': partial[0] if partial else None,
                         'unknown_usage': {'days': sorted(set(unknown_days)),
                                           'sessions': sum(bool(s['weighted_unknown_rows']) for s in recent)}},
            'judged': judged,
            # nothing could be judged: how many are unusual is unknown, not 0
            'summary': {'metrics_scored': scored_count, 'metrics_not_scored': reasons,
                        'days_flagged': judged['days']['unusual'],
                        'sessions_considered': len(recent), 'sessions_unscored': unscored,
                        'sessions_flagged': judged['sessions']['unusual'] if lost or recent else 0,
                        'states': {k: sum(m['state'] == k for m in scored if 'state' in m)
                                   for k in sorted({m['state'] for m in scored if 'state' in m})}},
            'notes': ['unusual compared with your recent baseline; descriptive, not a cause',
                      'today is partial and not scored', 'weighted units are a proxy, not billing',
                      'cache-read share covers calls that reported cache fields']}
    if past:
        out['window'].update(daily_history=past['days'], daily_history_ends=past['ends'])
    if quality is not None:
        out['outcomes'] = quality
        out['notes'].append('quality = pass rate of joined tasks; verdict from a Newcombe 95% interval for the difference; no claim without enough tasks')
    if by_project:
        out['projects'], out['unmatched'] = projects, unmatched
        out['notes'].append('projects: each scored against its own baseline; unmatched rows (session not found) are counted, not scored')
    since = now - (days + 1) * 86400
    _, failed, other = split_answered(r for r in attempts if r.get('outcome', 'success') != 'success' and (r['started_at'] or 0) >= since)
    out.update(failed_calls_left_out=failed, other_attempts_left_out=other)
    if lost:
        out['notes'].append('nothing is flagged: a ledger could not be read, and its calls belong in every baseline')
    out['alerts'] = _alerts(out)
    return out


def _between(a, b):
    a, b = map(datetime.date.fromisoformat, (a, b))
    return [(a + datetime.timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def _iso(t):
    return datetime.datetime.fromtimestamp(t, breakdown.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def has_high(d):
    xs = d['days'] + d['sessions'] + [x for p in d.get('projects', []) for x in p['days']]
    return any(m['flagged'] and m['direction'] == 'high' for x in xs for m in x['metrics'].values())


def _val(name, v):
    return f'{v:.0%}' if name in ('cache_read_share', 'cache_rebuild_rate') else f'{v:,.0f}' if abs(v) >= 100 else f'{v:g}'


def _line(who, name, m):
    if m['state'] == 'new_activity':
        base = 'too small to compare with' if m['baseline_median'] else 'zero'  # NEAR_ZERO of a floor can be 2,000 tokens
        return (f"{who}  {name.replace('_', ' ')} {_val(name, m['value'])} is new activity: baseline is {base} "
                f"(median {_val(name, m['baseline_median'])}, {m['baseline_days']} baseline values); not scored as an outlier")
    return (f"{who}  {name.replace('_', ' ')} {_val(name, m['value'])} is {m['direction']}: unusual compared with your "
            f"recent baseline (median {_val(name, m['baseline_median'])}, score {m['score']:+.2f}, "
            f"{m['baseline_days']} baseline values)")


def _qline(day, q):
    b = q['baseline']
    side = lambda v: f"{v['passed']}/{v['tasks']} passed" + (f" ({v['pass_rate']:.0%}, 95% CI {v['wilson95'][0]:.0%}-{v['wilson95'][1]:.0%})"
                                                              if v['tasks'] else '')
    if q['verdict'] == 'record incomplete' and q.get('unplaced_tasks'):
        n = q['unplaced_tasks']
        return f"quality {day}: {side(q)} vs baseline {side(b)}: record incomplete: {n} task{'s' * (n > 1)} cannot be placed on a day"
    if q['verdict'] == 'no quality data':
        return f'quality {day}: no quality data (0 tasks that day)'
    diff = (f" (difference {q['difference']:+.0%}, 95% CI {q['difference_ci95'][0]:+.0%} to {q['difference_ci95'][1]:+.0%})"
            if 'difference' in q else '')
    return f"quality {day}: {side(q)} vs baseline {side(b)}: {q['verdict']}{diff}"


def header(d):
    """The first line: the window that was asked for, and which days of it were recorded in full."""
    w = d['window']
    span = f" {w['from']}..{w['to']}" if w['from'] else ': no covered days'
    return (f"anomalies ({d['label']}): last {w['days']} days ({w['timezone']}), recorded in full{span}, {METHOD}, "
            f"flag at |score| >= {d['threshold']:g}, baseline = "
            + (f"same weekday, previous {SEASONAL_WEEKS} weeks" if w.get('baseline') == 'seasonal'
               else f"previous {w['baseline_days']} days") + f" (min {d['min_baseline']})")


def render(d):
    w = d['window']
    lines = [header(d)]
    flags = []
    for x in d['days']:
        flags += [_line(x['day'], n, m) for n, m in x['metrics'].items() if m['flagged']]
        if x.get('silent_profiles') and any(m['flagged'] for m in x['metrics'].values()):
            flags.append(f"  no calls from {', '.join(x['silent_profiles'])} that day (stopped, or not recording)")
        if 'quality' in x and any(m['flagged'] and m['direction'] == 'high' for m in x['metrics'].values()):
            flags.append('  ' + _qline(x['day'], x['quality']))
    flags += [_line(f"session {s['session']}", n, m) for s in d['sessions'] for n, m in s['metrics'].items()]
    flags += [_line(f"project {p['project']} {x['day']}", n, m) for p in d.get('projects', []) for x in p['days']
              for n, m in x['metrics'].items() if m['flagged']]
    kinds = d['judged']
    if UNREAD in kinds['days']['not_judged']:
        lines.append(f'whether a day or session is unusual is unknown: {UNREAD}')
    else:
        lines += [f"{k.replace('_', ' ')}: {x['said']}" for k, x in kinds.items()]
    lines += flags
    s, ex = d['summary'], d['excluded']
    lines.append(f"scored {s['metrics_scored']} day values; not scored: "
                 + (', '.join(f'{v} {k}' for k, v in sorted(s['metrics_not_scored'].items())) or 'none')
                 + f"; {s['sessions_considered'] - s['sessions_unscored']} of {plural(s['sessions_considered'], 'session')} {'has' if s['sessions_considered'] == 1 else 'have'} a score"
                 + (' (one equal to a flat baseline is judged without one)' if s['sessions_unscored'] else ''))
    if d.get('calls_without_a_session'):
        lines.append(f"{d['calls_without_a_session']:,} calls without a session id: a session is flagged only if it stays unusual wherever they belong")
    if 'projects' in d:
        u = d['unmatched']
        lines.append(f"projects scored: {len(d['projects'])}; unmatched (not scored): {plural(u['rows'], 'call')} in {plural(u['sessions'], 'session')} "
                     'with no project (session not found)')
    if 'outcomes' in d:
        o = d['outcomes']
        lines.append(f"outcome tasks: {o['tasks']} loaded, {o['joined']} joined to ledger calls, {o['unjoined']} unjoined"
                     + (f"; {o['tasks_with_deleted_calls']} with calls that were, or may have been, deleted: when they began is not known" if o['tasks_with_deleted_calls'] else ''))
    for p, (a, b) in w.get('daily_history', {}).items():
        lines.append(f'{p}: days {a}..{b} come from the daily history, because their calls have expired')
    if SHORT in kinds['days']['not_judged']:
        lines += [f'{p}: the daily history goes back no further. {why}' for p, why in w.get('daily_history_ends', {}).items()]
    if ex['uncovered']:
        lines.append(f"not recorded (ignored): {len(ex['uncovered'])} days, {ex['uncovered'][0]}..{ex['uncovered'][-1]}")
    if ex.get('partial_start_day'):
        lines.append(f"{ex['partial_start_day']} is only partly recorded: that day is not scored")
    short = sorted({p for x in d['days'] for p in x.get('uncovered_profiles', ())})
    if short:
        lines.append(f"{', '.join(short)} not recorded for part of the baseline: those days are not compared with")
    if d.get('failed_calls_left_out') or d.get('other_attempts_left_out'):
        lines.append(left_out_text(d['failed_calls_left_out'], d['other_attempts_left_out']))
    if ex['unknown_usage']['days'] or ex['unknown_usage']['sessions']:
        lines.append(f"left out of weighted scores (some calls lack usage): days {', '.join(ex['unknown_usage']['days']) or 'none'}; "
                     f"{ex['unknown_usage']['sessions']} sessions")
    return '\n'.join(lines + d['notes'][:1])
