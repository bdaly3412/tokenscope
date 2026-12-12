"""`tokenscope outcomes`: join pass/fail results from an existing runner to weighted cost. Association, not proof;
weighted units are a proxy, not money."""

import datetime
import json
import math
import random
import re
import sys
import xml.etree.ElementTree as ET
from xml.parsers import expat
from collections import defaultdict

from . import attrib, sources
from .diagnose import DEFAULT_WEIGHTS, LABEL

Z95 = 1.959963984540054
UNDEFINED = 'undefined: 0 joined successes'
_DTD = re.compile(r'<!\s*(DOCTYPE|ENTITY)', re.I)
_ENCODING = re.compile(r'^\s*<\?xml[^>]*?encoding\s*=\s*["\']([^"\']+)', re.I)


class InputError(ValueError):
    pass


def _ts(v):
    """Epoch seconds from a number, numeric string or ISO-8601 (naive = local time, like `experiment`)."""
    if isinstance(v, bool) or v is None:
        raise ValueError('bad time')
    if isinstance(v, (int, float)):
        t = float(v)
    else:
        try:
            t = float(v)
        except (TypeError, ValueError):
            t = datetime.datetime.fromisoformat(str(v).strip().replace('Z', '+00:00')).timestamp()
    if not math.isfinite(t):
        raise ValueError('bad time')
    return t


def _task(id_, passed, sid=None, start=None, end=None):
    t = dict(id=id_, passed=passed, session_id=sid if isinstance(sid, str) and sid else None, start=None, end=None)
    if start is not None and end is not None:
        try:
            t['start'], t['end'] = _ts(start), _ts(end)
        except ValueError:
            t['start'] = t['end'] = None
        if t['start'] is not None and t['end'] < t['start']:
            t['start'] = t['end'] = None
    return t


def parse_jsonl(text):
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except ValueError:
            raise InputError(f'line {n}: invalid JSON') from None
        if not isinstance(o, dict) or not isinstance(o.get('id'), str) or not isinstance(o.get('passed'), bool):
            raise InputError(f'line {n}: need {{"id": str, "passed": bool}}')
        if ('started_at' in o) != ('ended_at' in o):
            raise InputError(f'line {n}: started_at and ended_at go together')
        try:
            t = _task(o['id'], o['passed'], o.get('session_id'), o.get('started_at'), o.get('ended_at'))
            if 'started_at' in o and t['start'] is None:
                raise ValueError
        except ValueError:
            raise InputError(f'line {n}: bad started_at/ended_at') from None
        out.append(t)
    return out


def parse_junit(text):
    if _DTD.search(text):
        raise InputError('XML with a DOCTYPE or ENTITY declaration is rejected')
    enc = _ENCODING.match(text)
    if enc and enc.group(1).lower().replace('_', '-') not in ('utf-8', 'utf8', 'us-ascii', 'ascii'):
        raise InputError(f'XML encoding {enc.group(1)!r} is rejected (use UTF-8)')  # expat honours it; the DTD guard must see the bytes

    def refuse(*_):
        raise InputError('XML with a DOCTYPE or ENTITY declaration is rejected')

    data = text.encode('utf-8')
    guard = expat.ParserCreate()  # expat-level guard: sees the same bytes, with the same encoding handling, as ET
    guard.StartDoctypeDeclHandler = guard.EntityDeclHandler = refuse
    try:
        guard.Parse(data, True)
        root = ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError) as e:
        raise InputError(f'invalid XML: {e}') from None
    out = []
    for tc in root.iter('testcase'):
        kids = {c.tag for c in tc}
        if 'skipped' in kids:
            continue
        sid = next((p.get('value') for p in tc.iterfind('properties/property') if p.get('name') == 'hermes_session_id'), None)
        start = end = None
        try:
            if tc.get('timestamp') and tc.get('time'):
                start = _ts(tc.get('timestamp'))
                end = start + float(tc.get('time'))
        except ValueError:
            start = end = None
        name = tc.get('name') or ''
        out.append(_task(f"{tc.get('classname')}.{name}" if tc.get('classname') else name, not kids & {'failure', 'error'}, sid, start, end))
    return out


