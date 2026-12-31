"""How a stored result was priced, so that a changed price is never read as a changed cost. Rules: docs/measurement.md, "Stored results".

`record` is kept with every result that outlives its calls. Two results are compared only if their records say that they were
priced alike, or once both are priced again with one set of multipliers (`align`). A record holds numbers, versions and the model
names of limits.json: no path, session id or time.
"""

import math
import sys
from functools import lru_cache

from .diagnose import DEFAULT_WEIGHTS, _multiplier
from .measure import total

# Raise RULES when the same calls can give another number or verdict than before: CONTRIBUTING.md, "Measurement rules version".
# Results stored under another number are not compared any more.
RULES = 1
# Raise the number of a reader when it reads other token counts out of the same files or events.
READERS = {'hermes': 1, 'claude-code': 1, 'codex': 1, 'opencode': 1, 'usage-events': 1}
SAME, AGAIN, DIFFERENT, UNKNOWN = 'same', 'priced again', 'priced differently', 'not recorded'
UNLIKE = (DIFFERENT, UNKNOWN)  # the costs cannot be compared
CLOSE = 1e-4  # a multiplier worked out from a rounded figure
_FIELDS = dict(rules=int, weights=dict, multipliers=dict, thresholds=dict, readers=dict, tokenscope=str)


def thresholds():
    """{module.NAME: value} of what decides a stored number or a verdict about it."""
    from . import compress, compressexp, evalharness, experiment, measure  # some of them import this module

    names = {measure: ('CONTEXT_LIMIT', 'OUTPUT_LIMIT'), compress: ('REBUILD_READ_SHARE',),
             experiment: ('THRESHOLD', 'MIN_SESSIONS', 'MIN_SESSIONS_DAYS', 'MIN_DAYS', 'MIX_FLAG', 'CAP', 'IDLE_GAP', 'REBUILD_MIN',
                          'QUALITY_MIN', 'QUALITY_MARGIN', 'HOLD_DAYS', 'SEEN'),
             evalharness: ('MIN_N', 'PASS_THRESHOLD'), compressexp: ('MIN_TASKS', 'MIN_PAIRS', 'MIN_EXPOSED')}
    return {f"{m.__name__.rpartition('.')[2]}.{n}": getattr(m, n) for m, ns in names.items() for n in ns}


@lru_cache(maxsize=1)
def _tokenscope():
    from .cli import _version  # imports everything else

    return str(_version())


def reader_of(profile):
    """Which reader wrote the calls of a profile."""
    agent = str(profile).removeprefix('agent:')
    return 'hermes' if agent == profile else agent if agent in READERS else 'usage-events'


def usable(multipliers):
    """The multipliers that something can be weighed with. JSON files may say Infinity: like diagnose._multiplier, that counts as not
    given. A record that held it could not be read again (`valid`), and with it the run it belongs to."""
    return {k: v for k, v in (multipliers or {}).items() if 0 < v <= sys.float_info.max}


def record(multipliers, profiles):
    """What a result priced now, from calls of `profiles`, has to say about it."""
    return dict(rules=RULES, tokenscope=_tokenscope(), weights=dict(DEFAULT_WEIGHTS), multipliers=usable(multipliers),
                thresholds=thresholds(), readers={k: READERS[k] for k in sorted({reader_of(p) for p in profiles})})


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def valid(rec):
    """Is this a whole record? One of another version may hold more."""
    return (isinstance(rec, dict) and all(isinstance(rec.get(k), t) for k, t in _FIELDS.items()) and set(DEFAULT_WEIGHTS) <= set(rec['weights'])
            and all(_number(x) for k in ('weights', 'multipliers', 'thresholds', 'readers') for x in rec[k].values())
            and all(x > 0 for x in rec['multipliers'].values()))


