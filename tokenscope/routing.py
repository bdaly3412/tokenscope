"""`tokenscope route simulate POLICY`: replay recorded traffic through a routing policy offline. An ESTIMATE in weighted
proxy units, not money; nothing here calls a model, routes a request or changes any setting.

A policy may only use what a router knows BEFORE it sends the request (call kind, auxiliary task, profile, recorded
model, prompt size, position in the session). Anything that is only known afterwards (output size, duration, errors,
the outcome) is refused, because a policy that peeks at it would look better here than it could ever be live.

Cost: each re-routed row is priced at the target's configured multiplier on its recorded tokens, inside a sensitivity
band on token volume. A call on a model the session was not on just before cannot read that model's prompt cache, so its
cache reads are charged as writes (switch penalty, on by default, pessimistic): a main call that moves, a session's first
call that moves, a call that returns to its recorded model after a moved call, and a moved auxiliary call. A change of
model that was already in the recording is not charged. A prompt size the ledger did not record matches no size rule.
Quality: never simulated. The report shows, beside the cost, what the recorded outcomes say about each target model."""

import bisect
import json
import math
import re
import sqlite3
import sys
import time
from collections import defaultdict

from . import outcomes, sources
from .core import base_model, identifier, model_id
from .counterfactual import DEFAULT_BAND, InputError, _in, _p, _rate, by_model, lost_calls, parse_band, price_factor, rate_ends, units
from .diagnose import DEFAULT_WEIGHTS, usage_known
from .measure import UNBOUNDED, answered, bounds, claim_bounds, model_of, public

SCHEMA = 'tokenscope.route.v1'
LABEL = 'SIMULATION, bounded by stated assumptions; weighted proxy units, not money; quality NOT simulated'
MAX_POLICY_BYTES = 1 << 20
MAX_RULES = 100
KINDS = ('main', 'auxiliary')
LIST_KEYS = ('aux_task', 'profile', 'model')
NUM_KEYS = ('input_tokens_lt', 'input_tokens_gte', 'call_index_lt', 'call_index_gte')
ALLOWED_WHEN = ('kind',) + LIST_KEYS + NUM_KEYS
HINDSIGHT = re.compile(r'output|reason|duration|latency|elapsed|ended|outcome|error|status|finish|retry|cache|cost|weighted|pass|score|quality', re.I)
CAVEATS = (
    'quality is not simulated: the quality block shows only recorded outcomes on each target model, which ran different tasks',
    'the penalty applies to a call that moves, to a call that returns to its recorded model after a moved one, and to a moved auxiliary call; a cache still warm on the new model is ignored',
    'call_index counts successful main calls from the start of the recorded session; a call that has no session id, or may follow one that has none, has no certain index: where that decides its route or its cache, no saving is claimed from it',
    'a row whose recorded model is already the routed model is left as recorded',
)


class PolicyError(InputError):
    pass


def _ident(v, what):
    if not isinstance(v, str) or not identifier(v):
        raise PolicyError(f'{what} must be a plain identifier string')
    return v


def _model(v, what):
    if not model_id(v):
        raise PolicyError(f'{what} must be a model name: a plain identifier, optionally ending in one suffix such as [1m]')
    return v


def _names(v, what):
    v = [v] if isinstance(v, str) else v
    if not isinstance(v, list) or not v or len(v) > 32:
        raise PolicyError(f'{what} must be a string or a list of 1-32 strings')
    return tuple(_ident(x, what) for x in v)


def _when(w, where):
    if not isinstance(w, dict) or not w:
        raise PolicyError(f'{where}: "when" must be a non-empty object')
    out = {}
    for k, v in w.items():
        if k not in ALLOWED_WHEN:
            hint = ' (not known before the call is sent; a router cannot use it)' if HINDSIGHT.search(str(k)) else ''
            raise PolicyError(f'{where}: unknown condition {k!r}{hint}; allowed: {", ".join(ALLOWED_WHEN)}')
        if k == 'kind':
            if v not in KINDS:
                raise PolicyError(f'{where}: kind must be main or auxiliary')
            out[k] = v
        elif k in LIST_KEYS:
            out[k] = _names(v, f'{where}: {k}')
        else:
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise PolicyError(f'{where}: {k} must be an integer >= 0')
            out[k] = v
    if ('call_index_lt' in out or 'call_index_gte' in out) and out.get('kind') != 'main':
        raise PolicyError(f'{where}: call_index needs "kind": "main"')
    return out


