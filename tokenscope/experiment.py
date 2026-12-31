"""Experiment tracking: record a lever change, then compare BEFORE vs AFTER ledger windows. Association, not proof.

Read-only on Hermes data and config: the human applies the config change; this module only records it and reads
config.yaml (values of five lever keys) to snapshot it. State lives in one user-writable JSON file, written atomically.
Stdlib only, no model calls, session ids appear as sid8 only. Proxy, not billing.
"""

import datetime
import hashlib
import json
import math
import os
import random
import re
import shutil
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import accumulate
from operator import itemgetter
from pathlib import Path
from statistics import mean, median

from . import attrib, capture, claims, compress, history, modelcaps, outcomes, pricing, projects, sources
from .attrib import _weighted
from .diagnose import DEFAULT_WEIGHTS, _multiplier, usage_known
from .measure import (UNBOUNDED, answered, bounds, cache_write, claim_bounds, figure, from_transcript, model_of, session_key,
                      session_meta, shared_ids, silent_writers, tally)

LEVER_KEYS = ('threshold_tokens', 'proactive_prune_tokens', 'idle_compact_after_seconds', 'target_ratio', 'protect_last_n')
STORE = Path.home() / 'Documents' / 'TokenScope-Reports' / 'experiments.json'
BASELINE_DAYS, BOOT, SEED, CAP, IDLE_GAP, REBUILD_MIN = 14, 2000, 20260101, 160_000, 3600, 30_000
MIN_SESSIONS, MIN_SESSIONS_DAYS, MIN_DAYS, THRESHOLD, MIX_FLAG = 30, 10, 3, 0.10, 15.0
# The decision date: one look, fixed before the figures can be seen. Without it every report is another look, and a false `improved` gets
# several times more likely (benchmarks/experiment_looks.py). SEEN: the share of the period that may have passed when the date is set.
DECIDE_DAYS, SEEN = 14, 0.10
DELETED = 'inconclusive (calls no longer stored)'
NOT_DUE, STOPPED_EARLY, UNFIXED = 'not due yet', 'inconclusive (stopped before the decision date)', 'decision date not fixed in advance'
CLAIMS = ('improved', 'worse', 'no detectable change', 'rejected')
NOTE = 'association, not proof; proxy, not billing'
# Quality guard, declared before looking: >= QUALITY_MIN joined outcomes each side; 'held' when the 90% Newcombe interval
# of (after - before) pass rate rules out a drop larger than QUALITY_MARGIN, 'regressed' when it lies entirely below 0.
QUALITY_MIN, QUALITY_MARGIN, Z90 = 10, 0.10, 1.6449
NO_IDS = 'inconclusive (session ids missing)'
NOT_READ = 'inconclusive (newest usage not read)'
ABOUT = ('the recorded calls: one that was lost and that its source did not count (a failed or auxiliary call, or any of a session without a count) '
         'is not noticed')
HUGE = 1e18  # stands for a cost without an upper end when the question is whether any value could show a change


# ---- store -----------------------------------------------------------------------------------------------------------

def load(path):
    """[] only when the store does not exist yet; an unreadable or corrupt store raises ValueError (never overwritten)."""
    try:
        text = Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f'cannot read {path}: {error}') from None
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f'{path} is corrupt ({error}); fix or move it, nothing was written') from None
    if not isinstance(data, dict) or not isinstance(data.get('experiments'), list):
        raise ValueError(f'{path} has no experiments list; fix or move it, nothing was written')
    return data['experiments']


def save(path, exps):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + '.bak'))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'experiments': exps}, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def parse_time(text, now, what='--from must be ISO-8601 or "now"'):
    if text == 'now':
        return now
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f'{what}, got {text!r}') from None
    return dt.timestamp()  # naive = local time


def latest_date(home, profiles, start):
    """(the latest decision date for a change at `start` that fits how long calls are kept, why); (None, None) when nothing limits it. Both
    periods must still be stored whole for a day after it (less when calls are kept for under a week), so that it can be read."""
    limits = []
    for name, (keep, gone) in history.keeps(home, profiles).items():
        if keep is not None:
            limits.append((start + (keep - min(86400, keep / 7)) / 2, f'{name} keeps its calls for {keep / 86400:g} days'))
        if gone and start - gone >= 86400:  # with less than a day left no date would help
            limits.append((2 * start - gone, f'{name} has lost calls from before {_date(gone)}'))
    return min(limits, default=(None, None))


def _decide_at(text, start, now, home, profiles):
    """The decision date `text` stands for: N days after the start as Nd, or a time. None: the default, DECIDE_DAYS or what fits."""
    last, why = latest_date(home, profiles, start)
    if text is None:
        return start + DECIDE_DAYS * 86400 if last is None else min(start + DECIDE_DAYS * 86400, last)
    days = re.fullmatch(r'(\d+(?:\.\d+)?)d', text)
    at = start + float(days[1]) * 86400 if days else parse_time(text, now, 'the decision date must be days after the start (such as 14d), ISO-8601 or "now"')
    if at <= start:
        raise ValueError(f'the decision date {_date(at)} is not after the start of the experiment, {_date(start)}')
    if last is not None and at > last + 1:
        raise ValueError(f'the decision date {_date(at)} is too late: {why}, and a report needs as much time before the change as after it. '
                         f'The latest that fits is {_date(last)}. To compare for longer, {KEEP}')
    return at


def decide(path, name, text, home, now=None):
    """Set or move the decision date of a running experiment. What was there before stays on record."""
    now, exps = now or time.time(), load(path)
    exp = next((e for e in exps if e['name'] == name), None)
    if exp is None:
        raise ValueError(f'no experiment named {name!r}; `tokenscope experiment list` shows them')
    if exp['stopped_at'] is not None:
        raise ValueError(f'experiment {name!r} is stopped, so its decision date cannot be moved')
    at, old = _decide_at(text, exp['started_at'], now, home, exp['profiles']), exp.get('decision')
    exp['decision'] = dict(old, at=at, moved=[*old['moved'], dict(at=now, was=old['at'], to=at)]) if old else dict(at=at, set_at=now, moved=[])
    save(path, exps)
    return exp


def judged_to(exp, now):
    """The end of the period after the change that is judged. Calls after the decision date are in no comparison, so every later report
    answers for the same period."""
    return min(t for t in (now, exp['stopped_at'], (exp.get('decision') or {}).get('at')) if t is not None)


def decision(exp, now):
    """dict(at, state: waiting | due | stopped_early | none, fixed_in_advance, set_at, moved, note). `none`: started by a version without
    decision dates. A date counts as fixed in advance if it was last set or moved while at most SEEN of the period had passed."""
    d, s = exp.get('decision'), exp['started_at']
    if not d:
        return dict(at=None, state='none', fixed_in_advance=False, set_at=None, moved=[], note='none (started by an earlier version): every report judges '
                    'up to the day you look, and looking on several days makes a false `improved` several times more likely')
    at, moved = d['at'], d['moved']
    sets = [(d['set_at'], moved[0]['was'] if moved else at), *((m['at'], min(m['was'], m['to'])) for m in moved)]
    fixed = all(t - s <= SEEN * (x - s) for t, x in sets)
    state = 'due' if judged_to(exp, now) >= at else 'waiting' if exp['stopped_at'] is None else 'stopped_early'
    note = [_date(at) + {'due': ': calls after it are not compared, so a later report judges the same period',
                         'waiting': f', in {(at - now) / 86400:.1f} days: until then there are figures and no verdict',
                         'stopped_early': ': the experiment was stopped before it, so there is no verdict'}[state]]
    seen = lambda t: f'{max(t - s, 0) / 86400:.1f} days after the change' + (', when figures could already be seen' if t > s else '')  # noqa: E731
    note += [f"moved from {_date(m['was'])} to {_date(m['to'])} on {_date(m['at'])}, {seen(m['at'])}" for m in moved]
    note += [] if fixed or moved else [f"set {seen(d['set_at'])}"]
    return dict(at=at, state=state, fixed_in_advance=fixed, set_at=d['set_at'], moved=moved, note='; '.join(note))


def _limited(verdict, limit):
    return f'{verdict[:-1]}; {limit})' if verdict.endswith(')') else f'{verdict} ({limit})'


def _on_date(v, d):
    """An answer `v` (compare) as far as the decision date allows: no claim before it, and no plain `improved` when it was not fixed in
    advance. What prevents a verdict anyway stays: it can still be put right."""
    if d['state'] in ('waiting', 'stopped_early'):
        return dict(v, verdict=NOT_DUE if d['state'] == 'waiting' else STOPPED_EARLY) if v['verdict'].startswith(CLAIMS) else v
    return dict(v, verdict=_limited(v['verdict'], UNFIXED)) if v['verdict'].startswith('improved') and not d['fixed_in_advance'] else v


UNREADABLE = 'unreadable'
SECTIONS = {'compression', 'idle'}  # a lever key only counts under one of these ancestors (by indentation)


