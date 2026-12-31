"""`tokenscope profile`: a profiler-style report of where an agent's context went. Read-only, local, no model calls.

build() is pure (rows, session meta and tool results in, a plain dict out) so other sources can pass extra tool
results later; render*() print it; run() is the CLI wrapper. Unknown is not zero: a call without reported usage is
counted, never summed. Weighted units are a proxy, not billing. Tool-result sizes are estimates (chars/4)."""

import bisect
import json
import math
import sys
import time
from collections import defaultdict

from . import anomalies, attrib, breakdown, measure, sources, summary
from .diagnose import DEFAULT_WEIGHTS, LABEL, tokens_known, usage_known
from .measure import model_of, plural, separate_sessions

SCHEMA = 'tokenscope.profile.v1'
REBUILD_MIN = breakdown.REBUILD_MIN  # cache-write tokens that count as a rebuild
IDLE_S = 300  # a rebuild after a longer gap than this is an idle (cache-expiry) rebuild, as in attrib.waste_report
ANOMALY_MIN_PEERS = 7  # anomalies' default min_baseline
ANOMALY_THRESHOLD = 3.5  # anomalies' default threshold
OUTCOME_HINT = 'no outcomes recorded: start with `tokenscope outcome run --id ID -- pytest`'
NO_RESULTS = ('no tool results found (they come from Hermes state.db, Claude Code transcripts, or Codex and OpenCode files); '
              'usage sections above are unaffected')
CLAUDE_AGENT = 'agent:claude-code'
BAR_FULL, BAR_EMPTY = '▓', '░'
_ASCII = str.maketrans({BAR_FULL: '#', BAR_EMPTY: '.', **dict(zip(breakdown.BARS, breakdown.ASCII_BARS))})
SPARK_WIDTH = 60
TIMELINE_ROWS = 40


def _pct(part, whole):
    return round(100 * part / whole, 1) if whole else None


def usage_split(rows, left_out=0):
    """Token split over calls with known usage; the rest are counted. A known call whose cache fields are NULL, or
    larger than its prompt, is kept out of the cache split (its input goes to the separate 'cache_unreported' part) so unknown cache is never read as
    0; it is counted in cache_unreported_calls. No attempt at all -> empty_window (zeros, not unknown); attempts
    without an answer (`left_out`) are not "no calls"."""
    t = dict(cache_read=0, cache_write=0, uncached=0, cache_unreported=0, output=0)
    unknown = unreported = 0
    for r in rows:
        if not tokens_known(r):
            unknown += 1
            continue
        read, write = r['cached_input_tokens'], r['cache_write_tokens']
        t['output'] += r['output_tokens']
        if not usage_known(r):  # a cache counter is missing, or the parts exceed the prompt: no split either way
            unreported += 1
            t['cache_unreported'] += r['input_tokens']
            continue
        t['cache_read'] += read
        t['cache_write'] += write
        t['uncached'] += r['input_tokens'] - read - write
    total, split = sum(t.values()), t['cache_read'] + t['cache_write'] + t['uncached']
    known, empty = len(rows) - unknown, not rows and not left_out
    said = dict.fromkeys(t, known)  # calls that reported each part
    said.update(dict.fromkeys(('cache_read', 'cache_write', 'uncached'), known - unreported))
    return dict(known_calls=known, unknown_usage_calls=unknown, cache_unreported_calls=unreported, empty_window=empty,
                input_tokens=split + t['cache_unreported'] if known else 0 if empty else None,
                output_tokens=t['output'] if known else 0 if empty else None,
                parts={k: dict(tokens=v if said[k] else 0 if empty else None, share_pct=_pct(v, total) if said[k] else None)
                       for k, v in t.items()},
                cache_read_share_of_input_pct=_pct(t['cache_read'], split))


def _calls(rows):
    return sorted((r for r in rows if r['kind'] == 'main'), key=lambda r: (r['started_at'] or 0, r['ended_at'] or 0))


def read_unknown(c):
    """A large cache write that did not report what it read: it may be a rebuild or not."""
    return c['cache_write_tokens'] is not None and c['cache_write_tokens'] >= REBUILD_MIN and c['cached_input_tokens'] is None