def parse_policy(data):
    if not isinstance(data, dict):
        raise PolicyError('policy must be a JSON object')
    extra = set(data) - {'name', 'default', 'rules'}
    if extra:
        raise PolicyError(f'unknown policy keys: {sorted(extra)}')
    rules = data.get('rules')
    if not isinstance(rules, list) or not rules or len(rules) > MAX_RULES:
        raise PolicyError(f'"rules" must be a list of 1-{MAX_RULES} rules')
    out, seen = [], set()
    for i, r in enumerate(rules, 1):
        where = f'rule {i}'
        if not isinstance(r, dict) or set(r) - {'id', 'when', 'route_to'} or 'when' not in r or 'route_to' not in r:
            raise PolicyError(f'{where}: expected an object with "when" and "route_to" (and optionally "id")')
        rid = _ident(r.get('id', f'rule{i}'), f'{where}: id')
        if rid in seen or rid == 'default':
            raise PolicyError(f'{where}: duplicate or reserved id {rid!r}')
        seen.add(rid)
        out.append(dict(id=rid, when=_when(r['when'], where), route_to=_model(r['route_to'], f'{where}: route_to')))
    default = data.get('default')
    return dict(name=_ident(data.get('name', 'policy'), 'name'), rules=out,
                default=None if default is None else _model(default, 'default'))


def _no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise PolicyError(f'duplicate key {next(k for k in keys if keys.count(k) > 1)!r}: the last one would silently win')
    return dict(pairs)


def _no_constant(name):
    raise PolicyError(f'{name} is not valid in a policy')


def load_policy(path):
    try:
        with open(path, 'rb') as f:
            raw = f.read(MAX_POLICY_BYTES + 1)
        if len(raw) > MAX_POLICY_BYTES:
            raise PolicyError(f'{path} is larger than {MAX_POLICY_BYTES} bytes')
        return parse_policy(json.loads(raw.decode('utf-8'), object_pairs_hook=_no_duplicates, parse_constant=_no_constant))
    except OSError as e:
        raise PolicyError(f'cannot read {path}: {e.strerror or e}') from None
    except (ValueError, RecursionError) as e:
        if isinstance(e, PolicyError):
            raise
        raise PolicyError(f'{path} is not valid JSON: {e}') from None


def _matches(when, row, model, index):
    if 'kind' in when and row['kind'] != when['kind']:
        return False
    if 'aux_task' in when and row.get('aux_task') not in when['aux_task']:
        return False
    if 'profile' in when and row['profile'] not in when['profile']:
        return False
    if 'model' in when and not (model and any(m in model for m in when['model'])):
        return False
    size = row.get('input_tokens')
    if 'input_tokens_lt' in when and not (size is not None and size < when['input_tokens_lt']):
        return False  # a prompt size the ledger did not record matches no size condition
    if 'input_tokens_gte' in when and not (size is not None and size >= when['input_tokens_gte']):
        return False
    for k, ok in (('call_index_lt', lambda i, x: i < x), ('call_index_gte', lambda i, x: i >= x)):
        if k in when and (index is None or not ok(index, when[k])):
            return False
    return True


def _same(a, b):
    a, b = base_model(a or ''), base_model(b or '')
    return bool(a and b and (a in b or b in a))


def _spots(marks, least, most):
    """The places in its session, from `least` to `most`, that rules with the limits `marks` can tell apart."""
    return sorted({least} | ({x for m in marks for x in (m - 1, m) if least < x <= most} if most > least else set()))


def _possible_targets(policy, row, model, index):
    """Where a call without usage may have been sent. Its prompt size may be missing too, though a router would have known it:
    then a rule that only fails on size might have applied."""
    out = set()
    for x in policy['rules']:
        if _matches(x['when'], row, model, index):
            return out | {x['route_to']}
        if row.get('input_tokens') is None and _matches({k: v for k, v in x['when'].items() if not k.startswith('input_tokens')}, row, model, index):
            out.add(x['route_to'])
    return out | {policy['default']}