def whole(parts):
    """Is this a `by_model` list that align can price?"""
    size = lambda x: _number(x) and x >= 0  # noqa: E731
    return isinstance(parts, list) and all(
        isinstance(p, dict) and {'model', 'multiplier', 'weighted', 'least', 'most'} <= set(p) and isinstance(p['model'], (str, type(None)))
        and _number(p['multiplier']) and p['multiplier'] > 0 and size(p['least']) and all(p[k] is None or size(p[k]) for k in ('weighted', 'most'))
        for p in parts)


def differences(a, b):
    """What sets the rules behind two records apart, in words. Not the multipliers: those can be applied again. A reader counts only
    if both used it. The TokenScope version is for the reader of the record: what matters about it has a number here."""
    out = [] if a['rules'] == b['rules'] else [f"measurement rules version {a['rules']} and {b['rules']}"]
    for key, what in (('weights', 'token weight'), ('thresholds', 'threshold'), ('readers', 'version of the reader')):
        x, y = a[key], b[key]
        for k in sorted(x.keys() & y.keys() if key == 'readers' else x.keys() | y.keys()):
            if x.get(k) != y.get(k):
                out.append(f"{what} {k}: {x.get(k, 'none')} and {y.get(k, 'none')}")
    return out


def outdated(rec):
    """`differences` between a stored record and one that a result would get now, whichever agents' calls that counts."""
    return differences(rec, dict(record({}, ()), readers=READERS))


def _dearest(multipliers):
    return max([1.0, *multipliers.values()])  # as capture.load prices a call whose model is not known


