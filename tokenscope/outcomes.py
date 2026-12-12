"""`tokenscope outcomes`: join pass/fail results from an existing runner to weighted cost. Association, not proof;
weighted units are a proxy, not money."""

import datetime
import json
import math
import random
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

from . import attrib, sources
from .diagnose import DEFAULT_WEIGHTS, LABEL

Z95 = 1.959963984540054
UNDEFINED = 'undefined: 0 successes'
_DTD = re.compile(r'<!\s*(DOCTYPE|ENTITY)', re.I)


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
    try:
        root = ET.fromstring(text.encode('utf-8'))
    except ET.ParseError as e:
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
        out.append(_task(tc.get('name') or '', not kids & {'failure', 'error'}, sid, start, end))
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
        text = open(path, encoding='utf-8-sig').read()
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


def subtree_costs(rows, meta, weights=DEFAULT_WEIGHTS, multipliers=None):
    """session -> weighted units of that session plus every delegated descendant (attrib._root logic, inverted).
    Only sessions with at least one ledger row below them appear."""
    per = defaultdict(float)
    for r in rows:
        if r['session_id']:
            per[r['session_id']] += attrib._weighted_total(r, weights, multipliers, meta)
    tree = defaultdict(float)
    for sid, w in per.items():
        seen = set()
        while sid is not None and sid not in seen:
            seen.add(sid)
            tree[sid] += w
            sid = (meta.get(sid) or {}).get('parent')
    return tree


def join(tasks, rows, meta, multipliers=None):
    """Copy of tasks with 'cost' (weighted units) or None plus 'unjoined' reason. Never assigns a cost it cannot tie."""
    tree = subtree_costs(rows, meta, multipliers=multipliers)
    wrows = [(r['started_at'], attrib._weighted_total(r, DEFAULT_WEIGHTS, multipliers, meta)) for r in rows]
    out = []
    for t in tasks:
        t = dict(t, cost=None, unjoined=None)
        if t['session_id']:
            if t['session_id'] in tree:
                t['cost'] = tree[t['session_id']]
            else:
                t['unjoined'] = 'session has no ledger rows'
        elif t['start'] is not None:
            hit = [w for s, w in wrows if t['start'] <= s <= t['end']]
            if hit:
                t['cost'] = sum(hit)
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
    total, succ = sum(t['cost'] for t in joined), sum(t['passed'] for t in joined)
    cps = total / succ if succ else None
    ci, skipped = (_interval(_ratio, joined, seed, resamples) if cps is not None else (None, 0))
    return dict(label=LABEL, note='weighted proxy units, not money; association, not proof of cause',
                tasks=len(tasks), passed=passed, failed=len(tasks) - passed, unjoined=len(tasks) - len(joined),
                unjoined_tasks=[dict(id=t['id'], reason=t['unjoined']) for t in tasks if t['cost'] is None],
                joined=len(joined), joined_successes=succ, total_weighted=round(total, 2),
                mean_weighted_per_task=round(total / len(joined), 2) if joined else None,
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
        out['difference_text'] = UNDEFINED + ' in ' + ('baseline' if bs is None else 'current') + ' pairs'
        return out
    out['difference'] = round(cs - bs, 2)
    out['difference_text'] = f'{cs - bs:+,.1f}'
    ci, skipped = _interval(lambda ps: _diff(ps), pairs, seed, resamples)
    out['ci95'] = None if ci is None else [round(x, 2) for x in ci]
    out['undefined_resamples'] = skipped
    return out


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
                 else ' (no interval: fewer than 2 joined tasks or undefined)' if r['weighted_per_success'] is not None else '')]
    lines += [f"unjoined: {u['id']} ({u['reason']})" for u in r['unjoined_tasks']]
    if base:
        ci = base['ci95']
        lines.append(f"vs baseline over {base['paired_tasks']} paired tasks: {base['difference_text']} weighted per success"
                     + (f' (bootstrap 95% {ci[0]:,}-{ci[1]:,})' if ci else '') + '; ' + base['note'])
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
    rows, meta = sources.load_requests(home, args.profile), sources.load_sessions(home)
    cur = join(tasks, rows, meta, mult)
    data = report(cur, args.seed, args.resamples)
    if base_tasks:
        data['baseline'] = paired(join(base_tasks, rows, meta, mult), cur, args.seed, args.resamples)
    print(json.dumps(data, indent=2) if args.json else render(data, data.get('baseline')))
    return 0