def _missing_targets(policy, profile):
    """Where a call of `profile` may be sent of which nothing else is known, and whether it is certain to be sent somewhere."""
    out = set()
    for x in policy['rules']:
        if profile in x['when'].get('profile', (profile,)):
            out.add(x['route_to'])
            if x['when'].keys() <= {'profile'}:
                return out, True
    return out | ({policy['default']} if policy['default'] else set()), bool(policy['default'])


SLOW_START_S = 30  # without Hermes' own call count, a first call this long after its session began may not be the first


def simulate(rows, meta, multipliers, policy, since=None, band=DEFAULT_BAND, switch_penalty=True, made=None, lost=None, silent=None, gaps=None, deleted=None):
    """rows: every attempt in the ledger (call_index needs each session from its first call); `since` limits which are priced.
    A call without usage is in neither total. `saving_established`: the high end is below the recorded cost even if every such
    call the policy affects used the least it can have on its own model and the most on the new one. The same goes for a call
    whose place in its session is not certain, because it or an earlier call of its profile has no session id or because calls
    of its session are missing, when that decides where it is sent or whether it finds a warm cache. And for main calls that
    are not in the ledger at all, if the policy could move one: it may have cost anything there. `made`, `lost`,
    `silent`: outcomes.count_main, lost_calls and not_recorded of the whole ledger, when `rows` is only a part of it.
    `gaps`: {(profile, session id): units} of the sessions of the window whose source counted more use than their calls hold
    (capture.load with `cold`, then within). Model, kind, size, position and cache of those calls are unknown. So where the policy
    could move one, all of it may have cost nothing before and its most after, and a recorded call of that session has no certain
    place and may follow a moved call. `deleted` (outcomes.Deleted.load): the calls that are left of a session that lost some have no
    certain place either, and the first of them may follow a moved call."""
    targets = sorted({r['route_to'] for r in policy['rules']} | ({policy['default']} if policy['default'] else set()))
    for t in targets:
        f = price_factor(t, multipliers)
        if f is None or f <= 0:
            raise PolicyError(f'no multiplier configured for {t!r}: cannot price it (pass --multipliers \'{{"{t}": <factor>}}\' or set it in limits.json)')
    factor = {t: price_factor(t, multipliers) for t in targets}
    rows = sorted(rows, key=lambda r: (r['started_at'] or 0, r['event_id']))
    lost = outcomes.lost_calls(rows, meta) if lost is None else lost
    silent = outcomes.not_recorded(rows, meta) if silent is None else silent
    made, first = outcomes.count_main(rows) if made is None else made, {}  # first: session -> time of its first call seen
    last, count = {}, defaultdict(int)  # session -> (previous simulated model, was it moved, its recorded model) / main calls so far
    marks = {x['when'][k] for x in policy['rules'] for k in ('call_index_lt', 'call_index_gte') if k in x['when']}
    mains, loose, strays = defaultdict(int), defaultdict(list), defaultdict(dict)  # per profile; strays: {(model, moved): last time}
    follows = defaultdict(bool)  # has a call of this profile moved
    seen, unsure_of, unplaced = {}, set(), 0  # session -> time of its last call / sessions whose last model is uncertain
    per, left_out, assumed, assumed_moved, priced, back = {}, 0, 0, 0, 0, 0
    totals = dict(actual=0.0, sim=[0.0, 0.0, 0.0], penalty=0.0)
    cut = {}  # session -> were, or may calls from before its first one here have been, deleted
    failed, unseen = 0, [0, 0.0, 0.0]  # calls without usage that the policy affects: how many, least recorded, most simulated
    routed = defaultdict(lambda: dict(calls=0, prompt_tokens=0, actual=0.0))
    lo, hi = band
    missing = sum(lost.values()) if policy['default'] or any(x['when'].get('kind') != 'auxiliary' and 'aux_task' not in x['when'] for x in policy['rules']) else 0
    if missing:
        unseen[0], unseen[2] = missing, UNBOUNDED
    gaps, gapped, dearest = gaps or {}, set(), max([1.0, *(multipliers or {}).values()])
    beyond = 0.0  # most that the missing calls of these sessions can cost under the policy
    for key, size in gaps.items():
        ends, sure = _missing_targets(policy, key[0])
        if ends:  # one that stays may follow a moved call and find no cache; what its own model costs is not known
            gapped.add(key)
            beyond += size * max([hi * factor[t] for t in ends] + ([dearest] if switch_penalty and not sure else []))
    since_ts = since if since is not None else float('-inf')
    for r in rows:
        main, ok = r['kind'] == 'main', answered(r)
        sid = r.get('session_id')
        model = model_of(r, meta) if sid else r.get('model')
        who, at, spots, began, gone = r['profile'], r['started_at'] or 0, [None], float('-inf'), 0
        sid = sid and (who, sid)  # an id is one session per profile
        if main:
            began = outcomes._started(meta, sid) if sid else None
            if sid:  # how many of its calls the ledger may lack
                first.setdefault(sid, at)
                short = outcomes.calls_missing(meta, sid, made[sid])
                gone = (outcomes._recorded(meta, sid, 'calls') - made[sid] if short else
                        float('inf') if short is None and began is not None and first[sid] - began > SLOW_START_S else 0)
                if deleted and sid not in cut:
                    cut[sid] = bool(deleted.of(*sid) or deleted.maybe(who, began, at))
            if sid in gapped or cut.get(sid):
                gone = float('inf')
            began = float('-inf') if began is None else began
            most = gone + count[sid] + len(loose[who]) - bisect.bisect_left(loose[who], began) if sid else mains[who]
            spots = _spots(marks, count[sid] if sid else 0, most)
            if ok:
                mains[who] += 1
                if sid:
                    count[sid] += 1
        # The routing decision uses only what a router knows before sending, so it does not wait for usage to be recorded
        rules = [next((x for x in policy['rules'] if _matches(x['when'], r, model, i)), None) for i in spots]
        rule = rules[0]
        target = rule['route_to'] if rule else policy['default']
        rid = rule['id'] if rule else 'default'
        moves = target is not None and not _same(target, model)
        effective = target if moves else model
        sent = {None if t is None or _same(t, model) else t for t in (x['route_to'] if x else policy['default'] for x in rules)}  # None: stays
        since_last = seen.get(sid, began)
        unsure = bool(switch_penalty and main and (  # it may follow a call on another model that nothing ties to its session
            sid in unsure_of or sid in gapped or gone and (gone != float('inf') or sid not in seen) or any(t >= since_last and (not _same(e, effective) if moves else m) for (e, m), t in strays[who].items())))
        if main and ok and sid:
            seen[sid] = at
            (unsure_of.add if len(sent) > 1 else unsure_of.discard)(sid)
        elif main and ok:
            loose[who].append(at)
        if main and sid:  # state follows every earlier call, in the window or not; None = first call of the session
            prev, prev_moved, prev_rec = last.get(sid, (None, False, None))
            if ok:
                last[sid] = (effective, moves, model)
            # a call on a model the session was not on just before cannot read that model's cache: moving away, and moving
            # back to the model a moved call left. A model change that is already in the recording is not charged.
            cold = switch_penalty and ((prev is None and moves) or (prev is not None and not _same(prev, effective) and (moves or (prev_moved and _same(prev_rec, model)))))
        else:  # auxiliary or sessionless: nothing carries over, so a moved call starts cold
            cold = switch_penalty and moves
        unsure = unsure or bool(switch_penalty and main and not sid and not moves and follows[who])
        if main and ok:  # after the checks above: a call does not follow itself
            follows[who] = follows[who] or sent != {None}  # a call without a session id may continue this one
            if not sid:
                strays[who].update({(t or model, t is not None): at for t in sent})
        if (r['started_at'] or 0) < since_ts:
            continue
        unsure = unsure and not cold
        if not usage_known(r):
            left_out, failed = left_out + ok, failed + (not ok)
            ends = [t for t in set().union(*(_possible_targets(policy, r, model, i) for i in spots)) if t is not None and not _same(t, model)]
            if ends or cold or unsure:
                own = price_factor(model, multipliers)
                worst = dict(r, cached_input_tokens=None, cache_write_tokens=None)  # on a cold cache any of it may be a write
                unseen[0] += 1
                unseen[1] += bounds(r, DEFAULT_WEIGHTS, 1.0 if own is None else own)[0]
                unseen[2] += claim_bounds(worst, DEFAULT_WEIGHTS, max([factor[t] for t in ends] or [1.0 if own is None else own]))[1] * (hi if ends else 1.0)
            continue
        f_act = price_factor(model, multipliers)
        if f_act is None:
            f_act, assumed = 1.0, assumed + 1
        actual = units(r, f_act)
        if len(sent) > 1 or unsure:
            worst = max(units(r, factor[t] if t else f_act, 1.0, switch_penalty) * (hi if t else 1.0) for t in sent)
            now = units(r, factor[target] if moves else f_act, 1.0, cold) * (hi if moves else 1.0)
            if len(sent) > 1 or worst > now:
                unplaced += 1
                unseen[0], unseen[1], unseen[2] = unseen[0] + 1, unseen[1] + actual, unseen[2] + worst
                assumed_moved += price_factor(model, multipliers) is None
                continue
        priced += 1
        totals['actual'] += actual
        if not moves:
            delta = units(r, f_act, 1.0, True) - actual if cold else 0.0
            for i in range(3):
                totals['sim'][i] += actual + delta
            totals['penalty'] += delta
            back += delta > 0
            continue
        raw, plain = units(r, factor[target], 1.0, cold), units(r, factor[target])
        p = per.setdefault(rid, dict(rule=rid, route_to=target, calls=0, actual=0.0, sim=[0.0, 0.0, 0.0], penalty=0.0))
        p['calls'] += 1
        p['actual'] += actual
        assumed_moved += price_factor(model, multipliers) is None
        for i, ratio in enumerate((lo, 1.0, hi)):
            p['sim'][i] += raw * ratio
            totals['sim'][i] += raw * ratio
        p['penalty'] += raw - plain
        totals['penalty'] += raw - plain
        m = routed[target]
        m['calls'] += 1
        m['prompt_tokens'] += r['input_tokens']
        m['actual'] += actual
    moved = sum(p['actual'] for p in per.values())
    rounded = lambda xs: [round(x, 2) for x in xs]
    rules = [dict(rule=p['rule'], route_to=p['route_to'], calls_moved=p['calls'], actual_units=round(p['actual'], 2),
                  simulated_units=rounded(p['sim']), switch_penalty_units=round(p['penalty'], 2)) for p in per.values()]
    change = lambda s: None if not totals['actual'] or unseen[0] or gaps else round((s / totals['actual'] - 1) * 100, 1)
    # simulated_units / change_pct are ordered (token-ratio low, 1.0, token-ratio high)
    return dict(schema=SCHEMA, label=LABEL, policy=policy['name'], token_ratio_band=list(band), switch_penalty=switch_penalty,
                calls_priced=priced, calls_of_unknown_position=unplaced, calls_not_in_ledger=missing, profiles_not_recorded=silent,
                calls_unknown_usage_left_out=left_out, failed_calls_left_out=failed,
                unknown_moved=dict(calls=unseen[0], recorded_at_least=public((unseen[1], UNBOUNDED))[0], simulated_at_most=public((0, unseen[2]))[1]),
                capture_gap_sessions=len(gaps), capture_gap_simulated_at_most=public((0, beyond))[1],
                saving_established=not assumed_moved and totals['sim'][2] + unseen[2] + beyond < totals['actual'] + unseen[1], calls_moved=sum(p['calls'] for p in per.values()),
                actual_assumed_multiplier_calls=assumed, moved_calls_with_assumed_baseline=assumed_moved, actual_units=round(totals['actual'], 2),
                simulated_units=rounded(totals['sim']), change_pct=[change(s) for s in totals['sim']],
                share_of_actual_units_moved=None if not totals['actual'] else round(moved / totals['actual'], 4),
                switch_penalty_units=round(totals['penalty'], 2), unmoved_calls_on_a_cold_cache=back, rules=rules,
                routed_models={m: dict(calls=v['calls'], prompt_tokens=v['prompt_tokens'], actual_units_moved=round(v['actual'], 2),
                                       multiplier=factor[m]) for m, v in sorted(routed.items())},
                targets=targets)