def parse_promptfoo(data):
    res = data.get('results') if isinstance(data, dict) else None
    items = res.get('results') if isinstance(res, dict) else res
    if not isinstance(items, list):
        raise InputError('promptfoo JSON: expected results.results[]')
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not isinstance(it.get('success'), bool):
            raise InputError(f'promptfoo result {i}: missing boolean "success"')
        tc = it.get('testCase') if isinstance(it.get('testCase'), dict) else {}
        sid = None
        for d in (it.get('metadata'), tc.get('metadata'), it.get('vars'), tc.get('vars')):
            if isinstance(d, dict) and isinstance(d.get('hermes_session_id'), str):
                sid = d['hermes_session_id']
                break
        id_ = it.get('id') or it.get('description') or tc.get('description') or f'test-{it.get("testIdx", i)}'
        out.append(_task(str(id_), it['success'], sid))
    return out


def parse_file(path, fmt='auto'):
    try:
        with open(path, encoding='utf-8-sig') as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f'{path}: unreadable ({type(e).__name__})') from None
    try:
        if fmt == 'auto':
            head = text.lstrip()[:1]
            data = None
            if head == '<':
                fmt = 'junit'
            else:
                try:
                    data = json.loads(text)
                except ValueError:
                    pass
                fmt = 'promptfoo' if isinstance(data, dict) and 'results' in data else 'jsonl'
        if fmt == 'junit':
            return parse_junit(text)
        if fmt == 'promptfoo':
            try:
                return parse_promptfoo(json.loads(text))
            except ValueError as e:
                if isinstance(e, InputError):
                    raise
                raise InputError('invalid JSON') from None
        return parse_jsonl(text)
    except InputError as e:
        raise InputError(f'{path}: {e}') from None


def load_tasks(paths, fmt='auto'):
    tasks, seen = [], set()
    for p in paths:
        for t in parse_file(p, fmt):
            if t['id'] in seen:
                raise InputError(f'duplicate task id {t["id"]!r}: ids must be unique within a result set')
            seen.add(t['id'])
            tasks.append(t)
    if not tasks:
        raise InputError('no tasks found in ' + ', '.join(map(str, paths)))
    return tasks


def _key(r):
    return (r['profile'], r['event_id'])


def subtree_rows(rows, meta, multipliers=None):
    """session -> [(row key, weighted units or None when usage is unknown)] of that session plus every delegated
    descendant (attrib._root logic, inverted). Only sessions with at least one ledger row below them appear."""
    own = defaultdict(list)
    for r in rows:
        if r['session_id']:
            own[r['session_id']].append((_key(r), attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)))
    tree = defaultdict(list)
    for sid, items in own.items():
        seen = set()
        while sid is not None and sid not in seen:
            seen.add(sid)
            tree[sid] += items
            sid = (meta.get(sid) or {}).get('parent')
    return tree


def _attach(t, items):
    """Cost of a task from its rows: unknown rows are never 0. No known row -> unjoined ('usage not reported')."""
    known = {k: w for k, w in items if w is not None}
    if not known:
        t['unjoined'] = 'usage not reported'
        return
    t.update(cost=sum(known.values()), rowweights=known, unknown_rows=len(items) - len(known))