def _rebuilds(calls):
    """[(call index, gap seconds or None, idle)] for each call after the first that wrote >= REBUILD_MIN cache tokens
    and did not mostly read them (an incremental append that reads more than it writes is not a rebuild). A call that did
    not report what it read is not in the list: it may be either (_rebuild_counts)."""
    out = []
    for i in range(1, len(calls)):
        a, b = calls[i - 1], calls[i]
        write, read = b['cache_write_tokens'], b['cached_input_tokens']
        if write is not None and write >= REBUILD_MIN and read is not None and read < write:
            gap = b['started_at'] - a['ended_at'] if a['ended_at'] and b['started_at'] else None
            out.append((i, gap, gap is not None and gap > IDLE_S))
    return out


def _waste(rows, results):
    """attrib.waste_report over rows already reduced to answered calls: what was left out is counted once, at the top."""
    return {k: v for k, v in attrib.waste_report(rows, results).items()
            if k not in ('failed_calls_left_out', 'other_attempts_left_out')}


def _rebuild_counts(main, rb, silent):
    """(rebuilds, idle rebuilds, later calls that may be one more) of one session's main calls; the first two are None when
    no later call reported enough to tell."""
    hit = {i: idle for i, _, idle in rb}
    dark = lambda c: measure.cache_write(c, silent) is None or read_unknown(c)
    said = [None if dark(c) else i in hit for i, c in enumerate(main) if i]
    return (measure.tally(said)[0], measure.tally(None if f is None else hit.get(i, False) for i, f in enumerate(said, 1))[0],
            said.count(None))


def _sessions(rows, meta, mult):
    by, silent = defaultdict(list), measure.silent_writers(rows)
    for r in rows:
        if r['session_id']:
            by[r['session_id']].append(r)
    out = []
    for sid, rs in by.items():
        calls, ends = _calls(rs), measure.add(attrib.weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta) for r in rs)
        ws = [w for w in (attrib.weighted_or_none(r, DEFAULT_WEIGHTS, mult, meta) for r in rs) if w is not None]
        peaks = [r['input_tokens'] for r in calls if r['input_tokens'] is not None]
        rebuilds, idle, dark = _rebuild_counts(calls, _rebuilds(calls), silent)
        out.append(dict(session=sources.sid8(sid), profile=rs[0]['profile'], calls=len(rs),
                        weighted=round(sum(ws)) if ws else None, unknown_usage_calls=len(rs) - len(ws),
                        peak_prompt_tokens=max(peaks, default=None),
                        cache_rebuilds=rebuilds, rebuild_unknown_calls=dark,  # above 0: the rebuild counts are lower bounds
                        cache_write_unknown_calls=sum(measure.cache_write(c, silent) is None for c in calls),
                        idle_rebuilds=idle, weighted_bounds=measure.public(ends), _w=sum(ws) if ws else None, _ends=ends))
    return out


def _flag(sessions, loose=None, whole=True):
    """Reason flags per session. 'anomalous' reuses anomalies.score (modified z on log1p, threshold/min-peers as in
    `tokenscope anomalies`) against the OTHER sessions of this window, for the heaviest 50 only (cheap). `loose`: the calls
    without a session id (anomalies.loose_calls); the flag must hold wherever they belong. `whole`: every ledger was read;
    otherwise sessions are missing from the comparison and none is called anomalous."""
    # every session is in every baseline, as what it can be whatever its calls did not report
    ends = {(s['profile'], s['session']): s['_ends'] for s in sessions}
    weights = {s['session']: s['_w'] for s in sessions if s['_w'] is not None}
    heavy = sorted(weights, key=weights.get, reverse=True)[:50]
    for s in sessions:
        s['flags'] = []
        if (s['peak_prompt_tokens'] or 0) > summary.SOON:
            s['flags'].append(f'context > {summary.SOON // 1000}K')
        if s['idle_rebuilds']:
            s['flags'].append(f"{s['idle_rebuilds']} idle rebuild{'s' * (s['idle_rebuilds'] > 1)}")
        if s['session'] in heavy:
            own = (s['profile'], s['session'])
            peers = [(k[0], v) for k, v in ends.items() if k != own]
            if whole and len(peers) >= ANOMALY_MIN_PEERS:
                log = lambda v: tuple(map(math.log1p, v))
                zs = [anomalies.score(log(ends[own]), [log(v) for v in base])[1] for base in anomalies.with_loose(peers, loose, 'weighted')]
                if all(z is not None and z >= ANOMALY_THRESHOLD for z in zs):
                    s['flags'].append('anomalous vs other sessions')
    return sessions