def quality_evidence(tasks, rows, meta, multipliers, targets, quality_target=None, window_profiles=None, damaged=None, gaps=None, deleted=None):
    """What recorded outcomes say about each target model (tasks it carried >= 80% of): observed, never simulated. Tasks whose
    model is not established widen every interval, so they can only take a verdict away, as does a `damaged` store
    (outcomes.load_store). 'may_contradict': with those tasks' rejections on the model and their passes elsewhere, it could be below the target.
    `gaps`: capture.load, `deleted`: outcomes.Deleted.load."""
    joined, loose = by_model(tasks, rows, meta, multipliers, window_profiles, gaps, deleted)
    out = {}
    for m in targets:
        ts = [t for t in joined if _in(t['_model'], m)]
        k, n = sum(bool(t['passed']) for t in ts), len(ts)
        w = rate_ends(ts, loose)
        verdict = ('no recorded tasks on this model' if not n else
                   'no quality target set' if quality_target is None else
                   'meets target' if w[0] >= quality_target else 'below target' if w[1] < quality_target else 'unclear')
        if damaged:
            w, verdict = w and [0.0, 1.0], f'no verdict: {damaged}'
        out[m] = dict(tasks=n, passed=k, pass_rate=_rate(k, n), wilson95=w, small_sample=n < outcomes.MIN_RELIABLE_N, verdict=verdict)
        firm = [t for t in ts if t['link'] == 'session']
        passes, fails = sum(bool(t['passed']) for t in firm), sum(not t['passed'] for t in loose)
        if quality_target is not None and loose and len(firm) + fails and outcomes.wilson(passes, len(firm) + fails)[1] < quality_target:
            out[m]['may_contradict'] = True
    gate = ('no outcome data' if not tasks else 'not verified: no quality target set' if quality_target is None else
            'verified' if out and all(v['verdict'] == 'meets target' for v in out.values()) else 'not verified')
    return dict(by_model=out, **({'damaged': damaged} if damaged else {}), tasks_loaded=len(tasks), tasks_joined=len(joined), tasks_without_a_known_model=len(loose),
                tasks_with_deleted_calls=lost_calls(joined, loose), quality_target=quality_target, gate=gate)


