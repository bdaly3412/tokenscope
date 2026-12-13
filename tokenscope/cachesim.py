"""`tokenscope cache-sim`: how much recorded traffic is redundant, what a semantic cache would have saved, and what its wrong
hits would have cost. A SIMULATION in weighted proxy units, not money; no cache is built or consulted and nothing here calls
a model. Message text (state.db) is compared in-process only and never leaves it: output holds counts, units and percentages.

A turn is one user message plus everything until the next user message of the same session; its cost is the weighted units
of the ledger rows of that session started inside the turn. A turn hits when an earlier eligible turn with the same profile
and model, inside the TTL, has identical normalized text (exact) or a word 3-shingle Jaccard >= the threshold (near). A hit
whose recorded final answer differs materially from the matched turn's answer is a likely wrong hit: it saves nothing and
costs a re-ask. Claude Code transcripts are not read (v1)."""

import json
import math
import re
import sqlite3
import sys
import time
import unicodedata
from bisect import bisect_left
from collections import defaultdict, deque

from . import sources
from .counterfactual import InputError, _p, price_factor, units
from .diagnose import usage_known

SCHEMA = 'tokenscope.cachesim.v1'
LABEL = ('SIMULATION: no cache was built or consulted; weighted proxy units, not money; '
         'wrong hits are estimated by a text-divergence proxy')
MAX_CHARS = 20_000
MAX_THRESHOLDS = 20
# Words that make an answer depend on when it is asked or on changing state. Matched on whole words, after normalising.
MUTABLE_WORDS = ('today', 'tonight', 'now', 'currently', 'current', 'latest', 'newest', 'recent', 'recently', 'yesterday',
                 'tomorrow', 'this week', 'this month', 'this year', 'this morning', 'status')
MUTABLE = re.compile(r'\b(?:' + '|'.join(w.replace(' ', r'\s+') for w in MUTABLE_WORDS) + r')\b')
REASONS = ('followup', 'tool_dependent', 'mutable', 'empty_text', 'unknown_cost')
CAVEATS = (
    'answer divergence is a proxy: near-identical text can still need a different answer, and different wording can be equivalent',
    'follow-ups are excluded by default and are where most agent traffic is: the cacheable share is a lower bound of redundancy, not of savings',
    'the TTL, keying by profile and model, and the mutable-word list are assumptions; a turn with no usable answer text counts as divergent',
    'cost is the weighted units of ledger rows joined to the turn by session and time; a turn with none, or only unknown usage, has unknown cost and is never priced 0',
)


def normalize(text):
    text = text if isinstance(text, str) else ''
    return ' '.join(unicodedata.normalize('NFKC', text[:MAX_CHARS * 2]).casefold().split())[:MAX_CHARS]


def shingles(norm):
    w = norm.split()
    return frozenset(zip(w, w[1:], w[2:])) if len(w) >= 3 else frozenset(w)


def jaccard(a, b):
    if not a or not b:
        return 0.0
    c = len(a & b)
    return c / (len(a) + len(b) - c)


def parse_thresholds(text):
    try:
        vals = [float(x) for x in str(text).split(',')]
    except ValueError:
        vals = []
    if not vals or len(vals) > MAX_THRESHOLDS or not all(0 < v <= 1 for v in vals):  # also rejects nan and inf
        raise InputError(f'--thresholds must be a comma list of 1-{MAX_THRESHOLDS} numbers in (0, 1], e.g. 1.0,0.9,0.8')
    return sorted(set(vals), reverse=True)


def load_turns(home, only, since):
    """Turns from state.db messages (read-only): dict(profile, session, ts, end, text, answer, tools, first). Text stays in
    memory only; `answer` is a shingle set. Turns older than `since` are dropped after follow-up status is known."""
    turns = []
    for profile, db in sources._each_state(home, only):
        try:
            cols = {r[1] for r in db.execute('PRAGMA table_info(messages)')}
            flag = '_compressed_summary' if '_compressed_summary' in cols else '0'
            act = 'active = 1' if 'active' in cols else '1 = 1'
            cur = db.execute(f"SELECT session_id, role, content, tool_calls, timestamp FROM messages WHERE {act} AND {flag} IS NOT 1 "
                             "AND role IN ('user','assistant') AND timestamp IS NOT NULL ORDER BY session_id, timestamp, id")
            got, sid, cur_turn, seen = [], None, None, False

            def close():
                if cur_turn:
                    cur_turn['answer'] = shingles(normalize(cur_turn.pop('last')))
                    got.append(cur_turn)

            for s, role, content, tc, ts in cur:
                if s != sid:
                    close()
                    sid, cur_turn, seen = s, None, False
                if role == 'user':
                    if cur_turn:
                        cur_turn['end'] = ts
                    close()
                    cur_turn = dict(profile=profile, session=s, ts=ts, end=None, text=normalize(content), last='', tools=False,
                                    first=not seen)
                    seen = True
                elif cur_turn:
                    if tc not in (None, '', '[]', 'null'):
                        cur_turn['tools'] = True
                    elif isinstance(content, str) and content.strip():
                        cur_turn['last'] = content[:MAX_CHARS]
            close()
            turns += got
        except sqlite3.Error:
            continue
    return [t for t in turns if t['ts'] >= since]