def _parts(cost, weights):
    """The units of an attempt before any multiplier, per model: [dict(model, multiplier, weighted, least, most)]. A cost stored without
    them gives them only if its token counts are whole and of one model. None: it cannot be priced again."""
    if 'by_model' in cost:
        return cost['by_model']
    bounds = cost.get('weighted_bounds')
    if cost['status'] != 'known':  # from 0 without an upper end: there is nothing in it that has a price
        return [] if bounds in (None, [0, None]) else None
    if not cost['weighted'] and (not bounds or bounds == [0, 0]):
        return []
    whole = bounds[0] == bounds[1] if bounds else cost.get('failed_unknown_calls', cost.get('failed_calls')) == 0
    i, o, r, w = (cost.get(k) for k in ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens'))
    models = cost.get('models')
    if not whole or not isinstance(models, list) or len(models) != 1 or not all(map(_number, (i, o, r, w))) or r + w > i:
        return None
    unit = (i - r - w) * weights['uncached'] + r * weights['cache_read'] + w * weights['cache_write'] + o * weights['output']
    if unit <= 0:
        return None
    return [dict(model=None if models[0] == 'unknown' else models[0], multiplier=cost['weighted'] / unit, weighted=unit, least=unit, most=unit)]


def _price(cost, parts, factor, gap):
    """`cost` priced with factor(model). gap: what a use without a model is multiplied by to get from the old price to the new."""
    out = dict(cost)
    if cost['status'] == 'known':
        out['weighted'] = round(total(p['weighted'] and p['weighted'] * factor(p['model']) for p in parts) or 0.0, 3)
    beyond = cost.get('capture_gap')
    if beyond is not None:
        beyond = out['capture_gap'] = round(beyond * gap, 3)
    if 'weighted_bounds' in cost:
        open_ = cost['weighted_bounds'][1] is None or any(p['most'] is None for p in parts)
        out['weighted_bounds'] = [round(sum(p['least'] * factor(p['model']) for p in parts), 3),
                                  None if open_ else round(sum(p['most'] * factor(p['model']) for p in parts) + (beyond or 0), 3)]
        if 'weighted_max' in cost:
            out['weighted_max'] = out['weighted_bounds'][1]
    return out


def of_kept(rec, multipliers, profiles):
    """(multipliers to price later calls of `profiles` with, why a kept result cannot be compared with them or None). `rec`: its record,
    None when it was kept before there was one. Its own multipliers are used, so that limits.json can change under it."""
    if rec is None:
        return multipliers, 'pricing not recorded: it was kept before TokenScope stored the multipliers with it. To watch the cost, measure the change in a new experiment'
    if not valid(rec):
        raise ValueError('not a pricing record')
    apart = differences(rec, record(multipliers, profiles))
    return rec['multipliers'], (f"priced differently ({'; '.join(apart)}). To watch the cost, measure the change in a new experiment" if apart else None)


def _list(names):
    names = sorted(set(names))
    return ', '.join(names[:3]) + (f' and {len(names) - 3} more' if len(names) > 3 else '')


def align(runs):
    """Make the costs of several runs comparable. runs: [(name, record or None, attempts)], the oldest first.

    -> (status, words or None, [attempts of each run]). SAME: nothing was changed. AGAIN: every cost was priced again with the
    multipliers of one run, the newest that says what every model costs. DIFFERENT or UNKNOWN: they cannot be made comparable, the costs
    are as stored, and no verdict may be read off them."""
    stored, records = [a for *_, a in runs], [r for _, r, _ in runs if r]
    silent = [name for name, r, _ in runs if not r]
    for r in records[1:]:
        if apart := differences(records[0], r):
            return DIFFERENT, f"priced differently ({'; '.join(apart)}): make the runs again with one version of TokenScope to compare their cost", stored
    if not silent and all(r['multipliers'] == records[0]['multipliers'] for r in records):
        return SAME, None, stored
    weights = records[0]['weights'] if records else DEFAULT_WEIGHTS
    parts = [[_parts(a['cost'], weights) for a in attempts] for attempts in stored]
    if blind := [name for (name, *_), ps in zip(runs, parts) if None in ps]:
        if silent:
            return UNKNOWN, _not_recorded(silent), stored
        return DIFFERENT, f'priced with different multipliers, and {_list(blind)} did not keep what is needed to price it again: make the runs again', stored
    seen = [{p['model']: p['multiplier'] for a in ps for p in a} for ps in parts]
    gaps = any(a['cost'].get('capture_gap') is not None for attempts in stored for a in attempts)
    # what a run multiplied a model by: any model by its record, without one those it used. None: it does not say
    says = [(lambda m, r=r, s=s: _multiplier(m, r['multipliers']) if r else 1.0 if m is None else s.get(m)) for (_, r, _), s in zip(runs, seen)]
    largest = [_dearest(r['multipliers']) if r else None for _, r, _ in runs]
    models = sorted({m for s in seen for m in s}, key=str)
    table = {m: [f(m) for f in says] for m in models}
    if gaps:
        table['use whose model is not known'] = largest
    alike = lambda xs: None not in xs and all(math.isclose(x, xs[0], rel_tol=CLOSE) for x in xs)  # noqa: E731
    if all(map(alike, table.values())):
        return SAME, silent and f'{_list(silent)}: the multipliers were not recorded; the stored token counts show that they were the same' or None, stored
    chosen = next((k for k in reversed(range(len(runs))) if all(xs[k] is not None for xs in table.values())), None)
    if chosen is None or gaps and silent:
        return UNKNOWN, _not_recorded(silent), stored
    again = [[dict(a, cost=_price(a['cost'], p, says[chosen], largest[chosen] / largest[k] if gaps else 1)) for a, p in zip(attempts, ps)]
             for k, (attempts, ps) in enumerate(zip(stored, parts))]
    changed = '; '.join(f"{m or 'calls without a model'}: {' and '.join(dict.fromkeys('not recorded' if x is None else f'{x:.4g}' for x in xs))}"
                        for m, xs in table.items() if not alike(xs))
    return AGAIN, f'every run was priced again with the multipliers of {runs[chosen][0]}, because they were not priced alike ({changed})', again


def _not_recorded(names):
    return (f'pricing not recorded in {_list(names)}, and the stored tokens do not show it: a changed multiplier could look like a changed cost. '
            'Make these runs again to compare their cost')