def _outcome_block(report, note):
    if report is None:
        return dict(available=False, hint=note or OUTCOME_HINT)
    keys = ('tasks', 'passed', 'failed', 'joined', 'joined_successes', 'unjoined', 'unknown_usage', 'total_weighted',
            'weighted_per_success', 'weighted_per_success_text', 'weighted_per_success_ci95', 'overlapping_tasks',
            'small_sample', 'min_reliable_n', 'pass_rate')
    return dict(available=True, **{k: report[k] for k in keys})


def build(rows, meta, results, outcomes=None, *, days=7, session=None, multipliers=None, top=5, outcome_note=None, lost=()):
    """Pure. rows: ledger rows (sources.load_attempts shape, 'profile' set); unanswered ones are counted and left out,
    except by the outcome join the caller made. meta: sources.load_sessions; results:
    list of tool-result dicts (sources.load_tool_results shape; extend with other sources by concatenating);
    outcomes: an outcomes.report() dict or None. session: raw session id for the per-call timeline. The two modes share
    the schema id but differ in shape (session mode has no 'outcomes'/'consumers'): consumers branch on 'mode'."""
    days = int(days) if float(days).is_integer() else days
    if session is not None:
        return _build_session(rows, meta, results, session, days, multipliers, top)
    mult = multipliers or {}
    rows, failed, other = sources.split_answered(rows)
    rows, results = separate_sessions(rows, results)
    sess = _flag(_sessions(rows, meta, mult), anomalies.loose_calls(rows, mult, meta), not lost)
    flagged = sorted((s for s in sess if s['flags']), key=lambda s: -s['_ends'][0])
    # a session with unreported calls and no flag was not cleared, it could not be judged
    n_flagged, flag_unknown = measure.tally(True if s['flags'] else None if s['unknown_usage_calls'] or lost else False for s in sess)
    tools = attrib.tools_report(results, top)
    waste = _waste(rows, results)
    by_model = defaultdict(float)
    for r in rows:
        if usage_known(r):
            by_model[model_of(r, meta) or 'unknown'] += attrib.weighted_or_none(
                r, DEFAULT_WEIGHTS, mult, meta)
    ws = [w for w in (attrib.weighted_or_none(r, DEFAULT_WEIGHTS, mult, meta) for r in rows) if w is not None]
    span = measure.add(attrib.weighted_bounds(r, DEFAULT_WEIGHTS, mult, meta) for r in rows)
    clean = lambda s: {k: v for k, v in s.items() if not k.startswith('_')}
    return dict(schema=SCHEMA, mode='aggregate', label=LABEL, window_days=days, calls=len(rows), sessions=len(sess),
                failed_calls_left_out=failed, other_attempts_left_out=other,
                profiles=sorted({r['profile'] for r in rows}),
                weighted=round(sum(ws)) if ws else None if rows or failed or other else 0,
                weighted_bounds=measure.public((span[0], measure.UNBOUNDED) if lost else span),
                usage=usage_split(rows, failed + other),
                consumers=dict(available=bool(results), **tools),
                waste=waste, inefficient_sessions=[clean(s) for s in flagged[:top]], flagged_sessions=n_flagged,
                flagged_sessions_unknown=flag_unknown,
                outcomes=_outcome_block(outcomes, outcome_note),
                first_fix=_first_fix(waste, summary._shares(by_model, 3), len(ws) == len(rows) and not lost))


def _first_fix(waste, by_model=(), whole=True):
    return summary.first_action(dict(waste=waste['findings'], waste_unknown_calls=waste['unknown_cache_write_calls'], by_model=by_model,
                                     share_basis='total' if whole else 'known usage'))