def config_snapshot(profile_dir):
    """{leaf key: number | None | 'unreadable'} read from <profile_dir>/config.yaml (values only, nothing written).
    None = not set (no file, absent, commented out, wrong section or non-numeric): the Hermes default applies.
    'unreadable' = the file exists but cannot be read. Tiny indentation-aware scan: the first numeric `key: value` under a
    `compression:` (or `idle`) ancestor wins; quotes and digit underscores (160_000) are stripped."""
    out = dict.fromkeys(LEVER_KEYS)
    try:
        text = (Path(profile_dir) / 'config.yaml').read_text(encoding='utf-8')
    except FileNotFoundError:
        return out
    except (OSError, UnicodeDecodeError):
        return dict.fromkeys(LEVER_KEYS, UNREADABLE)
    stack = []  # [(indent, key)] of enclosing mappings
    for line in text.splitlines():
        k = re.match(r'^( *)[^\s#][^:#]*:', line)  # any key-like line closes deeper/equal sections, whatever its name
        if not k:
            continue
        indent = len(k.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        m = re.match(r'^ *([A-Za-z_]+)\s*:\s*(.*?)\s*(?:#.*)?$', line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if not val:
            stack.append((indent, key))
        elif key in out and out[key] is None and SECTIONS & {k for _, k in stack}:
            n = re.fullmatch(r'(["\']?)(-?\d[\d_]*(?:\.\d+)?)\1', val)
            if n:
                txt = n.group(2).replace('_', '')
                out[key] = float(txt) if '.' in txt else int(txt)
    return out


def _control_at_start(home, affected, started):
    """The profile report() would take for the control if the change were judged now, and its last main call before the change: so that
    one that is gone later is missed. None when no other profile has made a call."""
    since = started - BASELINE_DAYS * 86400
    rows = sources.load_attempts(Path(home), since=since, columns=('started_at', 'kind'))
    name = next(iter(_controls(rows, {}, affected, since, started)), None)
    return name and dict(profile=name, last_call_at=max(r['started_at'] for r in rows if r['profile'] == name and r['kind'] == 'main' and r['started_at'] < started))


def start(path, name, lever, from_text, profiles, note, home, now=None, decide=None):
    now = now or time.time()
    exps = load(path)
    if any(e['name'] == name for e in exps):
        raise ValueError(f'experiment {name!r} already exists')
    key, _, want = lever.partition('=')
    try:
        expected = float(want) if want else None
    except ValueError:
        expected = math.nan
    if expected is not None and not math.isfinite(expected):
        raise ValueError(f'the expected value of --lever {key} must be a number, not {want!r}. For any other change give --lever {key} and '
                         'write the value in --note')
    key = key.rsplit('.', 1)[-1]  # compression.threshold_tokens -> threshold_tokens
    profiles = profiles or ['default']
    dirs = dict(sources.profile_dirs(Path(home), agents=False))
    snap = {p: config_snapshot(dirs[p]) if p in dirs else dict.fromkeys(LEVER_KEYS) for p in profiles}
    began = parse_time(from_text, now)
    at = _decide_at(decide, began, now, Path(home), profiles)
    exp = dict(name=name, lever=key, expected=expected, profiles=profiles, note=note or '',
               started_at=began, created_at=now, stopped_at=None, config_at_start=snap, control_at_start=_control_at_start(home, profiles, began),
               decision=dict(at=at, set_at=now, moved=[]))
    save(path, exps + [exp])
    return exp


def stop(path, name, now=None):
    exps = load(path)
    exp = next((e for e in exps if e['name'] == name), None)
    if exp is None:
        raise ValueError(f'no experiment named {name!r}; `tokenscope experiment list` shows them')
    if exp['stopped_at'] is None:
        exp['stopped_at'] = now or time.time()
        save(path, exps)
    return exp


def comparable(home, profiles, start, end=None):
    """Until when both periods of an experiment that began at `start` are stored whole: a report compares as much time before it as after,
    so without a decision date half of what the profile that keeps its calls for the shortest time keeps. With one (`end`) the period
    before is no longer than that. dict(until, gone_at: when the last call from before the change goes, profile, kept_seconds); None when
    nothing expires or no ledger says."""
    whole = lambda keep, gone: min(start + keep / 2, start + max(start - gone, 0)) if end is None else 2 * start - end + keep if gone <= 2 * start - end else start  # noqa: E731
    limits = [(whole(keep, gone), start + keep, name, keep) for name, (keep, gone) in history.keeps(home, profiles).items() if keep is not None]
    return dict(zip(('until', 'gone_at', 'profile', 'kept_seconds'), min(limits))) if limits else None


def _date(t):
    return f'{datetime.datetime.fromtimestamp(t):%Y-%m-%d %H:%M}'


def start_lines(exp, home, now=None):
    """What `experiment start` and `decide` say about when the change is judged, and until when that can be read."""
    at, now = exp['decision']['at'], now or time.time()
    limit = comparable(home, exp['profiles'], exp['started_at'], at)
    out = [f"the verdict comes on {_date(at)}: until then `experiment report` shows figures and no verdict, and calls after it are not compared"
           if at > now else f'judged up to {_date(at)}, which has passed']
    if not decision(exp, now)['fixed_in_advance']:
        out.append(f'its figures could already be seen when the date was set, so a saving reads `improved ({UNFIXED})`')
    if limit is None:
        return out
    keep = f"{limit['profile']} keeps its calls for {limit['kept_seconds'] / 86400:g} days"
    return [*out, f"`tokenscope experiment stop {exp['name']}` keeps the verdict. Run it by {_date(limit['until'])}: {keep}, and then the period before the "
                  'change is no longer stored whole' if limit['until'] > max(now, exp['started_at']) else
                  f'the period before the change is no longer stored whole: {keep}',
            f'to compare for longer, keep the calls before they expire: {KEEP}']


KEEP = ('run `TOKENSCOPE_STUDY=1 tokenscope init` once, and every ledger keeps its calls until you end the study. For another time set a longer '
        'TOKENSCOPE_RETENTION_SECONDS before the calls are made')

RESULT = ('verdict', 'note', 'rel', 'interval_rel', 'sessions', 'quality', 'outcomes', 'cost_per_accepted')


def home_id(home):
    """Which home a kept result is about, without its path: one store can hold experiments of several."""
    return hashlib.sha256(str(Path(home).resolve()).encode('utf-8', 'surrogatepass')).hexdigest()[:16]


def summary(r):
    """The lines of a report worth keeping after the ledger has lost the calls behind it."""
    v, q, part = r['vs_same_length'], r['quality'], r['stored_comparison']
    when = r['decision']['note'] if r['decision']['state'] != 'due' or r['decision']['moved'] or not r['decision']['fixed_in_advance'] else None
    note = '; '.join(filter(None, (v['note'], when and f'decision date: {when}', part and _part_text(part))))
    return dict(verdict=r['verdict'], note=note, rel=v['rel'], interval_rel=v['interval_rel'], sessions=v['sessions'], quality=q['status'],
                outcomes=[q['before']['outcomes'], q['after']['outcomes']], cost_per_accepted=(q['cost_per_accepted'] or {}).get('result'), pricing=r['pricing'])


def keep_result(path, name, home, result):
    """Write the result beside the stopped experiment, once: the ledger only loses rows from here, so a later one is worth less."""
    exps = load(path)
    exp = next(e for e in exps if e['name'] == name)
    if 'result' not in exp:
        exp['result'] = dict({k: result[k] for k in RESULT}, home=home_id(home), pricing=result.get('pricing'))  # None: taken over from an older log
        save(path, exps)


def find(path, name):
    exp = next((e for e in load(path) if e['name'] == name), None)
    if exp is None:
        raise ValueError(f'no experiment named {name!r}; `tokenscope experiment list` shows them')
    return exp


# ---- metrics ---------------------------------------------------------------------------------------------------------

def _day(ts):
    return datetime.date.fromtimestamp(ts).isoformat()


def _unit(row, k):
    """What can be resampled on its own: a session, or one call (the k-th) that does not name its session."""
    return session_key(row) if row['session_id'] else (row['profile'], None, k)


def window_metrics(rows, meta, mult, a, b, weights=None, events=None, caps=None, lost=None, gaps=None):
    """All metrics for ledger rows of the chosen profiles with a <= started_at < b. `rows` may reach past the window: the call
    after a compression is looked up in all of them. `events`: compress.events(rows), if the caller already has it.
    `lost`: {(profile, session id): calls that Hermes counted, are not in the ledger and may have been made in the window}.
    `gaps`: {(profile, session id): most weighted units its source counted in the window and stored no call for} (capture.within)."""
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    inw, mute = [r for r in rows if a <= r['started_at'] < b], silent_writers(rows)
    mains = defaultdict(list)
    for k, r in enumerate(inw):
        if r['kind'] == 'main':
            mains[_unit(r, k)].append(r)
    parts, per, models, stray = Counter(), [], Counter(), []
    prompts, hours, hour_wu, calls_n, unknown, loose, with_answer = [], 0.0, 0.0, 0, 0, 0, 0
    over, idle, idle_tok = [], [], 0  # yes, no or None (did not say): one per session, one per call after an idle gap
    days = set()  # days with an answered call: like the sessions, counted whether or not usage was reported
    failed = 0  # unknown calls that failed: reported apart, because a claim assumes a limit for them
    for key, calls in mains.items():
        calls.sort(key=lambda c: c['started_at'])
        answers = [c for c in calls if answered(c)]
        wu, known, answers_wu, answers_known = 0.0, 0, 0.0, 0
        for c in calls:
            model = model_of(c, meta) or 'unknown'
            models[model] += 1
            if usage_known(c):  # unknown is not zero: left out of sums and averages, and counted
                w = _weighted(c, weights, _multiplier(model, mult))
                wu += sum(w.values())
                parts.update(w)
                known += 1
                if answered(c):
                    prompts.append(c['input_tokens'])
                    answers_wu, answers_known = answers_wu + sum(w.values()), answers_known + 1
            else:
                failed += c.get('outcome') == 'failed'
        calls_n += len(calls)
        unknown += len(calls) - known
        days.update(_day(c['started_at']) for c in answers)
        if key[1] is None:  # one call without a session id: nothing below can be said about its session
            stray, loose = stray + [(answers_wu, answers_known)] * answers_known, loose + 1
            continue
        if answers_known:
            per.append((answers_wu, answers_known))
        if known == len(calls):  # an hourly rate needs every call of the session
            hour_wu += wu
            hours += ((calls[-1]['ended_at'] or calls[-1]['started_at']) - calls[0]['started_at']) / 3600
        if answers:
            with_answer += 1
            sizes = [c.get('input_tokens') for c in answers]
            over.append(True if any(x is not None and x > CAP for x in sizes) else None if None in sizes else False)
        for p, c in zip(answers, answers[1:]):
            if c['started_at'] - (p['ended_at'] or p['started_at']) > IDLE_GAP:
                wrote = cache_write(c, mute)
                idle.append(None if wrote is None else wrote >= REBUILD_MIN)
                idle_tok += wrote if idle[-1] else 0
    per += stray
    n, total, named = len(prompts), sum(parts.values()), len(mains) - loose
    evs = [e for e in (compress.events(rows) if events is None else events) if a <= e['ts'] < b]
    comp, silent, rebuilt = compress.summarize(evs), sum(e['unreported'] for e in evs), sum(e['rebuild'] is True for e in evs)
    (over_n, over_unknown), (idle_n, idle_unknown) = tally(over), tally(idle)
    share = lambda k: round(parts[k] / total, 4) if total else None
    return dict(calls=calls_n, calls_without_session=loose, unknown_usage_calls=unknown, failed_unknown_calls=failed, sessions=named,
                active_days=len(days), weighted=None if calls_n and not parts else round(total),
                wu_per_call=round(sum(w for w, _ in per) / n, 2) if n else None,
                wu_per_session_hour=round(hour_wu / hours, 1) if hours else None,
                cache_write_share=share('cache_write'), cache_read_share=share('cache_read'), output_share=share('output'),
                prompt_mean=round(mean(prompts)) if prompts else None, prompt_median=round(median(prompts)) if prompts else None,
                compression_events=comp['n'], compression_cache_write_after_median=comp['median_cache_write_after'],
                compression_rebuild_share=comp['rebuild_share'], compression_unreported=silent,
                compression_unobserved=comp['n_unobserved'] - silent,  # no later answer in the session
                idle_rebuilds=idle_n, idle_rebuilds_unknown=idle_unknown, idle_rebuild_tokens=None if idle_n is None else idle_tok,
                sessions_over_cap=over_n, sessions_over_cap_unknown=over_unknown,
                calls_per_session=round((calls_n - loose) / named, 1) if named else None,
                model_mix={m: round(100 * c / calls_n, 1) for m, c in sorted(models.items(), key=lambda kv: -kv[1])},
                _per_session=per, _sessions=with_answer, _rebuild=(rebuilt, comp['n_with_after'] - rebuilt, silent, comp['n']),
                **_consumption(inw, meta, mult, weights, caps or {}, lost or {}, gaps or {}))


def _consumption(inw, meta, mult, weights, caps, lost, gaps):
    """Everything the window consumed, main and auxiliary calls, answered or not, as units for claims.worst_case.

    _units = [[least, most used by answered main calls, least, most used by all calls, answers for certain, answers at most]].
    Only measure.answered makes a call an answer. A main call whose outcome was not recorded is set against the claim: it
    counts as an answer on the side said to be dear, and not on the side said to be cheap (_side). So does a `lost` call
    (window_metrics), which may have cost anything from 0 up. A session's gap raises the most it can have used and nothing else:
    the count stays that of the answers its source stored, so work moved into calls it does not store is a cost. A call without a session id is a unit of its own: compare()
    makes no claim while a main call has none. Auxiliary calls routinely have none: they come last, and _side() adds them to the
    sessions that _adrift says may have made them."""
    units, adrift, price, n, spent = {}, {}, {}, Counter(), 0.0
    for k, r in enumerate(inw):
        u = (units if r['session_id'] or r['kind'] == 'main' else adrift).setdefault(_unit(r, k), [0.0, 0.0, 0.0, 0.0, 0, 0])
        model = model_of(r, meta)
        if model not in price:
            price[model] = _multiplier(model, mult), modelcaps.resolve(caps, model)[0]
        m, context = price[model]
        lo, hi = claim_bounds(r, weights, m, context)
        failed, sure = r.get('outcome') == 'failed', answered(r)
        blind = lo != hi and bounds(r, weights, m)[1] == UNBOUNDED
        n['failed'] += failed
        n['transcript'] += from_transcript(r.get('event_id'))
        n['blind', 'failed' if failed else 'answer' if sure else 'other'] += blind
        spent += lo if failed and blind else hi
        u[2] += lo
        u[3] += hi
        if r['kind'] == 'main' and (sure or r.get('outcome') not in ('failed', 'stream_handoff')):
            u[0] += lo if sure else 0
            u[1] += hi
            u[4] += sure
            u[5] += 1
    for key, k in lost.items():
        u = units.setdefault(key, [0.0, 0.0, 0.0, 0.0, 0, 0])
        u[1] = u[3] = spent = UNBOUNDED
        u[5] += k
    for key, most in gaps.items():
        u = units.setdefault(key, [0.0, 0.0, 0.0, 0.0, 0, 0])
        u[1], u[3], spent = u[1] + most, u[3] + most, spent + most
    beyond = sum(gaps.values())
    reach = _reach(units, [(inw[k], u) for (_, _, k), u in adrift.items()], inw, meta) if adrift else None
    units.update(adrift)
    sure, most, least = (sum(u[i] for u in units.values()) for i in (4, 5, 2))
    return dict(answered_calls=sure, outcome_unknown_calls=most - sure, failed_calls=n['failed'], transcript_calls=n['transcript'],
                consumed_at_least=round(least), consumed_per_answered_call_at_least=round(least / most, 2) if most else None,
                unbounded_answered_calls=n['blind', 'answer'], unbounded_failed_calls=n['blind', 'failed'],
                unbounded_other_calls=n['blind', 'other'], calls_not_in_ledger=sum(lost.values()), capture_gap_sessions=len(gaps),
                capture_gap_at_most=None if beyond == UNBOUNDED else round(beyond), _short={p for p, _ in lost},
                _loggers={p for p, _ in lost}, _units=list(units.values()), _adrift=reach, _spent=spent, _rows=len(inw), _profiles={r['profile'] for r in inw})


def _span(meta, key, last=None):
    """From when to when the session (profile, id) may have made a call: what its own profile recorded, without an end that is not."""
    began, seen = (outcomes._recorded(meta, key, k) or None for k in ('started', 'last'))
    if seen is None or began is not None and seen < began:
        return -UNBOUNDED if began is None else began, UNBOUNDED
    return -UNBOUNDED if began is None else began, max(seen, last or seen) + outcomes.EARLY_S


def _reach(units, calls, inw, meta):
    """[[least, most]] for each of the `units`: what the auxiliary `calls` without a session id, [(row, its unit)], that it may
    have made have used together. A call summed up by day (history.py) says its day only."""
    last, by = {}, defaultdict(list)
    for r in inw:
        if r['session_id']:
            last[session_key(r)] = max(r['started_at'], last.get(session_key(r), r['started_at']))
    for r, u in calls:
        by[r['profile'], 43200 if str(r.get('event_id') or '').startswith('day-') else 0].append((r['started_at'], u[2], u[3]))
    sums = {k: (sorted(t for t, *_ in v), [list(accumulate(x, initial=0)) for x in zip(*(
        (lo, 0 if hi == UNBOUNDED else hi, hi == UNBOUNDED) for _, lo, hi in sorted(v)))]) for k, v in by.items()}
    out = []
    for key in units:
        began, end = _span(meta, key, last.get(key))
        both = [0.0, 0.0]
        for slack in (0, 43200) if key[1] else ():
            if (key[0], slack) in sums:
                at, parts = sums[key[0], slack]
                i, j = bisect_left(at, began - slack), bisect_right(at, end + slack)
                lo, hi, open_ = (x[max(i, j)] - x[i] for x in parts)
                both = [both[0] + lo, UNBOUNDED if open_ else both[1] + hi]
        out.append(both)
    return out


def _attach(side, reach, total):
    """The costs of the units `side`, [(cost, count)], with the `total` used by calls of unknown session shared out so that no way of giving each
    call to a session that may have made it (`reach`: the most each unit can get) spreads the units further around their ratio.

    The variance of the ratio grows with the sum of (cost - ratio x count)^2. A unit that is `above` the ratio by a and gets x adds
    x(2a + x) to that, at most x(2a + reach), so filling up the units with the largest 2a + reach gives a sum that no real way exceeds. The last
    one may be filled in part and then add less than that: the difference is made up by moving cost between two units, which
    leaves the total as it was."""
    count, used = sum(n for _, n in side), sum(c for c, _ in side) + total
    if used == UNBOUNDED:  # no claim can rest on this side
        return [UNBOUNDED] * len(side)
    ratio = used / count if count else 0
    above, left, short = [c - ratio * n for c, n in side], total, 0.0
    most = [min(r, total) for r in reach]
    top = max(range(len(side)), key=above.__getitem__)
    for i in sorted(range(len(side)), key=lambda i: -(2 * above[i] + most[i])):
        x = min(most[i], left)
        short += x * (most[i] - x)
        above[i], left = above[i] + x, left - x
    above[top] += left  # no session of this period made these
    hi, lo = (pick(range(len(side)), key=above.__getitem__) for pick in (max, min))
    if short and hi != lo:
        gap = above[hi] - above[lo]
        move = (math.sqrt(gap * gap + 2 * short) - gap) / 2
        above[hi], above[lo] = above[hi] + move, above[lo] - move
    return [x + ratio * n for x, (_, n) in zip(above, side)]


def _side(m, dear, everything=False):
    """One side of a claim about cost per answered main call: what those calls used, or everything consumed. An auxiliary call
    without a session id may be of any session that ran then, so it is no unit: read as one it would narrow the interval."""
    lo, hi, n = 2 if everything else 0, 3 if everything else 1, 5 if dear else 4
    units, reach = m['_units'], m.get('_adrift')  # a window frozen before calls were set apart has none
    if everything and reach:
        units, calls, end = units[:len(reach)], units[len(reach):], 2 if dear else 3
        cost = _attach([(u[end], u[n]) for u in units], [r[end - 2] for r in reach], sum(u[end] for u in calls))
        return [(c, c, u[n]) for c, u in zip(cost, units)]
    return [(u[lo], u[hi], u[n]) for u in units if everything or u[5]]


def _best(m, dear, everything=False):
    """The same side with every number that is not known in favour of the claim."""
    lo, hi, n = 2 if everything else 0, 3 if everything else 1, 4 if dear else 5
    cost = lambda u: min(u[hi], HUGE) if dear else u[lo]
    return [(cost(u), cost(u), u[n]) for u in m['_units'] if everything or u[5]]


def _reps(*sides):
    return min(BOOT, max(200, 10_000_000 // sum(map(len, sides))))  # shortcut: fewer resamples above 5,000 units, for speed


def _cheaper(dear, cheap, threshold=0.0, maybe=((), ())):
    """claims.cheaper, without the resampling when the totals alone already say no."""
    nd, nc = sum(u[2] for u in dear), sum(u[2] for u in cheap)
    if not nd or not nc or sum(u[1] for u in cheap) / nc >= sum(u[0] for u in dear) / nd:
        return False
    return claims.cheaper(dear, cheap, threshold, reps=_reps(dear, cheap, *maybe), maybe=maybe)


def _fell(before, after, threshold=0.0):
    """Cost per answered call fell from `before` to `after`, both for the answers alone and for everything consumed."""
    return all(_cheaper(_side(before, True, e), _side(after, False, e), threshold) for e in (False, True))


def _possible(before, after):
    """Could the numbers that were not reported hide an improvement or a rise? Tested with every one of them in favour of it.
    If not, no value of theirs would show a change."""
    return any(all(_cheaper(_best(dear, True, e), _best(cheap, False, e), least) for e in (False, True))
               for dear, cheap, least in ((before, after, THRESHOLD), (after, before, 0.0)))


def _break_even(before, after):
    """Average units per failed call of unknown size at which the after side costs as much per answered call as before."""
    units = before['_units']
    nb, na, k = sum(u[5] for u in units), after['answered_calls'], after['unbounded_failed_calls']
    if not (nb and na and k) or after['_spent'] == UNBOUNDED:
        return None
    return max(0.0, (sum(u[2] for u in units) / nb * na - after['_spent']) / k)


def _ratio(sample):
    return sum(w for w, _ in sample) / sum(c for _, c in sample)


def bootstrap(before, after, seed=SEED, reps=None):
    """Seeded 90% interval of ratio(after) - ratio(before), ratio = sum(wu) / sum(calls) (the table's wu/call), resampling
    whole sessions (not calls). Sides are lists of (wu, calls). Returns (diff, lo, hi) or None if either side is empty.
    It describes what was reported; a verdict comes from claims.py, which also counts what was not."""
    if not before or not after:
        return None
    rng, reps = random.Random(seed), reps or _reps(before, after)
    diffs = sorted(_ratio(rng.choices(after, k=len(after))) - _ratio(rng.choices(before, k=len(before))) for _ in range(reps))
    return _ratio(after) - _ratio(before), diffs[int(0.05 * reps)], diffs[int(0.95 * reps) - 1]


def _unreported(m):
    """Main calls in window_metrics `m` that did not fail and reported no usage."""
    return m['unknown_usage_calls'] - m['failed_unknown_calls']


def _uncaptured(*sides):
    """In how many sessions the source counted use that it stored no call for (none in a window frozen before that was compared)."""
    return sum(m.get('capture_gap_sessions', 0) for m in sides)


def _deleted(*sides):
    """What TokenScope no longer stores of these periods, in words; None when it has all it recorded."""
    # a window frozen by an earlier version does not have it
    ends = [t for m in sides if (t := m.get('no_longer_stored_before')) is not None]
    return f'calls from before {time.strftime("%Y-%m-%d %H:%M", time.gmtime(max(ends)))} UTC are no longer all stored' if ends else None


def _missing(*sides):
    """True when some number the comparison needs was never reported."""
    return any(m['outcome_unknown_calls'] or any(u[2] != u[3] for u in m['_units']) for m in sides)


def recorded_differently(before, after, names=('before', 'after')):
    """Why two (transcript calls, all calls) pairs cannot be compared, or None. A transcript never shows a failed call, so the
    side with more of them seems to have fewer failures."""
    (tb, nb), (ta, na) = before, after
    if not nb or not na or ((tb > 0) == (ta > 0) and (tb < nb) == (ta < na) and 100 * abs(tb / nb - ta / na) <= MIX_FLAG):
        return None
    return f'failed calls never show in transcripts, which hold {tb / nb:.0%} of the calls {names[0]} and {ta / na:.0%} {names[1]}'


def _differently(before, after):
    new = sorted(after['_profiles'] - before['_profiles'])
    return f"no calls of {', '.join(new)} before the change" if new else recorded_differently(
        *((m['transcript_calls'], m['_rows']) for m in (before, after)))


def _surely_alike(before, after):
    """Were both sides surely recorded alike, wherever the calls that Hermes counted and the ledger lacks belong? Those came
    from the hook, not from a transcript. A profile that may have logged some after the change may have none before it."""
    ends = [[(m['transcript_calls'], m['_rows'] + n) for n in (0, m['calls_not_in_ledger'])] for m in (before, after)]
    return not after['_loggers'] - before['_profiles'] and not any(recorded_differently(b, a) for b in ends[0] for a in ends[1])


def _rebuild(before, after):
    """Why "rebuilds after a compression did not rise" does not hold: 'rose', 'unknown' or 'not assessed'; None if it holds.
    The share is taken at its worst after the change (each one that was not reported was a rebuild) and its best before."""
    (rb, kb, ub, _), (ra, ka, ua, na) = before['_rebuild'], after['_rebuild']
    nb, seen = rb + kb + ub, ra + ka + ua
    if not na:
        return 'unknown' if ub else None
    if not seen:
        return 'not assessed'
    if not ra + ua or nb and (ra + ua) / seen <= rb / nb:
        return None
    return 'unknown' if ua or ub else 'rose' if nb else 'not assessed'


def _enough(before, after):
    return _plenty((before['_sessions'], after['_sessions']), (before['active_days'], after['active_days']))


def _plenty(sessions, days):
    return min(sessions) >= MIN_SESSIONS or (min(sessions) >= MIN_SESSIONS_DAYS and min(days) >= MIN_DAYS)


def _control(control, before, after):
    """'moved' or 'may have moved' (like the change), a sentence saying why the control is no check, or None: it is one, and
    it did not move. It moved if its own fall excludes 0, or if there is no percentage that the change surely fell by and
    the control surely did not. Missing numbers count against clearing it, so hiding one never does."""
    cb, ca = control
    if not (cb['answered_calls'] and ca['answered_calls']):
        return 'may have moved' if cb['calls_not_in_ledger'] or ca['calls_not_in_ledger'] else 'control insufficient; not checked'
    if cb['calls_without_session'] or ca['calls_without_session']:
        return 'may have moved'  # its sessions, and so its spread, are not known: it cannot be cleared
    vague = _deleted(cb, ca) or any(_unreported(m) or m['calls_not_in_ledger'] for m in (cb, ca, before, after))
    moved = 'may have moved' if vague else 'moved'
    if any(u[1] == UNBOUNDED for u in _side(cb, False)) or _cheaper(_best(cb, True), _best(ca, False)):
        return moved
    less = lambda side, percent: [(lo * (1 - percent / 100), hi * (1 - percent / 100), n) for lo, hi, n in side]
    sure, no, dear, cheap = 0, 100, _side(before, True), _side(after, False)
    while no - sure > 1:  # the largest whole percentage the change surely fell by
        mid = (sure + no) // 2
        sure, no = (mid, no) if _cheaper(less(dear, mid), cheap) else (sure, mid)
    if not _cheaper(_side(ca, True), less(_side(cb, False), sure)):
        return moved
    if _deleted(cb, ca):
        return 'control has calls that are no longer stored; not checked'
    if not _enough(cb, ca):
        return 'control insufficient; not checked'
    if _unreported(cb) or _unreported(ca):
        return 'control has calls with unknown usage; not checked'
    if cb['calls_not_in_ledger'] or ca['calls_not_in_ledger']:
        return 'control has calls that Hermes counted and that are not in the ledger; not checked'
    if any(silent or n and not kept + rebuilt for rebuilt, kept, silent, n in (cb['_rebuild'], ca['_rebuild'])):
        return 'control has compressions with unknown rebuild status; not checked'
    why = _differently(cb, ca)
    return why and f'control not checked: {why}'


def _failed_note(before, after, even):
    n = before['unbounded_failed_calls'] + after['unbounded_failed_calls']
    return [f"{n} failed call{'s' * (n > 1)} reported no usage" + (
        '' if even is None else f'; the saving is gone if those after the change averaged {even:,.0f} units each')] if n else []


def compare(before, after, control=None):
    """Verdict + interval for one before/after pair of window_metrics. The interval describes the answered calls that reported
    their usage. The verdict does not come from it: 'improved' and 'worse' need claims.cheaper, per answered main call and
    for everything consumed (failed attempts and auxiliary calls too), with every missing number set against the claim.
    'improved' also needs a 10% fall, no rise in the share of compressions followed by a rebuild (_rebuild), a stable model
    mix, and a control, if there is one (a pair of window_metrics), that did not move the same way (_control). A change
    that only the reported numbers show is 'inconclusive'. So is a fall while calls that Hermes counted are missing on either
    side: the model mix, the rebuilds and how the calls were recorded can be read only from those that are left."""
    sb, sa, even = before['_per_session'], after['_per_session'], _break_even(before, after)
    out = dict(verdict='too little data', sessions=(before['_sessions'], after['_sessions']), days=(before['active_days'], after['active_days']),
               break_even_per_failed_call=None, diff=None, rel=None, interval_rel=None,
               note='need >=30 sessions each side, or >=10 sessions and >=3 active days each side')
    if not _enough(before, after) and _deleted(before, after):  # more time cannot bring them back
        return dict(out, verdict=DELETED, note=f'{_deleted(before, after)}, and too few are left to compare')
    if not _enough(before, after):
        loose = before['calls_without_session'] + after['calls_without_session']
        out['note'] += f'; {loose} calls without a session id do not count as sessions' if loose else ''
        return out
    silent, bt, base = _missing(before, after), bootstrap(sb, sa), _ratio(sb) if sb else 0
    seen = bt is not None and base > 0
    if not seen and not silent:
        return dict(out, note='nothing was used per answered call before the change')
    diff, lo, hi = bt if seen else (0, 0, 0)
    out.update(break_even_per_failed_call=None if even is None else round(even, 1), note='')
    if seen:
        out.update(diff=round(diff, 2), rel=round(diff / base, 4), interval_rel=(round(lo / base, 4), round(hi / base, 4)))
    if why := _deleted(before, after):  # those that are left are not a sample of the period
        return dict(out, verdict=DELETED, note=f'{why}: no change can be shown or ruled out')
    why = _differently(before, after)
    if why:
        return dict(out, verdict='inconclusive (periods recorded differently)', note=why)
    gone = max(before['calls_not_in_ledger'], after['calls_not_in_ledger'])
    loose = before['calls_without_session'] + after['calls_without_session']
    if not loose and (not gone or _surely_alike(before, after)) and _fell(after, before):
        return dict(out, verdict='worse')
    unclear = 'inconclusive (some usage unknown)' if silent else 'inconclusive (total use disagrees)'
    # a session of which only state.db knows may have made the calls that name none: then those are the reason
    if gone and not (loose and all(m['calls_not_in_ledger'] == m.get('_vague', 0) for m in (before, after))):  # any other answer would be read off the calls that are left
        vague = max(m.get('_vague', 0) for m in (before, after))
        what = (f"calls of {vague} session{'s' * (vague > 1)} in state.db, which has no count of them, are not in the ledger: " if vague else
                f"{gone} call{'s' * (gone > 1)} that Hermes counted {'are' if gone > 1 else 'is'} not in the ledger: ")
        return dict(out, verdict=unclear, note=what + ('the saving cannot be confirmed' if seen and hi < 0 else 'no change can be shown or ruled out'))
    if loose:  # which sessions made them decides how wide every interval is, and no grouping can be assumed
        return dict(out, verdict=NO_IDS, note=f"{loose} main call{'s' * (loose > 1)} without a session id: "
                                              'no claim about cost can be made while there is one')
    beyond = _uncaptured(before, after)
    what = f'{beyond} sessions with use that their source counted and stored no call for' if beyond else 'calls with unknown usage'
    if not _fell(before, after, THRESHOLD):
        if not seen:
            return dict(out, verdict=unclear, note=f'{what}: no change can be shown')
        open_ = silent and _possible(before, after)
        if lo > 0:
            return dict(out, verdict=unclear, note='fewer units per call before, but not for everything consumed per answered call')
        if (hi >= 0 or -diff / base < THRESHOLD) and open_:
            return dict(out, verdict=unclear, note=f'{what}: no change can be shown or ruled out')
        if hi >= 0:
            return dict(out, verdict='no detectable change')
        if -diff / base < THRESHOLD:
            return dict(out, verdict='no detectable change', note='below the pre-declared 10% threshold')
        if not silent:
            return dict(out, verdict=unclear,
                        note='cheaper per main call, but not by 10% once failed and auxiliary calls are counted per answered call')
        lost = 'calls' if _unreported(before) or _unreported(after) else 'failed calls or cache counters'
        lost = what if beyond else f'{lost} with unknown usage'
        return dict(out, verdict=unclear, note='; '.join([f'{lost}: the saving cannot be confirmed', *_failed_note(before, after, even)]))
    notes, limits, rebuild = _failed_note(before, after, even), [], _rebuild(before, after)
    if rebuild == 'rose':
        return dict(out, verdict='no detectable change', note='compression-after-rebuild share rose')
    if rebuild == 'unknown':
        return dict(out, verdict='inconclusive (some usage unknown)',
                    note='; '.join(['compressions with unknown rebuild status: the saving cannot be confirmed', *notes]))
    if mix_shift(before, after) > MIX_FLAG:
        return dict(out, verdict=OTHER_MODELS, note='; '.join(notes))
    if rebuild:
        limits.append('rebuild not assessed')
        notes.append('no compression before the change to compare rebuilds with' if sum(after['_rebuild'][:3]) else
                     f"{after['_rebuild'][3]} compressions after the change and no later answer in their sessions")
    check = _control(control, before, after) if control else None
    if check in ('moved', 'may have moved'):
        if any(m['calls_without_session'] for m in control):
            notes.append('the control has main calls without a session id, so it cannot be cleared')
        if any(m['calls_not_in_ledger'] for m in control):
            notes.append('calls of the control are not in the ledger, so it cannot be cleared: name another profile with --control')
        return dict(out, verdict=f'inconclusive (control {check} similarly)', note='; '.join(notes))
    if check:
        limits.append('control not checked')
        notes.append(check)
    return dict(out, verdict='improved' + (f" ({'; '.join(limits)})" if limits else ''), note='; '.join(notes))


def mix_shift(before, after):
    """Largest model-share change in percentage points over the models seen."""
    return max((abs(after['model_mix'].get(m, 0) - before['model_mix'].get(m, 0)) for m in {*before['model_mix'], *after['model_mix']}),
               default=0.0)


OTHER_WORK = 'the project mix shifted: other work, or a removed worktree that is known by its path alone'
SHIFTED, UNPLACED = 'inconclusive (project mix shifted)', 'projects not known'
OTHER_MODELS = 'inconclusive (model mix shifted)'


def _swapped(before, after):
    """Did the two periods use other models? Not when one of them has no calls to say so."""
    return bool(before['model_mix'] and after['model_mix']) and mix_shift(before, after) > MIX_FLAG


def _tests_model(lever):
    """Is the model, or the routing, the change under test? `default` is what start() leaves of `model.default`."""
    return lever == 'default' or not {'model', 'models', 'route', 'router', 'routing'}.isdisjoint(re.split('[^a-z]+', lever.lower()))


def _same_work(v, doubt, swapped=False):
    """compare()'s answer `v`, as far as the projects of its two periods allow (`doubt`: work_doubt of them). Other projects can
    make calls cheaper or dearer, or hide a change, so no answer is left when they shifted. Projects that are not known show no
    shift and rule none out: that limits 'improved', as an unchecked control does. `swapped`: other models, which no change
    under test explains, leave no answer either."""
    if not (doubt or swapped) or not v['verdict'].startswith(('improved', 'worse', 'no detectable change')):
        return v
    if swapped:
        return dict(v, verdict=OTHER_MODELS)
    if doubt == OTHER_WORK:
        verdict = SHIFTED
    elif not v['verdict'].startswith('improved'):
        return v
    else:
        verdict = _limited(v['verdict'], UNPLACED)
    return dict(v, verdict=verdict, note='; '.join(filter(None, (v['note'], doubt))))


def _lost_in(lost, profiles, a, b):
    """{session: calls} of `lost` (outcomes.may_have_run) that may have run in a <= t < b in one of `profiles`."""
    return {key: n for key, (n, began, end, profile) in lost.items() if (profile is None or profile in profiles) and began < b and end >= a}


def _compare_profiles(rows, meta, mult, profiles, windows, caps, lost, events=None, gaps=None, deleted=None, vague=()):
    sel = [r for r in rows if r['profile'] in profiles]
    b0, a0, e = windows
    events, base = compress.events(sel) if events is None else events, a0 - BASELINE_DAYS * 86400
    out = []
    for a, b in ((b0, a0), (a0, e), (base, a0)):
        gone = _lost_in(lost, profiles, a, b)
        out.append(window_metrics(sel, meta, mult, a, b, events=events, caps=caps, lost=gone,
                                  gaps=capture.within(gaps, profiles, a, b)))
        out[-1]['_vague'] = sum(key in vague for key in gone)
        out[-1]['no_longer_stored_before'] = capture.gone_before(deleted, profiles, a, b)
        if any(lost[key][3] is None for key in gone):  # a delegated child: any of the profiles may have logged it
            out[-1]['_loggers'] = set(profiles)
    return out


def config_warnings(exp, home):
    dirs, out = dict(sources.profile_dirs(Path(home), agents=False)), []
    for p in exp['profiles']:
        then, now = exp['config_at_start'].get(p, {}), config_snapshot(dirs[p]) if p in dirs else dict.fromkeys(LEVER_KEYS)
        k = exp['lever']
        if k not in LEVER_KEYS:
            out.append(f'lever {k!r} is not one of the snapshot keys; config not checked')
        elif then.get(k) == UNREADABLE:
            out.append(f'{p}: config.yaml was unreadable at start (lever state unknown)')
        elif then.get(k) is None:
            out.append(f'{p}: {k} not set (default) in config.yaml at start (lever may not be applied)')
        elif exp.get('expected') is not None and then[k] != exp['expected']:
            out.append(f"{p}: {k}={then[k]} at start, expected {exp['expected']:g}")
        if k in LEVER_KEYS and now.get(k) != then.get(k):
            show = lambda v: 'not set (default)' if v is None else v
            out.append(f'{p}: {k} changed since start ({show(then.get(k))} -> {show(now.get(k))})')
    return out


# ---- quality guard ---------------------------------------------------------------------------------------------------

def _wilson90(k, n):
    p, z2 = k / n, Z90 ** 2
    d = 1 + z2 / n
    c, h = (p + z2 / (2 * n)) / d, Z90 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def pass_rate_diff(kb, nb, ka, na):
    """(after - before pass rate, lo, hi): Newcombe hybrid-score 90% interval from two Wilson intervals. n > 0 each."""
    pb, pa = kb / nb, ka / na
    (lb, ub), (la, ua) = _wilson90(kb, nb), _wilson90(ka, na)
    d = pa - pb
    return d, d - math.sqrt((pa - la) ** 2 + (ub - pb) ** 2), d + math.sqrt((ua - pa) ** 2 + (pb - lb) ** 2)


def _summary(tasks):
    if not tasks:
        return dict(outcomes=0, passed=0, pass_rate=None, weighted_per_success=None, weighted_per_success_ci95=None,
                    partially_unknown=0, cost_unknown=0)
    r = outcomes.report(tasks)
    return dict(outcomes=r['tasks'], passed=r['passed'], pass_rate=r['pass_rate'], weighted_per_success=r['weighted_per_success'],
                weighted_per_success_ci95=r['weighted_per_success_ci95'], partially_unknown=r['partially_unknown'],
                cost_unknown=r['unjoined'], tied_by_time=r['links']['time'])


def _adrift(sides, rows, meta, mult, windows):
    """{id (Python's) of a task: most units} of the auxiliary calls without a session id that its sessions may have made, shared out as
    _attach does. The least a task used does not change: those calls need not be its own."""
    by, out = defaultdict(list), {}
    for r in rows:
        if not r['session_id'] and r['kind'] == 'auxiliary' and r['started_at'] is not None:
            by[r['profile']].append(r)
    if not by:
        return out
    when = {p: [r['started_at'] for r in calls] for p, calls in by.items() if calls.sort(key=itemgetter('started_at')) is None}
    known = {outcomes._key(r): r for r in rows}
    for tasks, a, b in zip(sides, windows, windows[1:]):
        side, reach, total = [t for t in tasks if t['link'] == 'session'], [], {}
        for t in side:
            last, mine = {}, {}
            for k in t['rowbounds']:
                key, at = (k[0], known[k]['session_id']), known[k]['started_at']
                last[key] = max(at, last.get(key, at))
            for key, at in last.items():
                began, end = _span(meta, key, at)
                at = when.get(key[0], [])
                mine.update((outcomes._key(r), r) for r in by[key[0]][bisect_left(at, max(began, a)):min(bisect_right(at, end), bisect_left(at, b))])
            for k, r in mine.items():
                if k not in total:
                    total[k] = attrib.task_bounds(r, DEFAULT_WEIGHTS, mult, meta)[2]
            reach.append(sum(total[k] for k in mine))
        if total:
            used = [(sum(x[2] for x in t['rowbounds'].values()), int(bool(t['passed']))) for t in side]
            for t, (c, _), more in zip(side, used, _attach(used, reach, sum(total.values()))):
                if more != c:
                    out[id(t)] = more - c if c != UNBOUNDED else 0.0
    return out


def _task_cost(before, after, either=(), doubt=(), strays=0, adrift=None, unplaced=0):
    """Did everything spent per accepted task fall? 'fell' | 'rose' | 'unclear', with the 90% interval of the difference.
    Unsuccessful tasks are paid for by the accepted ones. Both answers come from claims.cheaper on outcomes.claim_units, so a
    task without calls in the ledger, or tied to them only by time, may have cost anything. `either`: tasks without calls
    that may belong to either side; with one of them there is no claim, nor with `strays` (see _Side). Nor is there one
    when more calls of one side come from transcripts, as for the periods themselves, or may have: how the calls of a task
    were recorded is unknown when they or its link to them are gone, and the ledger does not show what it once held.
    `doubt`: ids (Python's) of tasks that may not belong to their side; a claim must hold with and without them. `adrift`: _adrift().
    `unplaced`: sessions that any of the tasks may have delegated, because their parent is not known."""
    adrift, strays = adrift or {}, strays + unplaced
    lift = lambda t: dict(t, gap={**(t.get('gap') or {}), ('adrift', id(t)): adrift[id(t)]}) if id(t) in adrift else t  # noqa: E731
    maybe = tuple(outcomes.claim_units([lift(t) for t in side if id(t) in doubt]) for side in (before, after))
    ub, ua = (outcomes.claim_units([lift(t) for t in side if id(t) not in doubt]) for side in (before, after))
    out = dict(result='unclear', diff=None, interval=None, reason=None, break_even_per_unjoined_task=None,
               tasks_without_calls=sum(not t['rowbounds'] for t in [*before, *after, *either]),
               tasks_tied_by_time=sum(t['link'] == 'window' for t in [*before, *after]))
    differently = ('how the calls of tasks without any were recorded is unknown'
                   if any(not t['rowbounds'] for t in [*before, *after]) else None)
    for left_out in ((), doubt) if doubt else ((),):
        ways = [{k for t in side if id(t) not in left_out for k in t['rowbounds']} for side in (before, after)]
        differently = differently or recorded_differently(*((sum(from_transcript(k[1]) for k in ks), len(ks)) for ks in ways))
    fell, rose = (not either and not strays and not differently and _cheaper(x, y, maybe=m)
                  for x, y, m in ((ub, ua, maybe), (ua, ub, maybe[::-1])))
    exact = not either and not strays and not doubt and all(lo == hi for lo, hi, _ in (*ub, *ua))
    if fell or rose or exact:  # `after` against `before` at the ends the claim was tested at
        dear, cheap, m = (ua, ub, maybe[::-1]) if rose else (ub, ua, maybe)
        w = claims.worst_case(dear, cheap, reps=_reps(dear, cheap, *m), maybe=m)
        if w and UNBOUNDED not in w:
            _, diff, lo, hi = w if not rose else (w[0], -w[1], -w[3], -w[2])
            out.update(diff=round(diff, 2), interval=(round(lo, 2), round(hi, 2)))
    if fell or rose:
        return dict(out, result='fell' if fell else 'rose')
    late, nb = [t for t in [*after, *either] if not t['rowbounds']], sum(n for *_, n in ub)
    if out['tasks_without_calls']:
        out['reason'] = f"{out['tasks_without_calls']} tasks have no calls in the ledger, so what they cost is unknown"
        known = sum(hi for _, hi, _ in outcomes.claim_units([t for t in after if t['rowbounds']]))
        if late and nb and known != UNBOUNDED:
            spare = (sum(lo for lo, *_ in ub) / nb * sum(bool(t['passed']) for t in [*after, *either]) - known) / len(late)
            out['break_even_per_unjoined_task'] = max(0.0, round(spare, 2))
            out['reason'] += (f'; a fall needs the {len(late)} that may be after the change to have used less than {spare:,.0f} units each'
                              if spare > 0 else '; no cost of theirs would make it a fall')
    elif out['tasks_tied_by_time']:
        out['reason'] = f"{out['tasks_tied_by_time']} tasks are tied to calls only by time: record outcomes with --session"
    elif differently:
        out['reason'] = differently
    elif unplaced:
        out['reason'] = f"{unplaced} session{'s' * (unplaced > 1)} may have been delegated by these tasks: state.db has no entry that names the parent"
    elif doubt or strays:
        out['reason'] = f'{len(doubt) + strays} tasks may also have run outside their side of the change'
    elif any(t.get('stray') for t in [*before, *after]):
        out['reason'] = 'calls without a session id may belong to these tasks'
    elif not exact:
        known = all(x[0] == x[2] for t in [*before, *after] for x in t['rowbounds'].values())
        out['reason'] = ('sessions of these tasks have use that their source counted and stored no call for'
                         if any(t.get('gap') for t in [*before, *after]) else 'auxiliary calls without a session id may belong to these tasks'
                         if adrift and known else "these tasks may have run before the ledger's record of their profile began"
                         if known and any(t.get('covered') in (False, outcomes.MAYBE) for t in [*before, *after]) else
                         'some calls of these tasks reported no usage')
    return out


def _when(t, windows):
    """Where a task without calls may belong: 'before', 'after', 'either' or None (neither window). Its own times decide;
    recorded_at only says that the work was done by then."""
    b0, a0, e = windows
    if t['start'] is not None:
        return (None if t['end'] < b0 or t['start'] >= e else 'before' if b0 <= t['start'] and t['end'] < a0
                else 'after' if a0 <= t['start'] and t['end'] < e else 'either')
    done = t.get('recorded_at')
    return 'either' if done is None or done >= a0 else 'before' if done >= b0 else None


def _count(tasks, passed=None):
    return sum(passed is None or bool(t['passed']) == passed for t in tasks)


class _Side:
    """The tasks whose surviving calls all lie in one window [lo, hi). Some may have run outside it as well, and would then be
    in neither side: those whose session began before the window, or has a recorded part without calls, and those that may have
    made a call that lacks a session id. One such call can be of one task only, so `loose` calls doubt at most as many."""

    def __init__(self, lo, hi, loose, after_change=False, root=lambda t: id(t)):
        self.lo, self.hi, self.tasks, self.sure, self.undated = lo, hi, [], [], []
        self.root = root  # task -> the delegation tree its session is in
        self.after_change = after_change
        self.late, self.early = sum(t >= hi for t in loose), sum(t < lo for t in loose)

    def add(self, t):
        self.tasks.append(t)
        if t['link'] == 'window':  # its own times say where it ran
            doubt = t['start'] < self.lo or t['end'] >= self.hi
        else:
            # MAYBE: seen at the very start of the record, so it may have begun before it, and before the change too
            doubt = (t['lost_session'] or self.after_change and t['covered'] == outcomes.MAYBE
                     or t['began'] is not None and t['began'] < self.lo)
        if not doubt:
            self.sure.append(t)
            if t['link'] == 'session' and t['began'] is None:
                self.undated.append(t)

    def strays(self, passed=None, shared=()):
        """How many of the sure tasks (accepted, rejected or, with None, all) the calls without a session id put in doubt."""
        sure = _count((t for t in self.sure if t['link'] == 'session' and id(t) not in shared), passed)
        return min(sure, min(sure, self.late) + min(_count((t for t in self.undated if id(t) not in shared), passed), self.early))

    def named(self, tasks, unlinked=0, timed=0):
        """How many of `tasks` other outcomes may share calls with. One that names no session could, with its link, have been
        seen to name the session that delegated a whole tree, and so to share the calls of each task in it: one tree for each
        of `unlinked` (tied to no call) and of `timed` (tied by time, or about work outside this side). An outcome tied by
        time that is alone in its tree is taken to be about that tree, so `timed` does not put it in doubt."""
        trees, linked = Counter(map(self.root, tasks)), {self.root(t) for t in tasks if t['link'] == 'session'}
        for tree, n in trees.most_common():
            if timed and (n > 1 or tree in linked):
                timed -= 1
            elif unlinked:
                unlinked -= 1
            else:
                continue
            yield n

    def doubtful(self, passed=None, shared=(), unlinked=0, timed=0):
        """How many tasks may not belong here. Also in doubt: those in `shared` (ids, Python's), whose calls are another
        task's too, and those that outcomes without a session may share (named)."""
        alone = [t for t in self.sure if id(t) not in shared and (passed is None or bool(t['passed']) == passed)]
        return (_count(self.tasks, passed) - len(alone)
                + min(len(alone), self.strays(passed, shared) + sum(self.named(alone, unlinked, timed))))


def _orphans(rows, meta, tasks):
    """{(profile, session id): (first call, last call)} of the sessions that any of the joined `tasks` may have delegated, because no
    state.db entry says who did: it is gone, or that of a session above it is. Hermes profiles are one family, each agent is one of its
    own. Claude Code and SDK sessions name no parent at all, nor does a home without any state.db, so theirs says nothing."""
    family = lambda p: p if p.startswith('agent:') else ''  # noqa: E731
    ours, kin, known, since = {family(k[0]) for t in tasks for k in t['rowbounds']}, outcomes.Kin(meta), {}, min((
        t['began'] for t in tasks if t['began'] is not None), default=UNBOUNDED)
    ids = {k for t in tasks if t['link'] == 'session' for k in t['rowbounds']}
    since = min([since, *(r['started_at'] for r in rows if outcomes._key(r) in ids)]) - outcomes.EARLY_S
    names = {f'agent:{a}' for a in ('codex', 'opencode')}
    if not any(m.get('profile') and not m['profile'].startswith('agent:') for m in meta.values()):
        ours.discard('')

    def placed(sid):
        m = meta.get(sid)
        return bool(m) and (m.get('parent') is not None or m.get('parent_known', True) or m.get('profile') not in names)
    out = {}
    for r in rows:
        key, at = (r['profile'], r['session_id']), r['started_at']
        if not key[1] or at is None or at < since or family(key[0]) not in ours or key[0].startswith('agent:') and key[0] not in names:
            continue
        if key not in known:
            known[key] = all(map(placed, kin.above(key[1])))
        if not known[key]:
            first, last = out.get(key, (at, at))
            out[key] = min(first, at), max(last, at)
    return out


def quality(tasks, rows, meta, mult, profiles, windows, reason=None, gone=None, gaps=None):
    """Pass rate and weighted units per verified success, before vs after, from outcomes joined to the ledger. A task
    counts only if it covers at least one call of an affected profile and ALL its calls fall inside one window, so its
    cost never crosses the start; spanning tasks are skipped and counted. A task without calls is not in the pass rate, but it
    may have been one of these tasks: it is set against 'held', 'regressed' and any claim about cost. So is a task that may
    also have run outside its window (_Side): each answer must hold with and without it. Outcomes that share
    calls are not independent observations: each answer must hold with and without any of them, and there is none when too
    few others are left. An outcome tied by time to a call that names no session, or made while a session ran whose calls are
    `gone` (outcomes.may_have_run), may be one of many about one session, so it counts as sharing.
    status: held | regressed | unclear | not checked."""
    b0, a0, e = windows
    sides, skipped, profiles, orphans = {'before': [], 'after': []}, Counter(), set(profiles), {}
    keys, paid, lost, nameless_main = {}, {'before': [], 'after': []}, {'before': [], 'after': [], 'either': []}, set()
    kin, info, joined = outcomes.Kin(meta) if tasks else None, {}, []

    def ran_in(t):  # the session it names, else those of the calls made at its time
        return {t['session_id']} if t['session_id'] else {info[k][2] for k in t['rowbounds']} - {None}

    def root(t):
        return kin.top(min(ran_in(t))) if ran_in(t) else id(t)
    placed = {'before': _Side(b0, a0, (), root=root), 'after': _Side(a0, e, (), True, root)}
    if tasks:
        info = {outcomes._key(r): (r['started_at'], r['profile'], r['session_id']) for r in rows}
        nameless_main = {outcomes._key(r) for r in rows if outcomes.sessionless(r)}
        joined = outcomes.join(tasks, rows, meta, mult, window_profiles=profiles, gaps=gaps)
        orphans = _orphans(rows, meta, joined)
        adopted = any(k[0] in profiles for k in orphans)
        # a child that an affected profile lists, without calls in that ledger: calls under the same id in another may be another session's
        have = {(r['profile'], r['session_id']) for r in rows}
        abroad = {sid for sid, names in outcomes._listed(meta).items() for p, m in names.items()
                  if p in profiles and (p, sid) not in have and m.get('parent') and not outcomes._unused(m)}
        if any(t.get('stray') for t in joined):
            since = min(t['began'] if t['began'] is not None else min(info[k][0] for k in t['rowbounds'])
                        for t in joined if t['link'] == 'session') - outcomes.EARLY_S
            loose = [r['started_at'] for r in rows if outcomes.sessionless(r) and r['started_at'] >= since]
        else:
            loose = []
        if loose or orphans:  # a session whose parent is not known is one task's at most, like a call without a session
            loose += [at for ends in orphans.values() for at in {*ends}]
            placed = {'before': _Side(b0, a0, loose, root=root), 'after': _Side(a0, e, loose, True, root)}
        for t in joined:
            ks = t['rowbounds']  # every call it covers, known usage or not
            if ks and (t['silent'] or adopted or not abroad.isdisjoint(info[k][2] for k in ks)) and not {info[k][1] for k in ks} & profiles:
                # what is left ran in other profiles; the calls that are gone may have been in an affected one, at any time
                t = dict(t, rowbounds={}, link=None)
                ks = t['rowbounds']
            if not ks:
                skipped['not joined to the ledger'] += 1
                side = _when(t, windows)
                if side:
                    lost[side].append(t)
                if side in paid:
                    paid[side].append(t)
                continue
            if not {info[k][1] for k in ks} & profiles:
                skipped['other profiles only'] += 1
                continue
            lo, hi = min(info[k][0] for k in ks), max(info[k][0] for k in ks)
            side = 'before' if b0 <= lo and hi < a0 else 'after' if a0 <= lo and hi < e else None
            if side:
                sides[side].append(t)
                placed[side].add(t)
                paid[side].append(t)
                keys[t['id']] = ks
            elif hi < b0 or lo >= e:
                skipped['outside both windows'] += 1
            else:
                skipped['spans a window edge'] += 1
    before, after = _summary(sides['before']), _summary(sides['after'])
    uses = Counter(k for ks in keys.values() for k in set(ks))
    here = [t for ts in sides.values() for t in ts]
    shares = {id(t) for t in here if any(uses[k] > 1 for k in t['rowbounds'])}
    # also those that may share: an outcome that names a session may cover every session that one may have delegated
    by_name, within, seen_to = defaultdict(set), defaultdict(set), set(shares)
    for t in here + [t for ts in lost.values() for t in ts]:
        ran = ran_in(t)
        for sid in ran:
            kin.tie(min(ran), sid)
            within[sid].add(id(t))
        if t['session_id']:
            by_name[t['session_id']].add(id(t))
    below = defaultdict(set)  # session some outcome names: the outcomes whose sessions it may have delegated, itself included
    for sid, ids in within.items():
        for up in kin.above(sid) & by_name.keys():
            below[up] |= ids
    for ids in below.values():
        if len(ids) > 1:
            shares |= ids
    missing = outcomes.spans((began, end) for _, began, end, p in (gone or {}).values() if p is None or p in profiles)
    shares |= {id(t) for t in here if t['link'] == 'window' and (not nameless_main.isdisjoint(t['rowbounds'])
                                                                or outcomes.within(missing, t['start'], t['end']))}
    shares &= {id(t) for t in here}
    shared = len(shares)
    out = dict(before=before, after=after, skipped=dict(skipped), shared_calls=shared, diff=None, interval=None,
               without_calls={k: len(v) for k, v in lost.items()}, unplaced={k: s.doubtful() for k, s in placed.items()},
               min_outcomes=QUALITY_MIN, margin=QUALITY_MARGIN, cost_per_accepted=None)
    nb, na = before['outcomes'], after['outcomes']
    if min(nb, na) < QUALITY_MIN:
        why = reason or f'{nb} before / {na} after joined outcomes; need >={QUALITY_MIN} each side'
    elif min(sum(id(t) not in shares for t in ts) for ts in sides.values()) < QUALITY_MIN:
        why = f'{shared} outcomes share calls with another, so they are not independent; record one outcome per session'
    elif not before['passed'] + after['passed']:
        why = 'no verified successes on either side'
    else:
        why = None
    if why:
        out.update(status='not checked', reason=why)
        return out
    kb, ka = before['passed'], after['passed']
    d, lo, hi = pass_rate_diff(kb, nb, ka, na)
    # tasks without calls, set against each answer: against 'held' the accepted ones were before and the rejected ones after
    early, late = [*lost['before'], *lost['either']], [*lost['after'], *lost['either']]
    (eb, rb), (ea, ra) = ((sum(bool(t['passed']) for t in ts), sum(not t['passed'] for t in ts)) for ts in (early, late))
    # and tasks that may not belong to their side: against 'held' the rejected ones before and the accepted ones after do not
    # an outcome without a session id may name any session that ran by the time it was tested, on either side
    free, loose_ends = [t for t in joined if not t['session_id']], []
    # a session of unknown parent above or among those of an outcome: the outcome of that parent would share its calls
    unlinked = len({k[1] for k in orphans} & {up for sid in within for up in kin.above(sid)}) if orphans else 0
    for ts, since in ((early, b0), (late, a0)):
        untied = {id(t) for t in ts if not t['session_id']}
        done = [t['end'] if t['start'] is not None else t.get('recorded_at') for t in free if id(t) not in untied]
        loose_ends.append((len(untied) + unlinked, sum(x is None or x >= since for x in done)))
    (xb, yb, ub), (xa, ya, ua) = ([s.doubtful(p, shares, *n) for p in (True, False, None)] for s, n in zip(placed.values(), loose_ends))
    unplaced, status = sum(out['unplaced'].values()), 'unclear'
    if min(nb - ub, na - ua) >= QUALITY_MIN:
        worst = pass_rate_diff(kb + eb, nb + eb - yb, ka - xa, na + ra - xa)[1]
        best = pass_rate_diff(kb - xb, nb + rb - xb, ka + ea, na + ea - ya)[2]
        status = 'regressed' if best < 0 else 'held' if worst >= -QUALITY_MARGIN else 'unclear'
    out['cost_per_accepted'] = _task_cost(paid['before'], paid['after'], lost['either'],
                                          {id(t) for s in placed.values() for t in s.tasks} - {id(t) for s in placed.values() for t in s.sure},
                                          sum(s.strays() for s in placed.values()), _adrift([paid['before'], paid['after']], rows, meta, mult, windows),
                                          len(orphans))
    nameless = len({id(t) for t in free}) if any(map(sum, loose_ends)) else 0
    if nameless or shares != seen_to:  # what shares a call is one unit: without knowing which do, there is no interval
        out['cost_per_accepted'].update(result='unclear', diff=None, interval=None, reason=(
            f'{nameless} outcomes name no session, so they may share calls with the others' if nameless else
            'some outcomes may share calls: which session delegated which is not certain'))
    without = len({id(t) for t in early + late})
    because = ' and '.join(x for x in (f'{without} tasks have no calls in the ledger' if without else '',
                                       f'{unplaced} may also have run outside their side of the change' if unplaced else '',
                                       f'{shared} share calls with another' if shared else '',
                                       f'{len(orphans)} sessions of unknown parent may be theirs' if orphans else '',
                                       f'{nameless} name no session and may share calls with others' if nameless else '') if x)
    out.update(status=status, diff=round(d, 4), interval=(round(lo, 4), round(hi, 4)), reason={
        'regressed': 'pass rate fell (90% interval entirely below 0)',
        'held': f'pass rate drop ruled out beyond {100 * QUALITY_MARGIN:.0f} points (90% interval)',
        'unclear': f'cannot yet rule out a pass-rate drop over {100 * QUALITY_MARGIN:.0f} points'
                   + (f', because {because}' if because and (hi < 0 or lo >= -QUALITY_MARGIN) else '')}[status])
    return out


def window_start(exp, now):
    """Where the same-length before window begins: the earliest time report() reads outcomes for."""
    s = exp['started_at']
    return s - max(judged_to(exp, now) - s, 0)


def load_outcomes(home, results=None, window_start=None):
    """(tasks or None, reason) for the quality guard: --results files, else the outcome store. Never raises on input:
    a missing store means 'no outcomes recorded'; an unreadable one is named by error class only (its message can
    carry paths or task ids, and the reason lands in --json)."""
    try:
        if results:
            return outcomes.load_tasks(results), None
        tasks, stats = outcomes.load_store(Path(home), window_start=window_start)
        damaged = stats.get('damaged')
        return (None, damaged) if damaged else (tasks, None)
    except outcomes.NoOutcomes as e:
        return None, e.damaged or 'no outcomes recorded'
    except outcomes.InputError as e:
        if not results:
            return None, f'{outcomes.DAMAGED}: unreadable ({type(e).__name__}); `tokenscope outcomes` shows why'
        return None, f'outcomes unreadable ({type(e).__name__}); `tokenscope outcomes` shows why'


def gated(verdict, q, other=None):
    """Cost verdict after the task guard. The cost verdict is per call; a lever that makes calls cheaper but needs more of
    them is no improvement. So plain 'improved' needs quality 'held' AND less spent per accepted task; without that
    evidence it reads 'improved per recorded call (...)': a call that is gone and that no source counted is not missed (ABOUT). A quality regression is always surfaced; on
    `other` ('work' or 'models': that mix shifted) it does not say that the change caused it, so it rejects nothing."""
    s, cost = q['status'], (q.get('cost_per_accepted') or {}).get('result')
    if verdict.startswith('improved') and str(q.get('reason')).startswith(outcomes.DAMAGED):
        return 'inconclusive (outcome store damaged)'  # an unread task may be the regression that rejects it
    if s == 'regressed' and other:
        return f'{verdict} (quality regressed on other {other})'
    if s == 'regressed':
        return 'rejected (quality regressed)' if verdict.startswith('improved') else f'{verdict} (quality regressed)'
    if not verdict.startswith('improved'):
        return verdict
    if cost == 'rose':
        return 'rejected (cost per accepted task rose)'
    if s == 'held' and cost == 'fell':
        return verdict
    verdict = verdict.replace('improved', 'improved per recorded call', 1)
    tag = {'held': 'cost per accepted task unclear', 'unclear': 'quality unclear'}.get(s, 'quality not checked')
    return _limited(verdict, tag)


def next_steps(r, short=(), missing=None):
    """Plain next actions for the guided baseline -> change -> verify loop. `short`: profiles whose ledger lacks counted calls."""
    name, v, q, out = r['name'], r['verdict'], r['quality'], [missing] if missing else []
    if r['config_warnings']:
        out.append('check the lever is really applied (see WARNING lines), then re-run the report')
    d = r['decision']
    waiting, over = d['state'] == 'waiting', d['state'] == 'due'
    longer = f'`tokenscope experiment decide {name} WHEN` sets a later date, but then `improved` is not verified; a new experiment with a later date can be'
    if waiting:
        out.append(f"leave the change in place: the verdict comes on {_date(d['at'])}")
        if q['status'] == 'regressed':
            out.append('the pass rate has fallen so far (90% interval entirely below 0). This is a warning and no verdict, and looking daily makes a false one '
                       'more likely: check the failed tasks, and revert the change if it explains them')
    if r['vs_same_length']['verdict'] == 'too little data':
        sb, sa = r['vs_same_length']['sessions']
        if not sb and sa and not r['before']['calls']:  # a longer run only reaches further back into the same empty past
            out.append('no ledger data before the start, so this can never conclude: revert the lever for a baseline period, '
                       f'`tokenscope experiment stop {name}`, then start a new experiment when you re-apply it')
        elif over:
            out.append(f'too few sessions up to the decision date: {sb} before / {sa} after; need >=30 each side (or >=10 and >=3 active days). {longer}')
        elif d['state'] != 'stopped_early' and not r['running']:  # one without a decision date
            out.append(f'it was stopped with too few sessions: {sb} before / {sa} after; need >=30 each side (or >=10 and >=3 active days). '
                       'Only a new experiment can give an answer')
        elif d['state'] != 'stopped_early':
            limit = r['comparable']
            whole = limit and (f"Both periods are stored whole until {_date(limit['until'])}" if limit['until'] > r['started_at'] + r['days_elapsed'] * 86400 else
                               f"{limit['profile']} keeps its calls for {limit['kept_seconds'] / 86400:g} days, so those from before the change can go at any time")
            out.append(f'keep it running: {sb} sessions before / {sa} after; need >=30 each side (or >=10 and >=3 active days)'
                       + (f'. {whole}: to run longer, {KEEP}' if limit else ''))
    if q['status'] == 'not checked':
        out.append(f"record one outcome per agent session: `tokenscope outcome record --id ID --passed|--failed --session SID` "
                   f"(or `tokenscope outcome run --session SID -- <your test command>`; without --session it only joins calls made "
                   f"while the command runs); need >={QUALITY_MIN} on each side of the change")
    elif q['status'] == 'unclear':
        out.append('record more outcomes: the pass rate cannot yet rule out a drop' + (' (only those of work done up to the decision date count)' if over else ''))
    if v == 'rejected (quality regressed)' or v.endswith('(quality regressed)'):
        out.append(f'revert the change: the pass rate fell; then `tokenscope experiment stop {name}`')
    elif v.startswith('rejected (cost per'):
        out.append(f'revert the change: each call is cheaper, but an accepted task needs more in total; then `tokenscope experiment stop {name}`')
    elif v == 'improved':
        out.append(f"keep the change: cheaper per call and per accepted task, with quality held; `tokenscope experiment stop {name}` to freeze the result")
    elif v.startswith('inconclusive (some usage unknown)') and short:
        out.append(f"calls that Hermes counted are not in the ledger of {', '.join(short)}: check that TokenScope records there "
                   f'(`tokenscope doctor`), then compare periods that are recorded in full')
    elif v.startswith('inconclusive (some usage unknown)') and _uncaptured(*(r.get(k) or {} for k in ('before', 'after'))):
        out.append('the source counted use that it stored no call for: a larger change, or periods without such sessions, can still be shown')
    elif v.startswith('inconclusive (some usage unknown)'):  # a control cannot recover what was never reported
        out.append('some usage is unknown: find the provider or route that reports none, then compare windows without it')
    elif v.startswith(DELETED):
        out.append('calls of these periods have been deleted, so running longer does not help')
        out.append(f'for the next experiment, {KEEP}')
        h = r['history']
        out.append(f"`tokenscope history --days {h['days']}` can still answer" + (f", from {h['from_day']} on" if h['from_day'] else '')
                   + ': its daily sums hold every day before and since the change' + ('' if r['running'] else ', but its later period ends today, not when you stopped') if h['can'] else
                   f"`tokenscope history` cannot answer either: {h['why']}")
    elif v.startswith(NO_IDS):
        out.append('some calls name no session: record each with its session id (`session_id` in the SDK), then compare periods recorded that way')
    elif v == 'inconclusive (outcome store damaged)':
        out.append('repair the outcome store (`tokenscope outcomes` says what is wrong), then re-run the report')
    elif v.startswith('inconclusive (total use disagrees)'):
        out.append('compare failed and auxiliary calls before and after: they cancel what each answered call saved')
    elif v.startswith('inconclusive (periods recorded differently)'):  # neither a longer run nor a control can fix that
        out.append('compare two periods that the same source recorded, for the same profiles')
    elif v.startswith(SHIFTED):  # more of the same two periods changes nothing
        out.append('the two periods worked on different projects: compare periods that worked on the same ones')
    elif v.startswith(OTHER_MODELS):
        out.append('the model is the change under test: compare both on the same tasks (`tokenscope eval`)' if _tests_model(r['lever']) else
                   'the two periods used different models: compare periods that used the same ones')
    elif v == STOPPED_EARLY:
        out.append('to get a verdict, make the change again in a new experiment and leave it in place until its decision date')
    elif UNFIXED in v:
        out.append('to verify it, start a new experiment: its decision date is then fixed before its figures can be seen')
    elif v.startswith('inconclusive') and v != NOT_READ:
        out.append(f'name an unaffected profile with --control, or judge a longer period: {longer}' if over else 'run longer, or name an unaffected profile with --control')
    elif v in ('worse', 'no detectable change') and r['running']:
        out.append(f'nothing saved so far: consider reverting, then `tokenscope experiment stop {name}`')
    return out


def _missed(rows, meta, now, named, kept):
    """(outcomes.may_have_run of the calls that are not in the ledger although state.db shows the session, those of them whose number it does
    not say): what Hermes counted, and 1 for each session it kept no count of that is missing some. A count of 0 is not
    taken for such a session: Hermes says there that nothing was answered."""
    counted = outcomes.lost_calls(rows, meta, now=now, named=named, kept=kept)
    vague = {k: n for k, n in outcomes.without_rows(rows, meta, now=now, named=named, kept=kept).items()
             if k not in counted and (meta.get(k) or meta.get(k[1]) or {}).get('calls') is None}
    return outcomes.may_have_run({**vague, **counted}, rows, meta), vague.keys()


def _vanished(exp, rows, a, b):
    """The control recorded when the experiment was started, as an entry of `lost`, when it made calls in a <= t < b and none is left."""
    was = exp.get('control_at_start') or {}  # none in an experiment started by an earlier version
    name, at = was.get('profile'), was.get('last_call_at')
    if name is None or at is None or not a <= at < b or name in exp['profiles'] or any(
            r['profile'] == name and r['kind'] == 'main' and a <= r['started_at'] < b for r in rows):
        return {}
    return {(name, None): (1, at, at, name)}


def _controls(rows, lost, affected, a, b, vague=()):
    """The unaffected profile with most main calls in a <= t < b, as a list: with calls missing (`lost`), every one that may
    have been it, the one that may have had most first. `vague`: those of `lost` that stand for an unknown number."""
    seen = Counter(r['profile'] for r in rows if r['kind'] == 'main' and a <= r['started_at'] < b and r['profile'] not in affected)
    most, anywhere = Counter(seen), 0
    for key, (n, began, end, profile) in lost.items():
        if began < b and end >= a:
            p, n = key[0], UNBOUNDED if key in vague else n
            anywhere += n if profile is None else 0
            most[p] += n if profile is not None and p not in affected else 0
    if anywhere:
        most.update(dict.fromkeys({r['profile'] for r in rows} - set(affected), anywhere))
    top = seen.most_common(1)
    if most == seen:
        return [p for p, _ in top]
    return [p for p, n in most.most_common() if n >= (top[0][1] if top else 1)]


def _stored_part(exp, cut, length, again):
    """The same report over the longest equal periods beside the change that are stored whole, or None: the change is the inner end of
    both, and their length is set by the time up to which calls are gone (`cut`), never by what the calls say. It is an answer about these
    periods only, so it stands beside the verdict and does not replace it. `again`: report() of an experiment."""
    s = exp['started_at']
    if cut is None or cut >= s:
        return None
    size = min(length, s - cut)
    r = again(dict(exp, stopped_at=s + size, decision=None))  # the day you look sets its length, so it is not fixed in advance
    v = r['vs_same_length']
    return dict(before_from=s - size, change=s, after_to=s + size, days=round(size / 86400, 2), verdict=r['verdict'], quality=r['quality']['status'],
                **{k: v[k] for k in ('note', 'rel', 'interval_rel', 'sessions')}, active_days=v['days'])


def _part_text(p):
    iv = '' if p['rel'] is None else f" {100 * p['rel']:+.1f}% (90% interval {100 * p['interval_rel'][0]:+.1f}..{100 * p['interval_rel'][1]:+.1f}%)"
    return (f"only {p['days']:g} day{'s' * (p['days'] != 1)} each side of the change can still be compared whole ({_date(p['before_from'])} .. {_date(p['after_to'])}): "
            f"{p['verdict']}{iv}; sessions {p['sessions'][0]}/{p['sessions'][1]}" + (f"; {p['note']}" if p['note'] else ''))


def _history(home, exp, meta, now):
    """Can `tokenscope history` compare the days since the change with as many before it? dict(days, can, why, from_day: None, or the day
    from which on it can, because it compares a week at least)"""
    last, change = history.day_of(now), history.day_of(exp['started_at'])
    days = max(history.MIN_PERIOD, last - change)
    why = (f'it compares {history.MAX_PERIOD} days at most' if days > history.MAX_PERIOD else
           history.unrecorded(home, exp['profiles'], change - days, last, meta, now))
    return dict(days=days, can=why is None, why=why, from_day=history.day_text(change + days) if change + days > last else None)


def report(exp, rows, meta, mult, home, control=None, now=None, tasks=None, outcomes_reason=None, missing=None, *, _part=False):
    """tasks: outcome tasks (outcomes.load_store / load_tasks) for the quality guard; None = none recorded.
    rows: every attempt in the ledger. With only the recent ones, a long session seems to have lost its earlier calls.
    missing: refresh.missing, the newest usage that is not in the ledger yet. It could turn any verdict, so none is given."""
    now = now or time.time()
    s, e, when = exp['started_at'], judged_to(exp, now), decision(exp, now)
    early = when['state'] in ('waiting', 'stopped_early')
    length = max(e - s, 0)
    wins = (s - length, s, e)
    caps = modelcaps.load(home)  # a recorded context size bounds what a failed call can have used
    held = outcomes.kept_from(home, now)
    lost, unsaid = _missed(rows, meta, now, exp['profiles'], held)
    absent = {**outcomes.may_have_run(outcomes.without_rows(rows, meta, now=now, named=exp['profiles'], kept=held), rows, meta), **lost}
    gaps = capture.load(home, rows, mult)
    # any profile may have been the control, also one that state.db shows was active and that has no call in the ledger
    everyone = {k[0] if isinstance(k, tuple) else m.get('profile') for k, m in meta.items()} - {None}
    missed, vague = _missed(rows, meta, now, everyone, held)
    was = _vanished(exp, rows, s - length, s)
    missed.update(was)
    names = [control] if control else _controls(rows, missed, exp['profiles'], s - length, e, {*vague, *was}) or [None]
    cut = capture.deleted(home, {*exp['profiles'], *filter(None, names)}, s - max(length, BASELINE_DAYS * 86400), meta, now)
    before, after, base = _compare_profiles(rows, meta, mult, exp['profiles'], wins, caps, lost, gaps=gaps, deleted=cut, vague=unsaid)
    folders = projects.of(meta)

    def work(names):  # the doubts about the same-length and the 14-day comparison, and how far the first two mixes are apart
        old, new, long = (project_mix(rows, meta, names, a, b) for a, b in (wins[:2], wins[1:], (s - BASELINE_DAYS * 86400, s)))
        same, longer = (work_doubt([m], new, folders) if m and new else None for m in (old, long))
        return same, longer, _apart(old, new) if old and new and same in (None, OTHER_WORK) else None

    doubt, doubt14, moved = work(exp['profiles'])  # moved: None when the projects are not known, or one side has no calls
    swapped = lambda b, a: not _tests_model(exp['lever']) and _swapped(b, a)  # noqa: E731
    tried = []
    for name in names:
        ctl, cpair, cpair14 = None, None, None
        if name:
            cb, ca, cbase = _compare_profiles(rows, meta, mult, [name], wins, caps, missed, gaps=gaps, deleted=cut, vague=vague)
            cpair, cpair14 = (cb, ca), (cbase, ca)
            ctl = dict(profile=name, **_same_work(compare(cb, ca), work([name])[0], _swapped(cb, ca)), calls=(cb['calls'], ca['calls']))
            ctl = _on_date(ctl, when) if early else ctl
        tried.append((_on_date(_same_work(compare(before, after, cpair), doubt, swapped(before, after)), when),
                      _on_date(_same_work(compare(base, after, cpair14), doubt14, swapped(base, after)), when), ctl))
    # more than one only when calls are missing: each saving must then hold against every one that may have been the busiest
    worst = lambda k: min(tried, key=lambda x: (x[k]['verdict'].startswith('improved'), x[k]['verdict'] == 'improved'))
    (cmp_, _, ctl), cmp14 = worst(0), worst(1)[1]
    shift = mix_shift(before, after)
    conf = [f"model mix shifted {shift:.0f} points" + (' (>15: flagged)' if shift > MIX_FLAG else ''),
            doubt or 'no calls on one side to compare projects of' if moved is None else
            f'project mix shifted {moved:.0f} points' + (' (>15: flagged)' if doubt else ''),
            'different tasks inside the same projects are not controlled',
            f"workload size: {before['calls']} calls before vs {after['calls']} after"]
    gone = sorted(before['_profiles'] - after['_profiles'])
    if gone:
        conf.append(f"no calls of {', '.join(gone)} after the change: it stopped working or stopped recording")
    strip = lambda m: {k: v for k, v in m.items() if not k.startswith('_')}
    q = quality(tasks, rows, meta, mult, exp['profiles'], wins, outcomes_reason or (None if tasks else 'no outcomes recorded'), absent, gaps)
    if (cost := q['cost_per_accepted']) and cost['result'] in ('fell', 'rose') and (why := _deleted(before, after)):  # a task may be there in part
        q['cost_per_accepted'] = dict(cost, result='unclear', diff=None, interval=None, reason=why)
    elif cost and early and cost['result'] in ('fell', 'rose'):
        q['cost_per_accepted'] = dict(cost, result='unclear', reason='no answer before the decision date')
    r = dict(name=exp['name'], lever=exp['lever'], profiles=exp['profiles'], running=exp['stopped_at'] is None, note=NOTE,
             started_at=s, days_elapsed=round(length / 86400, 2), about=ABOUT, decision=when,
             verdict=cmp_['verdict'] if early else gated(cmp_['verdict'], q, 'models' if swapped(before, after) else 'work' if doubt == OTHER_WORK else None), vs_same_length=cmp_, vs_14d_baseline=cmp14,
             quality=q, before=strip(before), after=strip(after), baseline_14d=strip(base), neutral_control=ctl, model_mix_shift_points=round(shift, 1),
             model_mix_flag=shift > MIX_FLAG, project_mix_shift_points=None if moved is None else round(moved, 1),
             project_mix_flag=None if moved is None else doubt == OTHER_WORK, capture=capture.beside(home, exp['profiles'], s - length), confounders=conf, config_warnings=config_warnings(exp, home),
             threshold=f'>=10% fewer weighted units per call, 90% interval excluding 0, no rise in compression-after-rebuilds, less spent per accepted task, and pass '
                       f'rate held: >={QUALITY_MIN} outcomes each side, 90% interval rules out a drop over {100 * QUALITY_MARGIN:.0f} points')
    if missing and cmp_['verdict'] not in ('too little data', DELETED, NOT_DUE):
        r['verdict'] = NOT_READ
    if _part:
        return r
    r['pricing'] = pricing.record(mult, exp['profiles'])
    over = capture.gone_before(cut, exp['profiles'], s - length, e)
    r['stored_comparison'] = _stored_part(exp, over, length, lambda x: report(x, rows, meta, mult, home, control, now, tasks, outcomes_reason, missing, _part=True))
    if early and r['stored_comparison'] and r['stored_comparison']['verdict'].startswith(CLAIMS):
        r['stored_comparison']['verdict'] = NOT_DUE if when['state'] == 'waiting' else STOPPED_EARLY
    r['comparable'] = comparable(home, exp['profiles'], s, when['at'])
    r['history'] = _history(home, exp, meta, now) if over is not None else None
    r['next'] = next_steps(r, sorted(before['_short'] | after['_short']), missing)
    return r


def status(exp, rows, meta, mult, home, now=None, tasks=None, outcomes_reason=None):
    """Short row for the digest: name, days elapsed, verdict, min-data status, quality guard."""
    r = report(exp, rows, meta, mult, home, now=now, tasks=tasks, outcomes_reason=outcomes_reason)
    v, c = r['vs_same_length'], r['neutral_control']
    return dict(name=r['name'], lever=r['lever'], running=r['running'], days_elapsed=r['days_elapsed'], verdict=r['verdict'],
                min_data='met' if _plenty(v['sessions'], v['days']) else 'not met', sessions=v['sessions'],
                rel=v['rel'], interval_rel=v['interval_rel'], control=c, quality=r['quality']['status'], decision=r['decision'], next=r['next'], note=r['note'])


# ---- does a verified improvement still hold? -------------------------------------------------------------------------
# The ledger forgets (7 days by default), so what the result was measured against is kept with it: numbers per session,
# no ids. The question is the one the improvement answered, "at least 10% less than before the change", put to later
# calls with the same test (claims.cheaper). Nothing here can verify anything.
HOLD_DAYS = 7  # the later period: as long as the measured one, at least this, and never before the end of that one
_SETS = ('_short', '_loggers', '_profiles')


def freeze(m):
    """window_metrics as JSON: sets as lists, "no upper end" as null."""
    out = {k: sorted(v) if k in _SETS else v for k, v in m.items()}
    for k in ('_units', '_adrift'):
        out[k] = m[k] and [[None if x == UNBOUNDED else x for x in u] for u in m[k]]
    out['_spent'] = None if m['_spent'] == UNBOUNDED else m['_spent']
    return out


def thaw(d):
    """The metrics freeze() wrote. KeyError, TypeError or ValueError when they are not whole."""
    out = {k: set(v) if k in _SETS else v for k, v in d.items()}
    for k in ('_units', '_adrift'):  # _adrift: not in a window frozen by an earlier version
        out[k] = d.get(k) and [[UNBOUNDED if x is None else x + 0 for x in u] for u in d[k]]
    out['_spent'] = UNBOUNDED if d['_spent'] is None else d['_spent'] + 0
    if any(len(u) != 6 for u in out['_units']) or any(len(u) != 2 for u in out['_adrift'] or ()) or any(len(x) != 2 for x in d['_per_session']) or len(d['_rebuild']) != 4:
        raise ValueError('not a frozen window')
    for k in (*_SETS, '_sessions', '_rows', 'active_days', 'answered_calls', 'model_mix', 'calls_without_session', 'calls_not_in_ledger'):
        out[k]
    return out


def project_mix(rows, meta, profiles, a, b):
    """{projects.Folders.stamp: percent of the main calls in a <= t < b}. '' stands for calls without a recorded project."""
    n, folders, shared = Counter(), projects.of(meta), shared_ids({session_key(r) for r in rows if r['session_id']})
    for r in rows:
        if r['kind'] == 'main' and r['profile'] in profiles and a <= r['started_at'] < b:
            n[folders.stamp(folders.project(session_meta(meta, session_key(r), shared) if r['session_id'] else None)) or ''] += 1
    return {k: round(100 * v / sum(n.values()), 1) for k, v in sorted(n.items())}


def _apart(a, b):
    return max((abs(a.get(k, 0) - b.get(k, 0)) for k in {*a, *b}), default=0)


def work_doubt(earlier, later, folders):
    """Why the project mixes in `earlier` and `later` do not show the same work, or None: OTHER_WORK when they differ, whatever
    the unknown projects were. A project stored by a version before projects.py, or under another key, is not known: it can
    neither match one of now nor differ from it."""
    unknown = lambda m: sum(v for k, v in m.items() if not folders.current(k))  # noqa: E731
    surely = lambda a, b: max((v - b.get(k, 0) for k, v in a.items() if folders.current(k)), default=0) - unknown(b)  # noqa: E731
    if max(max(surely(m, later), surely(later, m)) for m in earlier) > MIX_FLAG:
        return OTHER_WORK
    worst = max((*earlier, later), key=unknown)
    if unknown(worst) > MIX_FLAG:
        return ('the project of these calls is not recorded' if worst.get('', 0) * 2 >= unknown(worst) else
                'the projects of these calls were recorded by an older version or under another key') + ', so a change of work cannot be told apart'
    if max(_apart(m, later) for m in earlier) > MIX_FLAG:
        return OTHER_WORK


def _less(side, share):
    return [(lo * (1 - share), hi * (1 - share), n) for lo, hi, n in side]


def lapsed(before, later):
    """Does `later`, for certain, cost more than 90% of what `before` cost per answered call, for the answers alone and for
    everything consumed? Then "at least 10% less than before" is false, whatever the missing numbers were."""
    return all(_cheaper(_side(later, True, e), _less(_side(before, False, e), THRESHOLD)) for e in (False, True))


def _control_rose(before, later):
    """None when the control surely rose by less than 10%, else why it does not clear a rise."""
    if not (before['answered_calls'] and later['answered_calls'] and _enough(before, later)):
        return 'may have risen too' if later['calls_not_in_ledger'] else 'too little data'
    doubt = _deleted(before, later) or any(m['calls_without_session'] or m['calls_not_in_ledger'] for m in (before, later)) or _differently(before, later)
    return 'may have risen too' if doubt or not _cheaper(_less(_side(before, True), -THRESHOLD), _side(later, False)) else None


def kept(exp, rows, meta, mult, home, r):
    """What monitor() needs from a result that improved, taken when the experiment is stopped. `r`: report() of it."""
    s, e, ps = exp['started_at'], judged_to(exp, exp['stopped_at']), exp['profiles']
    caps, lost = modelcaps.load(home), _missed(rows, meta, e, ps, outcomes.kept_from(home, e))[0]
    gaps = capture.load(home, rows, mult)
    of = lambda names: _compare_profiles(rows, meta, mult, names, (2 * s - e, s, e), caps, lost, gaps=gaps)
    before, after, _ = of(ps)
    c = r['neutral_control']
    return dict(pricing=pricing.record(mult, ps), before=freeze(before), control=c and dict(profile=c['profile'], before=freeze(of([c['profile']])[0])),
                after_model_mix=after['model_mix'], projects=[project_mix(rows, meta, ps, 2 * s - e, s), project_mix(rows, meta, ps, s, e)])


def monitor(exp, kept, rows, meta, mult, home, now=None, tasks=None, outcomes_reason=None, others=()):
    """Does the improvement measured in `exp` still hold? result: 'holds' | 'no_longer_holds' | 'cannot_tell'.

    Later calls are compared with those before the change (cost), and with those of the measured period (pass rate).
    'no_longer_holds' needs one of the two shown (lapsed, or quality 'regressed'); 'holds' needs all that 'improved' needs. A
    difference that other work may explain is neither: another model or project mix, a project mix that is not recorded, a
    control that may have risen, or another recorded change on these profiles (`others`: names). Later calls are priced with the
    multipliers the result was kept with, not with `mult`, those of today."""
    now, s, ps = now or time.time(), exp['started_at'], exp['profiles']
    e = judged_to(exp, exp['stopped_at'])
    start = max(e, now - max(e - s, HOLD_DAYS * 86400))
    before, caps, today = thaw(kept['before']), modelcaps.load(home), mult
    mult, unlike = pricing.of_kept(kept.get('pricing'), today, ps)
    held = outcomes.kept_from(home, now)
    lost, _ = _missed(rows, meta, now, [*ps, *([kept['control']['profile']] if kept['control'] else ())], held)
    absent = {**outcomes.may_have_run(outcomes.without_rows(rows, meta, now=now, named=ps, kept=held), rows, meta), **lost}
    gaps = capture.load(home, rows, mult)
    cut = capture.deleted(home, {*ps, *([kept['control']['profile']] if kept['control'] else ())}, start, meta, now)
    of = lambda names: _compare_profiles(rows, meta, mult, names, (start, start, now), caps, lost, gaps=gaps, deleted=cut)[1]
    later, control, rose, notes = of(ps), None, None, []
    if kept['control']:
        control = thaw(kept['control']['before']), of([kept['control']['profile']])
        rose = _control_rose(*control)
    if any(_multiplier(m, mult) != _multiplier(m, today) for m in {*before['model_mix'], *later['model_mix']}):
        notes.append('priced with the model multipliers of the time the result was kept; limits.json has others now')
    v = compare(before, later, control)
    q = quality(tasks, rows, meta, mult, ps, (s, start, now), outcomes_reason or (None if tasks else 'no outcomes recorded'), absent, gaps)
    missing = max(before['calls_not_in_ledger'], later['calls_not_in_ledger'])
    dearer = (not unlike and v['verdict'] != 'too little data' and not _deleted(before, later) and not _differently(before, later) and not before['calls_without_session'] + later['calls_without_session']
              and (not missing or _surely_alike(before, later)) and lapsed(before, later))
    fell = q['status'] == 'regressed'
    if unlike:
        v = dict(v, verdict='inconclusive', note=unlike)

    doubts = []
    if max(mix_shift(before, later), _apart(kept['after_model_mix'], later['model_mix'])) > MIX_FLAG:
        doubts.append('the model mix shifted')
    folders = projects.of(meta)
    # the measured result may itself span two kinds of work: one recorded before report() withheld that
    if work := work_doubt(kept['projects'], project_mix(rows, meta, ps, start, now), folders) or work_doubt(kept['projects'][:1], kept['projects'][1], folders):
        doubts.append(work)
    if others:
        doubts.append(f"another change was recorded on these profiles ({', '.join(others)})")
    if rose == 'may have risen too' and dearer:
        doubts.append(f"the control profile {kept['control']['profile']} {rose}")
    elif rose == 'too little data':
        notes.append('control not checked: too little data')
    seen = [x for x, y in ((f'cost per answered call is no longer {100 * THRESHOLD:.0f}% below the period before the change', dearer),
                           ('the pass rate fell since it was measured', fell)) if y]
    if seen:
        result, why = ('cannot_tell' if doubts else 'no_longer_holds'), seen + [f'but {d}' for d in doubts]
    elif v['verdict'] == 'improved' and q['status'] == 'held' and not doubts:
        result, why = 'holds', ['still at least 10% cheaper per answered call than before the change, and the pass rate held']
    else:
        result = 'cannot_tell'
        why = [f"cost against the period before the change: {v['verdict']}" + (f" ({v['note']})" if v['note'] else ''),
               f"pass rate: {q['status']}" + (f" ({q['reason']})" if q['status'] != 'held' else ''), *doubts]
    return dict(result=result, reason='; '.join(why), notes=notes + config_warnings(exp, home), compared_from=start, compared_to=now,
                comparison=f'{(now - start) / 86400:.1f} days of calls since the measured period, with the {(e - s) / 86400:.1f} days before the change '
                           '(cost) and with the period after it (pass rate)',
                sessions=v['sessions'], rel=v['rel'], interval_rel=v['interval_rel'], cost=v['verdict'], quality=q['status'])


# ---- rendering -------------------------------------------------------------------------------------------------------

def render(r):
    f = lambda v: '-' if v is None else (f'{v:,}' if isinstance(v, int) else f'{v:g}')
    pc = lambda v: '-' if v is None else f'{100 * v:.1f}%'
    L = [f"experiment {r['name']}: {r['lever']} on {', '.join(r['profiles'])}; {'running' if r['running'] else 'stopped'}, "
         f"{r['days_elapsed']}d, from {datetime.datetime.fromtimestamp(r['started_at']):%Y-%m-%d %H:%M} ({r['note']})"]
    d = r['decision']
    L.append(f"VERDICT: {r['verdict']}" + (f" (the verdict comes on {_date(d['at'])})" if d['state'] == 'waiting' else ''))
    L += [f'capture: {x}' for x in r['capture']['notes']]
    v = r['vs_same_length']
    iv = '' if v['interval_rel'] is None else f" {100 * v['rel']:+.1f}% (90% interval {100 * v['interval_rel'][0]:+.1f}..{100 * v['interval_rel'][1]:+.1f}%)"
    L.append(f"cost vs same-length before: {v['verdict']}{iv}; sessions {v['sessions'][0]}/{v['sessions'][1]}, active days "
             f"{v['days'][0]}/{v['days'][1]}" + (f"; {v['note']}" if v['note'] else ''))
    if r['stored_comparison']:
        L.append('  ' + _part_text(r['stored_comparison']))
    L.append(f"decision date: {d['note']}")
    w = r['vs_14d_baseline']
    L.append(f"vs 14d baseline: {w['verdict']}" + ('' if w['rel'] is None else f" {100 * w['rel']:+.1f}% (90% {100 * w['interval_rel'][0]:+.1f}..{100 * w['interval_rel'][1]:+.1f}%)"))
    c = r['neutral_control']
    L.append('control profile change: ' + ('none with data' if not c else f"{c['profile']} same windows {c['verdict']}"
             + ('' if c['rel'] is None else f" {100 * c['rel']:+.1f}% (90% {100 * c['interval_rel'][0]:+.1f}..{100 * c['interval_rel'][1]:+.1f}%), calls {c['calls'][0]}/{c['calls'][1]}")))
    q, pc1 = r['quality'], (lambda v: '-' if v is None else f'{100 * v:.1f}%')
    L.append(f"quality: {q['status']} ({q['reason']})" + ('' if q['diff'] is None else
             f"; pass rate {100 * q['diff']:+.1f} points (90% {100 * q['interval'][0]:+.1f}..{100 * q['interval'][1]:+.1f})"))
    for side in ('before', 'after'):
        s_ = q[side]
        if s_['outcomes']:
            L.append(f"  {side}: {s_['passed']}/{s_['outcomes']} passed ({pc1(s_['pass_rate'])}), weighted per verified success "
                     + ('undefined' if s_['weighted_per_success'] is None else f"{s_['weighted_per_success']:,.1f}")
                     + (f" ({s_['partially_unknown']} with some unknown usage: " + ('not known in full)' if s_['tied_by_time'] else 'a lower bound)')
                        if s_['partially_unknown'] else '')
                     + (f" ({s_['tied_by_time']} tied by time only, which may include other work)" if s_['tied_by_time'] else '')
                     + (f"; {s_['cost_unknown']} with no usage reported count for pass rate only" if s_['cost_unknown'] else ''))
    if q['cost_per_accepted']:
        t = q['cost_per_accepted']
        L.append(f"cost per accepted task: {t['result']}" + ('' if t['diff'] is None else
                 f" ({t['diff']:+,.1f} units, 90% {t['interval'][0]:+,.1f}..{t['interval'][1]:+,.1f})") + (f"; {t['reason']}" if t['reason'] else ''))
    if q['skipped']:
        L.append('  outcomes not counted: ' + ', '.join(f'{n} {k}' for k, n in sorted(q['skipped'].items())))
    L.append(f"{'metric':<30}{'before':>12}{'after':>12}{'14d base':>12}")
    part = lambda v, m, k: figure(v, m[f'{k}_unknown'])  # a count of the items that said yes
    gap = lambda v, m, k: f(m['compression_unreported'] + m['compression_unobserved'])
    for label, k, fmt in (('weighted units / call', 'wu_per_call', f), ('wu / main-session-hour', 'wu_per_session_hour', f),
                          ('cache_write share', 'cache_write_share', pc), ('cache_read share', 'cache_read_share', pc),
                          ('output share', 'output_share', pc), ('prompt mean', 'prompt_mean', f), ('prompt median', 'prompt_median', f),
                          ('compression events', 'compression_events', f), ('  cache_write after (median)', 'compression_cache_write_after_median', f),
                          ('  rebuilt after compression', 'compression_rebuild_share', pc), ('  no later call or not known', 'compression_events', gap),
                          ('idle rebuilds', 'idle_rebuilds', part),
                          ('  idle rebuild tokens', 'idle_rebuild_tokens', f), ('sessions > 160K', 'sessions_over_cap', part),
                          ('calls / session', 'calls_per_session', f), ('active days', 'active_days', f), ('total calls', 'calls', f),
                          ('  usage unknown (left out)', 'unknown_usage_calls', f), ('  counted, not in ledger', 'calls_not_in_ledger', f),
                          ('  sessions with a capture gap', 'capture_gap_sessions', f),
                          ('failed attempts', 'failed_calls', f),
                          ('all use / answered call, >=', 'consumed_per_answered_call_at_least', f)):
        L.append(f"{label:<30}" + ''.join(f'{fmt(m[k], m, k) if fmt in (gap, part) else fmt(m[k]):>12}' for m in (r['before'], r['after'], r['baseline_14d'])))
    L.append('model mix after: ' + ', '.join(f'{m} {p}%' for m, p in list(r['after']['model_mix'].items())[:3]))
    L.append('verdict about ' + r['about'])
    L.append('confounders: ' + '; '.join(r['confounders']))
    L += ['WARNING: ' + w_ for w_ in r['config_warnings']]
    L.append('meaningful = ' + r['threshold'])
    L += ['NEXT: ' + s_ for s_ in r.get('next', ())]
    return '\n'.join(L)


def render_list(exps):
    return '\n'.join(f"{e['name']:<24}{e['lever']:<30}{','.join(e['profiles']):<16}{'running' if e['stopped_at'] is None else 'stopped':<9}"
                     f"from {_date(e['started_at'])}, " + (f"verdict {_date(e['decision']['at'])}" if e.get('decision') else 'no decision date') for e in exps) or 'no experiments'