def _turn_cost(t, by_session, meta, mult, stats):
    ts, starts = by_session.get(t['session'], ([], []))
    hi = bisect_left(starts, t['end']) if t['end'] is not None else len(ts)
    total, known, model = 0.0, 0, None
    for r in ts[bisect_left(starts, t['ts']):hi]:
        if model is None and r['kind'] == 'main':
            model = r.get('model')
        if not usage_known(r):
            stats['unknown_usage_rows'] += 1
            continue
        f = price_factor(r.get('model'), mult)
        if f is None:
            f, stats['assumed_multiplier_rows'] = 1.0, stats['assumed_multiplier_rows'] + 1
        total += units(r, f)
        known += 1
    model = model or (meta.get(t['session']) or {}).get('model') or ''
    return (total if known else None), model


def _best_matches(items, ttl, floor):
    """For each eligible item (time order) the best earlier match: (similarity, index, exact) or None. Best = highest
    similarity (identical text first), ties by most recent. Independent of the threshold, so computed once."""
    groups, out = {}, {}
    for i, t in enumerate(items):
        g = groups.setdefault(t['key'], dict(exact={}, post=defaultdict(deque)))
        j = g['exact'].get(t['text'])
        if j is not None and t['ts'] - items[j]['ts'] <= ttl:
            out[i] = (1.0, j, True)
        elif floor < 1.0:
            counts, lo = defaultdict(int), t['ts'] - ttl
            for s in t['sh']:
                q = g['post'][s]
                while q and items[q[0]]['ts'] < lo:
                    q.popleft()
                for c in q:
                    counts[c] += 1
            best = None
            for c, n in counts.items():
                sim = n / (len(t['sh']) + len(items[c]['sh']) - n)
                if sim >= floor and (best is None or (sim, c) > (best[0], best[1])):
                    best = (sim, c, False)
            if best:
                out[i] = best
        g['exact'][t['text']] = i
        for s in t['sh']:
            g['post'][s].append(i)
    return out


def simulate(turns, rows, meta, mult, thresholds, ttl_hours=168.0, answer_agree=0.5, followups=False, tool_turns=False):
    stats = dict(unknown_usage_rows=0, assumed_multiplier_rows=0)
    by_session = defaultdict(list)
    for r in rows:
        if r.get('session_id'):
            by_session[r['session_id']].append(r)
    by_session = {k: (v, [r['started_at'] for r in v]) for k, v in ((k, sorted(v, key=lambda r: r['started_at'])) for k, v in by_session.items())}
    turns = sorted(turns, key=lambda t: t['ts'])
    ttl = ttl_hours * 3600
    excluded = {k: 0 for k in REASONS}
    repeats = {k: dict(turns=0, units=0.0) for k in REASONS}
    last_seen, items, all_units = {}, [], 0.0
    for t in turns:
        t['units'], model = _turn_cost(t, by_session, meta, mult, stats)
        all_units += t['units'] or 0.0
        reason = ('followup' if not t['first'] and not followups else 'tool_dependent' if t['tools'] and not tool_turns else
                  'mutable' if MUTABLE.search(t['text']) else 'empty_text' if not t['text'] else
                  'unknown_cost' if t['units'] is None else None)
        key = (t['profile'], model)
        prev = last_seen.get((key, t['text']))
        last_seen[(key, t['text'])] = t['ts']
        if reason:
            excluded[reason] += 1
            if t['text'] and prev is not None and t['ts'] - prev <= ttl:  # redundant, but not safely cacheable
                repeats[reason]['turns'] += 1
                repeats[reason]['units'] += t['units'] or 0.0
            continue
        t['key'], t['sh'] = key, shingles(t['text'])
        items.append(t)
    best = _best_matches(items, ttl, min(thresholds))
    eligible_units = sum(t['units'] for t in items)
    pct = lambda x, d: None if not d else round(x / d * 100, 2)
    blocks = []
    for th in thresholds:
        exact = near = bad = 0
        saved = good = wrong = 0.0
        for i, (sim, j, is_exact) in best.items():
            if not (is_exact or (th < 1.0 and sim >= th)):
                continue
            u = items[i]['units']
            exact, near, saved = exact + is_exact, near + (not is_exact), saved + u
            if jaccard(items[i]['answer'], items[j]['answer']) >= answer_agree:
                good += u
            else:
                bad, wrong = bad + 1, wrong + u
        net = good - wrong
        blocks.append(dict(threshold=th, eligible_turns=len(items), hits=exact + near, exact_hits=exact, near_hits=near,
                           divergent_hits=bad, optimistic_saving_units=round(saved, 2), net_saving_units=round(net, 2),
                           optimistic_pct_of_eligible_units=pct(saved, eligible_units), net_pct_of_eligible_units=pct(net, eligible_units),
                           optimistic_pct_of_all_units=pct(saved, all_units), net_pct_of_all_units=pct(net, all_units)))
    return dict(schema=SCHEMA, label=LABEL,
                assumptions=dict(ttl_hours=ttl_hours, answer_agree=answer_agree, thresholds=thresholds, include_followups=followups,
                                 include_tool_turns=tool_turns, key='profile + recorded model of the first main call',
                                 mutable_words=list(MUTABLE_WORDS)),
                turns=len(turns), turns_eligible=len(items), turns_unknown_cost=excluded['unknown_cost'],
                all_turn_units=round(all_units, 2), eligible_units=round(eligible_units, 2),
                ledger_rows_unknown_usage_left_out=stats['unknown_usage_rows'],
                ledger_rows_assumed_multiplier=stats['assumed_multiplier_rows'],
                exclusions=excluded, redundant_but_excluded={k: dict(turns=v['turns'], units=round(v['units'], 2)) for k, v in repeats.items()},
                thresholds=blocks, caveats=list(CAVEATS))