def unseen_text(d):
    """One line about the calls a policy affects that are in neither total."""
    u = d['unknown_moved']
    most = 'any amount' if u['simulated_at_most'] is None else f"up to {u['simulated_at_most']:,} units"
    what = ' or '.join(['did not report their usage'] + ['cannot be placed in a session'] * bool(d['calls_of_unknown_position'])
                       + ['are missing from the ledger'] * bool(d['calls_not_in_ledger']))
    return (f"{u['calls']:,} calls this policy affects {what} and could cost {most} on the new model: "
            + ('the saving holds even then' if d['saving_established'] else 'no saving is established'))


def gap_text(d):
    """One line about use that a source counted and stored no call for."""
    n, most = d['capture_gap_sessions'], d['capture_gap_simulated_at_most']
    head = f"the source of {n:,} session{'s' if n > 1 else ''} counted more use than {'their' if n > 1 else 'its'} recorded calls hold, so the actual units are a lower bound: "
    if most == 0:
        return head + 'this policy could move none of it'
    return head + (f"it could cost {'any amount' if most is None else f'up to {most:,} units'} under this policy, and "
                   + ('the saving holds even then' if d['saving_established'] else 'no saving is established'))


def not_recorded_text(names):
    """One line about profiles a report over all profiles says nothing about (outcomes.not_recorded)."""
    return f"no calls of {', '.join(names)} are in the ledger, though Hermes counted some: this says nothing about {'them' if len(names) > 1 else 'it'}"