def _group_tokens(results):
    g = defaultdict(lambda: [0, 0])
    for r in results:
        g[attrib.tool_group(r['tool'])][0] += 1
        g[attrib.tool_group(r['tool'])][1] += r['chars'] // 4
    return [dict(tool=k, calls=c, est_tokens=t) for k, (c, t) in sorted(g.items(), key=lambda kv: -kv[1][1])]


def _build_session(rows, meta, results, session, days, multipliers, top):
    mine, failed, other = sources.split_answered(r for r in rows if r['session_id'] == session)
    res = sorted((r for r in results if r['session'] == session), key=lambda r: r['ts'] or 0)
    calls = sorted(mine, key=lambda r: (r['started_at'] or 0, r['ended_at'] or 0))
    main, silent = _calls(mine), measure.silent_writers(rows)
    found = _rebuilds(main)
    rebuilt = {id(main[i]): (gap, idle) for i, gap, idle in found}
    rebuilds, idle_rebuilds, dark = _rebuild_counts(main, found, silent)
    starts = [c['started_at'] or 0 for c in calls]
    slots = defaultdict(list)  # tool results land on the next call (they sit in its prompt); None = after the last call
    for r in res:
        k = bisect.bisect_right(starts, r['ts'] or 0)
        slots[k if k < len(calls) else None].append(r)
    t0 = starts[0] if starts else 0
    timeline = []
    for i, c in enumerate(calls):
        known = usage_known(c)
        gap, idle = rebuilt.get(id(c), (None, False))
        timeline.append(dict(
            index=i + 1, offset_s=round(starts[i] - t0), kind=c['kind'], usage_known=known,
            prompt_tokens=c['input_tokens'] if known else None, cache_read=c['cached_input_tokens'] if known else None,
            cache_write=c['cache_write_tokens'] if known else None, output_tokens=c['output_tokens'] if known else None,
            rebuild=None if id(c) not in rebuilt else ('idle' if idle else 'busy'), gap_s=None if gap is None else round(gap),
            tools=_group_tokens(slots.get(i, []))))
    ws = [w for w in (attrib.weighted_or_none(r, DEFAULT_WEIGHTS, multipliers, meta) for r in calls) if w is not None]
    peaks = [t['prompt_tokens'] for t in timeline if t['prompt_tokens'] is not None]
    waste = _waste(mine, [dict(r) for r in res])
    return dict(schema=SCHEMA, mode='session', label=LABEL, window_days=days, session=sources.sid8(session),
                profile=mine[0]['profile'] if mine else None, usage=usage_split(mine),
                failed_calls_left_out=failed, other_attempts_left_out=other,
                totals=dict(calls=len(calls), weighted=round(sum(ws)) if ws else None,
                            weighted_bounds=measure.public(measure.add(attrib.weighted_bounds(r, DEFAULT_WEIGHTS, multipliers, meta) for r in calls)),
                            unknown_usage_calls=len(calls) - len(ws), peak_prompt_tokens=max(peaks, default=None),
                            cache_rebuilds=rebuilds, idle_rebuilds=idle_rebuilds, rebuild_unknown_calls=dark,
                            cache_write_unknown_calls=sum(measure.cache_write(c, silent) is None for c in main),
                            tool_results=len(res), tool_result_tokens=sum(r['chars'] // 4 for r in res)),
                prompt_sparkline=_sparkline([t['prompt_tokens'] for t in timeline]),
                timeline=timeline, after_last_call=_group_tokens(slots.get(None, [])), waste=waste,
                first_fix=_first_fix(waste))


def _sparkline(values):
    if len(values) > SPARK_WIDTH:  # bucket maxima; None stays blank only when the whole bucket is unknown
        step = len(values) / SPARK_WIDTH
        chunks = [[v for v in values[int(i * step):int((i + 1) * step)] if v is not None] for i in range(SPARK_WIDTH)]
        values = [max(c) if c else None for c in chunks]
    return breakdown.sparkline(values)


# ---- text ----

def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _weighed(d):
    """Weighted units: one number only when the interval is one (it is rounded outwards)."""
    lo, hi = d['weighted_bounds']
    exact = d['weighted'] is not None and hi is not None and hi - lo <= 1
    return _n(d['weighted']) if exact else measure.span_text((lo, hi))


def fit(text):
    """Make text printable on this stdout: block bars degrade to ASCII, anything else unencodable becomes '?'."""
    enc = getattr(sys.stdout, 'encoding', None) or 'ascii'
    try:
        text.encode(enc)
        return text
    except (UnicodeEncodeError, LookupError):
        if enc == 'ascii' or not _known_codec(enc):
            enc = 'ascii'
        return text.translate(_ASCII).encode(enc, 'replace').decode(enc)


def _known_codec(name):
    try:
        ''.encode(name)
        return True
    except LookupError:
        return False


def _bar(pct, width=20):
    full = round(width * (pct or 0) / 100)
    return BAR_FULL * full + BAR_EMPTY * (width - full)


def _finding_lines(waste):
    findings = waste['findings']
    names = (('repeated_file_reads', 'REPEATED FILE READS', 'files re-read; extra-read tokens'),
             ('results_over', 'EXPENSIVE TOOL OUTPUTS', 'results over 20K tokens; tokens'),
             ('idle_gap_cache_rebuilds', 'IDLE CACHE REBUILDS', 'rebuilds after idle >5min; cache-write tokens'))
    lines = []
    for key, title, what in names:
        f = next((f for f in findings if f['kind'].startswith(key)), None)
        unread = not key.startswith('idle') and (waste.get('tool_output') or {}).get('not_checked')
        if f is None and unread:
            lines.append(f"{title}: {'not checked' if waste['tool_output']['status'] == 'not_checked' else 'none found in what was read'}"
                         f" (tool output of {', '.join(p.removeprefix('agent:') for p in unread)} not read)")
            continue
        if f is None:
            blind = key.startswith('idle') and waste['unknown_cache_write_calls']
            lines.append(f"{title}: {'unknown' if blind and waste['idle_gap_rebuilds'] is None else 'none found'}"
                         + (f" ({blind:,} calls did not report cache writes)" if blind else ''))
            continue
        lines.append(f"{title}: {f['count']:,} ({what} {attrib.least(f, 'tokens')}); worst {f['worst']}")
        lines.append(f"  fix: {f['fix']}")
    heur = next((f for f in findings if f['kind'].startswith('unreferenced')), None)
    if heur:
        lines.append(f"  heuristic: {heur['count']:,} large results ({heur['tokens']:,} tokens) never referenced later; {heur['fix']}")
    return lines


def render(d):
    u = d['usage']
    left = sources.left_out_text(d['failed_calls_left_out'], d['other_attempts_left_out'])
    if not d['calls']:
        if d['failed_calls_left_out'] or d['other_attempts_left_out']:
            return fit(f"tokenscope profile: no answered calls in the last {d['window_days']:g}d ({left})")
        return fit(f"tokenscope profile: no calls in the last {d['window_days']:g}d (try a longer --days)")
    head = [f"tokenscope profile: last {d['window_days']:g}d, {plural(d['calls'], 'call')}, {plural(d['sessions'], 'session')}, "
            f"profiles {', '.join(d['profiles']) or 'none'}",
            f"weighted units: {d['label']}; total {_weighed(d)}"
            + (f" ({plural(u['unknown_usage_calls'], 'call')} with unknown usage left out)" if u['unknown_usage_calls'] else ''), left, '']
    where = [f"WHERE THE CONTEXT WENT (tokens: input {_n(u['input_tokens'])} + output {_n(u['output_tokens'])}; "
             f"cache reads = {'unknown' if u['cache_read_share_of_input_pct'] is None else str(u['cache_read_share_of_input_pct']) + '%'} of input)"]
    for key, label in (('cache_read', 'cache reads  (re-read history)'), ('cache_write', 'cache writes (rebuilt/new context)'),
                       ('uncached', 'uncached input'), ('cache_unreported', 'input, cache not reported'), ('output', 'output')):
        p = u['parts'][key]
        if key == 'cache_unreported' and not u['cache_unreported_calls']:
            continue
        where.append(f"  {label:<34} {_bar(p['share_pct'])} {'unknown' if p['share_pct'] is None else format(p['share_pct'], '5.1f') + '%'} "
                     f"{_n(p['tokens']):>14}")
    if u['unknown_usage_calls'] or u['cache_unreported_calls']:
        where.append(f"  unknown usage: {plural(u['unknown_usage_calls'], 'call')} counted, not summed"
                     + (f"; {u['cache_unreported_calls']:,} known calls report no cache fields (input shown apart, no cache share)" if u['cache_unreported_calls'] else ''))
    c = d['consumers']
    cons = ['', 'TOP CONTEXT CONSUMERS (est. re-read tokens = result tokens x later turns; chars/4)']
    if not c['available']:
        cons.append('  ' + NO_RESULTS)
    else:
        cons += [f"  {t['tool']:<24} calls {t['calls']:>5,}  result~{z['result_tokens']:>11}  reread~{z['reread_tokens']:>13}  "
                 f"largest~{z['max_result_tokens']}{attrib.images_text(t)}" for t in c['tools'] for z in [attrib.tool_sizes(t)]]
        cons.append(f"  upper bound for {c['tool_results'] - c['bounded_results']:,} of {c['tool_results']:,} results "
                    '(no compression boundary found after them)')
    flagged, blind = _n(d['flagged_sessions']), d['flagged_sessions_unknown']
    sess = ['', f"INEFFICIENT SESSIONS ({flagged} flagged; by weighted units, proxy)"
            + (f"; {blind:,} could not be judged" if blind else '')]
    sess += [f"  {s['session']} {s['profile']:<10} calls {s['calls']:>4}  peak {_n(s['peak_prompt_tokens']):>8}  "
             f"weighted {_weighed(s):>11}  rebuilds {measure.figure(s['cache_rebuilds'], s['rebuild_unknown_calls'])}  {', '.join(s['flags'])}"
             for s in d['inefficient_sessions']] or ['  none flagged']
    o = d['outcomes']
    out = ['', 'EFFICIENCY VS OUTCOMES']
    if not o['available']:
        out.append('  ' + o['hint'])
    else:
        ci = o['weighted_per_success_ci95']
        out.append(f"  weighted units per verified success: {o['weighted_per_success_text']} (n={o['joined']} joined tasks of "
                   f"{o['tasks']}, {o['joined_successes']} passed"
                   + (f", approx. 95% interval {ci[0]:,.0f}-{ci[1]:,.0f}" if ci else '; no interval') + ')')
        if o['unknown_usage'] or o['overlapping_tasks']:
            out.append(f"  {o['unknown_usage']:,} joined tasks with unknown usage; {o['overlapping_tasks']:,} overlapping (hub/child)")
        if o['small_sample']:
            out.append(f"  small sample: fewer than {o['min_reliable_n']} joined tasks; read as indicative")
    lines = head + where + cons + [''] + _finding_lines(d['waste']) + sess + out + ['', 'FIRST FIX: ' + d['first_fix']]
    return fit('\n'.join(lines))


def _off(s):
    h, rem = divmod(int(s), 3600)
    return f'+{h}:{rem // 60:02d}:{rem % 60:02d}' if h else f'+{rem // 60}:{rem % 60:02d}'


def _tools_text(tools):
    return '; '.join(f"{t['tool']}~{t['est_tokens']:,}" + (f" x{t['calls']}" if t['calls'] > 1 else '') for t in tools[:2]) + (
        f' +{len(tools) - 2}' if len(tools) > 2 else '')


def render_session(d):
    t = d['totals']
    lines = [f"tokenscope profile --session {d['session']} ({d['profile']}): {t['calls']:,} calls, weighted "
             f"{_weighed(t)} ({d['label']})" + (f", {t['unknown_usage_calls']:,} with unknown usage left out" if t['unknown_usage_calls'] else ''),
             f"peak prompt {_n(t['peak_prompt_tokens'])}; cache rebuilds {measure.figure(t['cache_rebuilds'], t['rebuild_unknown_calls'])} (idle {measure.figure(t['idle_rebuilds'], t['rebuild_unknown_calls'])}); "
             f"tool results {t['tool_results']:,} (~{t['tool_result_tokens']:,} tokens, est. chars/4)",
             sources.left_out_text(d['failed_calls_left_out'], d['other_attempts_left_out']),
             f"prompt growth: {d['prompt_sparkline']}", '',
             f"{'#':>4} {'offset':>8} {'prompt':>9} {'cache rd':>9} {'cache wr':>9} {'out':>6}  tool results before this call (est. tokens) / flags"]
    tl = d['timeline']
    keep = {i for i, x in enumerate(tl) if x['rebuild'] or x['tools'] or not x['usage_known']} if len(tl) > TIMELINE_ROWS else set(range(len(tl)))
    if len(keep) > TIMELINE_ROWS:  # still too many: flagged calls and the largest tool bursts, plus both ends
        keep = {i for i in keep if tl[i]['rebuild'] or not tl[i]['usage_known']} | set(sorted(
            keep, key=lambda i: -sum(x['est_tokens'] for x in tl[i]['tools']))[:TIMELINE_ROWS // 2])
    keep |= set(range(min(3, len(tl)))) | set(range(max(len(tl) - 3, 0), len(tl)))
    prev = -1
    for i in sorted(keep):
        if i != prev + 1:
            lines.append(f'     ... {i - prev - 1} calls omitted (use --json for all)')
        x = tl[i]
        flag = '' if not x['rebuild'] else ('  REBUILD after idle ' + _off(x['gap_s'])[1:] if x['rebuild'] == 'idle' else '  rebuild')
        lines.append(f"{x['index']:>4} {_off(x['offset_s']):>8} {_n(x['prompt_tokens']):>9} {_n(x['cache_read']):>9} "
                     f"{_n(x['cache_write']):>9} {_n(x['output_tokens']):>6}  {_tools_text(x['tools'])}{flag}")
        prev = i
    if prev != len(tl) - 1:
        lines.append(f'     ... {len(tl) - 1 - prev} calls omitted')
    if d['after_last_call']:
        lines.append('     after last call: ' + _tools_text(d['after_last_call']))
    lines += ['', 'FINDINGS IN THIS SESSION'] + _finding_lines(d['waste']) + ['', 'FIRST FIX: ' + d['first_fix']]
    return fit('\n'.join(x.rstrip() for x in lines))


# ---- CLI ----

def collect_results(home, only, since, source='hermes', claude_dir=None):
    """Tool results (sources.load_tool_results shape) from --source; Claude Code and ingested agents are read at report
    time, never stored (``sources.load_outputs``, which also says what was read)."""
    return sources.load_outputs(home, only, since, source=source, claude_dir=claude_dir)[0]


def resolve_session(rows, arg):
    """Raw session id whose id, or 8-char hash (prefix), is `arg`; (id, None) or (None, reason)."""
    ids = {r['session_id'] for r in rows if r['session_id']}
    a = arg.lower()
    hits = sorted(s for s in ids if s == arg or sources.sid8(s).startswith(a))
    if len(hits) == 1:
        owners = sorted({str(r.get('profile')) for r in rows if r['session_id'] == hits[0]})
        if len(owners) > 1:
            return None, f'session {arg!r} exists in {len(owners)} profiles ({", ".join(owners)}); add --profile'
        return hits[0], None
    return None, (f'session {arg!r} not found in this window (try a longer --days)' if not hits
                  else f'session {arg!r} is ambiguous ({len(hits)} matches); give more characters')


# the only ledger columns profile (and the outcome join it feeds) read: loading just these keeps ~10 of 21 fields per call
COLUMNS = ('event_id', 'kind', 'outcome', 'session_id', 'provider', 'model', 'started_at', 'ended_at', 'input_tokens', 'output_tokens',
           'cached_input_tokens', 'cache_write_tokens')


def _load_outcomes(home, args):
    """(tasks or None, why there are none)"""
    from . import outcomes

    try:
        tasks, stats = (outcomes.load_tasks(args.results), {}) if args.results else outcomes.load_store(home, args.days)
    except outcomes.NoOutcomes as e:
        return None, e.damaged and f'outcomes unavailable: {e.damaged}'
    except outcomes.InputError as e:
        return None, f'outcomes unavailable: {e}'
    lost = sources.unreadable(home)  # any of its calls may be a task's, whichever profiles were asked for
    why = stats.get('damaged') or lost and f"the ledger of {', '.join(lost)} could not be read"
    return (None, f'outcomes unavailable: {why}') if why else (tasks, None)


def _deleted(home):
    from . import outcomes

    return outcomes.Deleted.load(home)


def _outcome_report(tasks, rows, meta, mult, only, deleted=None):
    """A task costs all its calls, from before the window and other profiles too; `only` chooses which tasks are reported."""
    from . import outcomes

    joined = outcomes.join(tasks, rows, meta, mult, deleted=deleted)
    return outcomes.report([t for t in joined if not only or outcomes._dominant(t, 1) in (*only, 'mixed', 'unknown', outcomes.UNDECIDED)])


def run(args):
    home = sources.hermes_home(args.home)
    source, claude_dir = getattr(args, 'source', 'all'), getattr(args, 'claude_dir', None)
    if source == 'claude-code' and args.profile and CLAUDE_AGENT not in args.profile:
        print(f'tokenscope profile: --source claude-code reports {CLAUDE_AGENT} only; drop --profile or use --source all.',
              file=sys.stderr)
        return 2
    only = [CLAUDE_AGENT] if source == 'claude-code' else args.profile  # usage and tool results describe one source
    if not any((d / 'tokenscope' / 'ledger.sqlite3').is_file() for _, d in sources.profile_dirs(home, only)):
        why = (f'no Claude Code ledger under {home} yet. Run `tokenscope ingest claude-code` first, or pass --home <hermes home>.'
               if source == 'claude-code' else sources.no_ledger(home, only))
        print(f'tokenscope profile: {why}', file=sys.stderr)
        return 3
    since = time.time() - args.days * 86400
    cfg = sources.load_config(home)
    mult = {**(cfg.get('multipliers') or {}), **(args.multipliers or {})}
    tasks, note = (None, None) if args.session else _load_outcomes(home, args)
    every = sources.load_attempts(home, None if tasks else only, None if tasks else since, columns=COLUMNS)  # one read serves both
    meta = sources.load_sessions(home, rows=None if args.session else every)
    rows = [r for r in every if r['started_at'] >= since and (not only or r['profile'] in only)]
    results, read = sources.load_outputs(home, only, since, source=source, claude_dir=claude_dir)
    session, lost = None, sources.unreadable(home, only)
    if args.session:
        session, why = resolve_session(rows, args.session)
        if why:
            print(f'tokenscope profile: {why}', file=sys.stderr)
            return 2
        # the session may straddle the window edge: its own rows and results are loaded without the cutoff
        owner = next(r['profile'] for r in rows if r['session_id'] == session)
        rows = sources.load_attempts(home, only, None, columns=COLUMNS)
        results, read = sources.load_outputs(home, only, None, source=source, claude_dir=claude_dir)
        # before the window another profile may have used the id. Results can be in the state.db of the session that delegated this one
        others = {r['profile'] for r in rows if r['session_id'] == session} - {owner}
        rows = [r for r in rows if r['profile'] not in others]
        results = [r for r in results if r['session'] != session or r.get('profile') not in others]
        d = build(rows, meta, results, days=args.days, session=session, multipliers=mult, top=args.top)
        rows = [r for r in rows if r['session_id'] == session]
    else:
        report = _outcome_report(tasks, every, meta, mult, only, _deleted(home)) if tasks else None
        d = build(rows, meta, results, report, days=args.days, multipliers=mult, top=args.top, outcome_note=note, lost=lost)
    cov = d['waste']['tool_output'] = sources.output_coverage(rows, read)
    if cov['not_checked'] and d['first_fix'].startswith('no waste finding'):
        d['first_fix'] = summary.NOT_ALL_CHECKED
    if lost:
        d = dict(d, unreadable_ledgers=lost)
        print(f"tokenscope profile: the ledger of {', '.join(lost)} could not be read; totals are lower bounds", file=sys.stderr)
    from . import health

    d, text = health.stamp(d, render_session(d) if session else render(d), home, only, None if session else since)
    print(json.dumps(d, indent=2) if args.json else text)
    return 0