def join(tasks, rows, meta, multipliers=None, window_profiles=None):
    """Copy of tasks with 'cost' (weighted units) or None plus 'unjoined' reason. Never assigns a cost it cannot tie.
    Session joins follow delegation across every profile; `window_profiles` only limits time-window joins."""
    tree = subtree_rows(rows, meta, multipliers)
    wrows = [(r['started_at'], _key(r), attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows
             if not window_profiles or r['profile'] in window_profiles]
    out = []
    for t in tasks:
        t = dict(t, cost=None, unjoined=None)
        if t['session_id']:
            if t['session_id'] in tree:
                _attach(t, tree[t['session_id']])
            else:
                t['unjoined'] = 'session has no ledger rows'
        elif t['start'] is not None:
            hit = [(k, w) for s, k, w in wrows if t['start'] <= s <= t['end']]
            if hit:
                _attach(t, hit)
            else:
                t['unjoined'] = 'no ledger calls in the time window'
        else:
            t['unjoined'] = 'no session id or time window'
        out.append(t)
    return out


def wilson(k, n):
    if n == 0:
        return None
    p, z2 = k / n, Z95 ** 2
    d = 1 + z2 / n
    c, h = (p + z2 / (2 * n)) / d, Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / d
    return [max(0.0, c - h), min(1.0, c + h)]


def _ratio(tasks):
    s = sum(t['passed'] for t in tasks)
    return sum(t['cost'] for t in tasks) / s if s else None


def _percentile(xs, q):
    xs = sorted(xs)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (pos - lo)


def _interval(stat, tasks, seed, resamples):
    """95% percentile bootstrap of stat(sample) over tasks; resamples where stat is undefined are skipped."""
    if len(tasks) < 2:
        return None, 0
    rng, vals = random.Random(seed), []
    for _ in range(resamples):
        v = stat([tasks[rng.randrange(len(tasks))] for _ in tasks])
        if v is not None:
            vals.append(v)
    return ([_percentile(vals, 0.025), _percentile(vals, 0.975)] if vals else None), resamples - len(vals)


def report(tasks, seed=0, resamples=2000):
    """tasks: output of join()."""
    joined = [t for t in tasks if t['cost'] is not None]
    passed = sum(t['passed'] for t in tasks)
    succ = sum(t['passed'] for t in joined)
    rw, uses = {}, defaultdict(int)  # each ledger row counts once in the total, however many tasks cover it
    for t in joined:
        rw.update(t.get('rowweights') or {})
        for k in t.get('rowweights') or ():
            uses[k] += 1
    total = sum(rw.values()) if rw else sum(t['cost'] for t in joined)
    overlap = sum(any(uses[k] > 1 for k in t.get('rowweights') or ()) for t in joined)
    cps = total / succ if succ else None
    # The bootstrap resamples tasks with their own costs; when tasks share calls those costs double count, so an interval
    # would not describe the deduplicated point estimate. Withhold it rather than print one that need not contain it.
    ci, skipped = (_interval(_ratio, joined, seed, resamples) if cps is not None and not overlap else (None, 0))
    return dict(label=LABEL, note='weighted proxy units, not money; association, not proof of cause',
                tasks=len(tasks), passed=passed, failed=len(tasks) - passed, unjoined=len(tasks) - len(joined),
                unjoined_tasks=[dict(id=t['id'], reason=t['unjoined']) for t in tasks if t['cost'] is None],
                joined=len(joined), joined_successes=succ, total_weighted=round(total, 2),
                partially_unknown=sum(bool(t.get('unknown_rows')) for t in joined), overlapping_tasks=overlap,
                mean_weighted_per_task=round(sum(t['cost'] for t in joined) / len(joined), 2) if joined else None,
                weighted_per_success=None if cps is None else round(cps, 2),
                weighted_per_success_text=UNDEFINED if cps is None else f'{cps:,.1f}',
                weighted_per_success_ci95=None if ci is None else [round(x, 2) for x in ci],
                bootstrap=dict(method='percentile', seed=seed, resamples=resamples, undefined_resamples=skipped),
                pass_rate=round(passed / len(tasks), 4) if tasks else None,
                pass_rate_wilson95=None if not tasks else [round(x, 4) for x in wilson(passed, len(tasks))])


def paired(base, cur, seed=0, resamples=2000):
    """Difference in weighted-per-success (current - baseline) over joined task ids present in both sets."""
    b = {t['id']: t for t in base if t['cost'] is not None}
    pairs = [(b[t['id']], t) for t in cur if t['cost'] is not None and t['id'] in b]
    bs, cs = _ratio([p[0] for p in pairs]), _ratio([p[1] for p in pairs])
    out = dict(note='association, not proof: tasks differ only by what you changed if you changed one thing',
               paired_tasks=len(pairs), baseline_weighted_per_success=None if bs is None else round(bs, 2),
               current_weighted_per_success=None if cs is None else round(cs, 2), difference=None, ci95=None)
    if bs is None or cs is None:
        out['difference_text'] = ('no paired tasks' if not pairs
                                  else UNDEFINED + ' in ' + ('baseline' if bs is None else 'current') + ' pairs')
        return out
    out['difference'] = round(cs - bs, 2)
    out['difference_text'] = f'{cs - bs:+,.1f}'
    out['overlapping_tasks'] = _overlap([p[0] for p in pairs]) + _overlap([p[1] for p in pairs])
    if out['overlapping_tasks']:  # per-task costs double count shared calls; see report()
        out['ci_note'] = 'no interval: tasks share calls'
        return out
    ci, skipped = _interval(lambda ps: _diff(ps), pairs, seed, resamples)
    out['ci95'] = None if ci is None else [round(x, 2) for x in ci]
    out['undefined_resamples'] = skipped
    return out


def _overlap(tasks):
    """Number of tasks that share at least one ledger row with another task in the same set."""
    uses = defaultdict(int)
    for t in tasks:
        for k in t.get('rowweights') or ():
            uses[k] += 1
    return sum(any(uses[k] > 1 for k in t.get('rowweights') or ()) for t in tasks)


def _diff(ps):
    b, c = _ratio([p[0] for p in ps]), _ratio([p[1] for p in ps])
    return None if b is None or c is None else c - b


def render(r, base=None):
    lines = [f"tokenscope outcomes: weighted proxy units, not money ({r['label']}); association, not proof",
             f"tasks {r['tasks']} (passed {r['passed']}, failed {r['failed']}, unjoined {r['unjoined']}); "
             f"pass rate {r['pass_rate']:.1%}, Wilson 95% {r['pass_rate_wilson95'][0]:.1%}-{r['pass_rate_wilson95'][1]:.1%}",
             f"joined tasks {r['joined']}: total {r['total_weighted']:,} weighted, mean per task "
             f"{'n/a' if r['mean_weighted_per_task'] is None else format(r['mean_weighted_per_task'], ',')}",
             f"weighted per verified success: {r['weighted_per_success_text']}" + (
                 f" (bootstrap 95% {r['weighted_per_success_ci95'][0]:,}-{r['weighted_per_success_ci95'][1]:,}, "
                 f"seed {r['bootstrap']['seed']}, {r['bootstrap']['resamples']} resamples)" if r['weighted_per_success_ci95']
                 else ' (no interval: tasks share calls)' if r['weighted_per_success'] is not None and r['overlapping_tasks']
                 else ' (no interval: fewer than 2 joined tasks or undefined)' if r['weighted_per_success'] is not None else '')]
    if r['partially_unknown'] or r['overlapping_tasks']:
        lines.append(f"{r['partially_unknown']} joined tasks include calls with unknown usage (left out); "
                     f"{r['overlapping_tasks']} tasks share calls with another task (each call counted once in the total)")
    lines += [f"unjoined: {u['id']} ({u['reason']})" for u in r['unjoined_tasks']]
    if base:
        ci = base['ci95']
        lines.append(f"vs baseline over {base['paired_tasks']} paired tasks: {base['difference_text']} weighted per success"
                     + (f' (bootstrap 95% {ci[0]:,}-{ci[1]:,})' if ci else f" ({base['ci_note']})" if base.get('ci_note')
                        else '') + '; ' + base['note'])
    return '\n'.join(lines)


def run(args):
    home = sources.hermes_home(args.home)
    try:
        tasks = load_tasks(args.results, args.format)
        base_tasks = load_tasks(args.baseline, args.format) if args.baseline else None
    except InputError as e:
        print(f'tokenscope outcomes: {e}', file=sys.stderr)
        return 3
    mult = sources.load_config(home).get('multipliers') or {}
    rows, meta = sources.load_requests(home), sources.load_sessions(home)  # all profiles: delegation crosses them
    cur = join(tasks, rows, meta, mult, args.profile)
    data = report(cur, args.seed, args.resamples)
    if base_tasks:
        data['baseline'] = paired(join(base_tasks, rows, meta, mult, args.profile), cur, args.seed, args.resamples)
    print(json.dumps(data, indent=2) if args.json else render(data, data.get('baseline')))
    return 0