def render(d):
    q = d['quality']
    cell = lambda x: 'unknown' if x is None else f'{x:+z.1f}%'
    lines = [f"tokenscope route simulate: policy {d['policy']!r} ({d['label']})",
             f"calls priced {d['calls_priced']:,} (left out: {d['calls_unknown_usage_left_out']:,} answers with unknown usage, {d['failed_calls_left_out']:,} failed calls); moved {d['calls_moved']:,} "
             f"= {_p(d['share_of_actual_units_moved'])} of actual units; switch penalty {'on' if d['switch_penalty'] else 'off'} "
             f"({d['switch_penalty_units']:,.0f} units)",
             f"actual {'at least ' if d['capture_gap_sessions'] else ''}{d['actual_units']:,.0f} units -> simulated {d['simulated_units'][1]:,.0f} ({cell(d['change_pct'][1])}; "
             f"band {d['simulated_units'][0]:,.0f}-{d['simulated_units'][2]:,.0f}, {cell(d['change_pct'][0])} to {cell(d['change_pct'][2])})"]
    if d['unknown_moved']['calls']:
        lines.append(unseen_text(d))
    if d['capture_gap_sessions']:
        lines.append(gap_text(d))
    if d['profiles_not_recorded']:
        lines.append(not_recorded_text(d['profiles_not_recorded']))
    if d['unmoved_calls_on_a_cold_cache']:
        lines.append(f"{d['unmoved_calls_on_a_cold_cache']:,} calls that stay on their recorded model follow a moved call and pay the cache penalty")
    if d['moved_calls_with_assumed_baseline']:
        lines.append(f"WARNING: {d['moved_calls_with_assumed_baseline']:,} moved calls ran on a model with no multiplier; their baseline counts 1.0, so the saving on them is not known")
    lines.append(f"quality gate: {q['gate'].upper()} (savings are not a result until this reads verified)")
    for r in d['rules']:
        lines.append(f"  {r['rule']:<14} -> {r['route_to']:<22} moved {r['calls_moved']:>6,}  actual {r['actual_units']:>11,.0f}  "
                     f"simulated {r['simulated_units'][1]:>11,.0f}  (penalty {r['switch_penalty_units']:,.0f})")
    lines.append('recorded quality on each target model (different tasks than the ones re-routed):')
    if q.get('damaged'):
        lines.append(f"  {q['damaged']}")
    if q['tasks_without_a_known_model']:
        lines.append(f"  {q['tasks_without_a_known_model']} tasks may have run on any model; they widen the ranges below")
    if q['tasks_with_deleted_calls']:
        lines.append(f"  {q['tasks_with_deleted_calls']} tasks: {outcomes.LOST}, so which model did them is not known")
    for m, v in q['by_model'].items():
        ci = '' if not v['wilson95'] else f" [{_p(v['wilson95'][0])}-{_p(v['wilson95'][1])}]"
        lines.append(f"  {m}: {v['passed']}/{v['tasks']} passed{ci}" + (' (small sample)' if v['tasks'] and v['small_sample'] else '')
                     + f" - {v['verdict']}")
    lines += ['caveats:'] + [f'  - {c}' for c in CAVEATS]
    return '\n'.join(lines)