def render(d):
    a = d['assumptions']
    on = lambda x: 'on' if x else 'off'
    lines = [f"tokenscope cache-sim ({d['label']})",
             f"turns {d['turns']:,}; eligible {d['turns_eligible']:,} ({d['eligible_units']:,.0f} of {d['all_turn_units']:,.0f} units); "
             f"unknown cost {d['turns_unknown_cost']:,} (counted, never priced 0); ledger rows with unknown usage left out {d['ledger_rows_unknown_usage_left_out']:,}",
             f"assumptions: ttl {a['ttl_hours']:g} h; keyed by profile and model; answers agree at word 3-shingle Jaccard >= {a['answer_agree']:g}; "
             f"follow-ups {on(a['include_followups'])}, tool turns {on(a['include_tool_turns'])}",
             'excluded by default (turns; exact repeats among them = redundant but not safely cacheable):']
    for k, n in d['exclusions'].items():
        rep = d['redundant_but_excluded'][k]
        lines.append(f"  {k:<15} {n:>7,}  repeats {rep['turns']:>6,}  ({rep['units']:,.0f} units)")
    lines.append('threshold  hits (exact+near)  divergent  optimistic saving (% elig / % all)   net of wrong hits (% elig / % all)')
    for b in d['thresholds']:
        cell = lambda u, e, al: f"{u:>9,.0f} ({_p(None if e is None else e / 100)} / {_p(None if al is None else al / 100)})"
        lines.append(f"  {b['threshold']:<8g} {b['hits']:>6,} ({b['exact_hits']:,}+{b['near_hits']:,}) {b['divergent_hits']:>9,}  "
                     f"{cell(b['optimistic_saving_units'], b['optimistic_pct_of_eligible_units'], b['optimistic_pct_of_all_units'])}   "
                     f"{cell(b['net_saving_units'], b['net_pct_of_eligible_units'], b['net_pct_of_all_units'])}")
    lines += ['caveats:'] + [f'  - {c}' for c in d['caveats']]
    return '\n'.join(lines)


def run(args):
    home = sources.hermes_home(args.home)
    try:
        thresholds = parse_thresholds(args.thresholds)
        if not (math.isfinite(args.ttl_hours) and args.ttl_hours > 0):
            raise InputError('--ttl-hours must be a number > 0')
        if not any((d / 'tokenscope' / 'ledger.sqlite3').is_file() for _, d in sources.profile_dirs(home, args.profile)):
            raise InputError(f'no ledger under {home}; pass --home <hermes home>')
        mult = sources.load_config(home).get('multipliers')
        mult = mult if isinstance(mult, dict) else {}
        since = time.time() - args.days * 86400
        turns = load_turns(home, args.profile, since)
        rows = sources.load_requests(home, args.profile)
        meta = sources.load_sessions(home)
    except InputError as e:
        print(f'tokenscope cache-sim: {e}', file=sys.stderr)
        return 3
    except (OSError, sqlite3.Error, ValueError) as e:
        print(f'tokenscope cache-sim: could not read the ledger or state ({type(e).__name__})', file=sys.stderr)
        return 3
    d = simulate(turns, rows, meta, mult, thresholds, args.ttl_hours, args.answer_agree, args.include_followups, args.include_tool_turns)
    print(json.dumps(d, indent=2) if args.json else render(d))
    return 0