def run(args):
    from . import capture, refresh  # they load the history and the readers of the agents' files

    home = sources.hermes_home(args.home)
    try:
        band = parse_band(args.token_ratio)
        policy = load_policy(args.policy)
        if args.since is not None and args.results:
            raise InputError('--since filters the outcome store; it cannot be combined with --results')
        mult = {**(sources.load_config(home).get('multipliers') or {}), **(args.multipliers or {})}
        sources.require_readable(home)
        all_rows, meta = sources.load_attempts(home), sources.load_sessions(home)  # outcome joins follow delegation across every profile
        rows = [r for r in all_rows if not args.profile or r['profile'] in args.profile]
        try:
            tasks, stats = (outcomes.load_tasks(args.results, args.format), {}) if args.results else outcomes.load_store(home, args.since)
        except outcomes.NoOutcomes as e:
            tasks, stats = [], dict(damaged=e.damaged)
    except (InputError, outcomes.InputError) as e:
        print(f'tokenscope route: {e}', file=sys.stderr)
        return 3
    except (OSError, sqlite3.Error, ValueError) as e:  # loading only: a bug in the maths must not read as a data problem
        print(f'tokenscope route: could not read the ledger or state ({type(e).__name__})', file=sys.stderr)
        return 3
    try:
        now, deleted = time.time(), outcomes.Deleted.load(home)
        short = capture.within(capture.load(home, rows, cold=True), args.profile or capture.OWN_TOTALS, now - args.days * 86400, math.nextafter(now, math.inf))
        sim = simulate(rows, meta, mult, policy, now - args.days * 86400, band, not args.no_switch_penalty,
                       lost=outcomes.lost_calls(all_rows, meta, args.profile, now, kept=outcomes.kept_from(home, now)), silent=outcomes.not_recorded(all_rows, meta, args.profile), gaps=short, deleted=deleted)
        sim['quality'] = quality_evidence(tasks, all_rows, meta, mult, sim['targets'], args.quality_target, args.profile,
                                          stats.get('damaged') or refresh.missing(refresh.behind(args)), capture.load(home, all_rows, mult), deleted)
    except (InputError, outcomes.InputError) as e:
        print(f'tokenscope route: {e}', file=sys.stderr)
        return 3
    from . import health

    sim, text = health.stamp(sim, None if args.json else render(sim), home, args.profile, now - args.days * 86400)
    print(json.dumps(sim, indent=2) if args.json else text)
    return 0
