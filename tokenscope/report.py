"""`tokenscope report`: one self-contained HTML file (inline CSS + SVG, no JavaScript, no external requests).

Numbers come from breakdown.py (models / sessions / trend); nothing is re-computed here beyond grouping sessions by
project. Unknown is shown as 'unknown', never as zero. Everything inserted into the page is html-escaped.
Weighted units are a proxy, not billing.
"""

import datetime
import html
import sys
from collections import defaultdict
from pathlib import Path

from . import breakdown as bd, export, sources
from .attrib import NO_PROJECT

UTC = datetime.timezone.utc
CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
NOT_COVERED = 'not covered by the ledger (unknown)'
SESSIONS = 10
CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--mute:#59636e;--line:#d0d7de;--bar:#2f6f9f;--warn:#9a5b00}
@media (prefers-color-scheme:dark){:root{--bg:#14181d;--fg:#e6e9ed;--mute:#9aa4af;--line:#38414b;--bar:#6aa6d4;--warn:#e0a458}}
body{margin:0 auto;padding:16px;max-width:60rem;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-variant-numeric:tabular-nums}
h1{font-size:1.5rem;margin:0 0 .5rem}h2{font-size:1.15rem;margin:2rem 0 .5rem}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:0 0 .5rem}dt{color:var(--mute)}dd{margin:0}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}
caption{text-align:left;color:var(--mute);padding-bottom:.4rem}
th,td{padding:.3rem .6rem;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th[scope=col].n,td.n{text-align:right}
.note,.legend{color:var(--mute);font-size:.9rem}.legend{display:flex;flex-wrap:wrap;gap:.3rem 1.2rem;padding:0;list-style:none}
.legend li{display:flex;align-items:center;gap:.4rem}
svg{display:block;width:100%;height:auto}svg text{fill:var(--mute);font-size:11px}
.bar{fill:var(--bar)}.unk{fill:url(#hatch);stroke:var(--mute);stroke-dasharray:3 2}
.hatch{stroke:var(--mute);stroke-width:1}.mark{fill:var(--warn)}.axis{stroke:var(--line)}
"""


def e(value):
    return html.escape(str(value), quote=True)


def _n(v):
    return 'unknown' if v is None else f'{v:,}'


def _pct(v):
    return 'unknown' if v is None else f'{v:.0%}'


def _s(v):
    return 'unknown' if v is None else f'{v:g}s'


def _table(caption, heads, rows, num=()):
    """heads: column titles; rows: lists of cell values (escaped here); num: indexes of right-aligned columns."""
    cls = lambda i: ' class="n"' if i in num else ''
    th = ''.join(f'<th scope="col"{cls(i)}>{e(h)}</th>' for i, h in enumerate(heads))
    body = ''.join('<tr>' + ''.join(f'<td{cls(i)}>{e(c)}</td>' for i, c in enumerate(r)) + '</tr>' for r in rows)
    return (f'<div class="scroll" role="region" aria-label="{e(caption)}" tabindex="0"><table><caption>{e(caption)}</caption>'
            f'<thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>')


def _hatch(pid):
    return (f'<pattern id="{pid}" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
            '<line class="hatch" x1="0" y1="0" x2="0" y2="6"/></pattern>')


def chart(buckets):
    """Bar chart of known weighted units per day. Unknown days are hatched full-height boxes, not zero-height bars."""
    w, h, left, top, bottom = 640, 220, 56, 14, 28
    pw, ph = w - left - 8, h - top - bottom
    n = len(buckets)
    step = pw / n
    hi = max((b['weighted'] for b in buckets if b['weighted']), default=0)
    parts = []
    for i, b in enumerate(buckets):
        x, bw = left + i * step + step * 0.1, step * 0.8
        wt = b['weighted']
        if not b['covered']:
            tip, bar = f"{b['day']}: {NOT_COVERED}", f'<rect class="unk" x="{x:.1f}" y="{top}" width="{bw:.1f}" height="{ph}"/>'
        elif wt is None:
            tip, bar = f"{b['day']}: usage unknown ({b['calls']} calls)", \
                f'<rect class="unk" x="{x:.1f}" y="{top}" width="{bw:.1f}" height="{ph}"/>'
        else:
            bh = max(wt / hi * ph, 1) if wt and hi else 0
            tip = f"{b['day']}: {wt:,} weighted units, {b['calls']} calls"
            bar = f'<rect class="bar" x="{x:.1f}" y="{top + ph - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}"/>' if bh else ''
        if b['weighted_unknown_rows']:
            tip += f", {b['weighted_unknown_rows']} calls with unknown usage left out"
            bar += f'<circle class="mark" cx="{x + bw / 2:.1f}" cy="{top - 6}" r="3"/>'
        parts.append(f'<g><title>{e(tip)}</title>{bar}</g>')
    label = f"Weighted units per day, {buckets[0]['day']} to {buckets[-1]['day']}"
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-labelledby="ct"><title id="ct">{e(label)}</title><defs>{_hatch("hatch")}</defs>'
            f'<line class="axis" x1="{left}" y1="{top + ph}" x2="{w - 8}" y2="{top + ph}"/>'
            f'<text x="{left - 6}" y="{top + 8}" text-anchor="end">{e(_n(hi) if hi else "0")}</text>'
            f'<text x="{left - 6}" y="{top + ph}" text-anchor="end">0</text>'
            f'<text x="{left}" y="{h - 8}">{e(buckets[0]["day"])}</text>'
            f'<text x="{w - 8}" y="{h - 8}" text-anchor="end">{e(buckets[-1]["day"])}</text>{"".join(parts)}</svg>')


def legend():
    return ('<ul class="legend"><li><svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><defs>' + _hatch('hatch2') +
            f'</defs><rect x="1" y="1" width="12" height="12" fill="url(#hatch2)" stroke="currentColor" stroke-dasharray="3 2"/></svg>'
            f'{e(NOT_COVERED)}</li><li><svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><circle class="mark" cx="7" cy="7" r="3"/>'
            '</svg>day with calls of unknown usage (left out of the bar)</li></ul>')


def _projects(sessions, include_names):
    """[(label, sessions, weighted or None, unknown calls)] grouped from sessions_report rows, by known weighted desc."""
    g = defaultdict(list)
    for s in sessions:
        g[s['project']].append(s)
    ranked = sorted(g.items(), key=lambda kv: (-sum(s['weighted'] or 0 for s in kv[1]), kv[0]))
    out, k = [], 0
    for name, ss in ranked:
        count, unk = len(ss), sum(s['weighted_unknown_rows'] for s in ss)
        ws = [s['weighted'] for s in ss if s['weighted'] is not None]
        if include_names or name in ('unmatched', NO_PROJECT):
            label = name
        else:
            k += 1
            label = f'project {k}'
        out.append((label, count, sum(ws) if ws else None, unk))
    return out


def build(home, only=None, days=14, now=None, multipliers=None, include_session_ids=False, include_projects=False):
    """The report as one HTML string, or None when no ledger exists under `home`."""
    import time

    home, now = Path(home), time.time() if now is None else now
    names = [n for n, d in sources.profile_dirs(home, only) if (d / 'tokenscope' / 'ledger.sqlite3').is_file()]
    if not names:
        return None
    cfg = sources.load_config(home)
    mult = {**(cfg.get('multipliers') if isinstance(cfg.get('multipliers'), dict) else {}), **(multipliers or {})}
    days = max(1, min(int(days), bd.MAX_DAYS))
    rows, meta = sources.load_requests(home, only, now - (days + 1) * 86400), sources.load_sessions(home)
    start = sources.ledger_start(home, only)
    recent = [r for r in rows if r['started_at'] >= now - days * 86400]
    trend = bd.trend_report(rows, meta, days, now, mult, covered_from=start)
    models = bd.models_report(recent, meta, mult)
    sess = bd.sessions_report(recent, meta, mult, 10**9)
    ids = {sources.sid8(r['session_id']): r['session_id'] for r in recent if r['session_id']}
    b = trend['buckets']
    left_out = models['weighted_unknown_rows']
    gen = datetime.datetime.fromtimestamp(now, UTC).strftime('%Y-%m-%d %H:%M UTC')
    info = [('Generated', gen), ('Window', f"last {days} days (UTC days {b[0]['day']} to {b[-1]['day']})"),
            ('Profiles', ', '.join(names)),
            ('Ledger coverage starts', 'unknown (no rows)' if start is None else bd._iso(start)),
            ('Calls in window', f"{models['calls']:,}"),
            ('Weighted units', f"{_n(models['weighted'])} ({left_out:,} calls with unknown usage left out)")]
    mrows = [[m['model'], f"{m['calls']:,}", _n(m['weighted']), 'unknown' if m['share_pct'] is None else f"{m['share_pct']}%",
              m['weighted_unknown_rows'], _pct(m['cache_read_share']), _n(m['avg_prompt_tokens']), _s(m['latency_p50_s']),
              _s(m['latency_p95_s'])] for m in models['models']]
    trows = [[d['day'], *['unknown'] * 4, NOT_COVERED] if not d['covered'] else
             [d['day'], f"{d['calls']:,}", _n(d['weighted']), d['weighted_unknown_rows'], _n(d['input_tokens']), 'covered']
             for d in b]
    top = sess['sessions'][:SESSIONS]
    srows = [[ids.get(s['session'], s['session']) if include_session_ids else s['session'], s['profile'], s['model'],
              f"{s['calls']:,}", _n(s['weighted']), s['weighted_unknown_rows'], _n(s['peak_prompt_tokens']),
              s['first_call'], s['last_call']] for s in top]
    prows = [[lab, f'{c:,}', _n(w), u] for lab, c, w, u in _projects(sess['sessions'], include_projects)]
    sections = [
        f'<h2>Weighted units per day</h2>{chart(b)}{legend()}'
        '<p class="note">A covered day whose calls all lack usage is also hatched. The table below has the same data.</p>',
        _table('Daily trend (UTC)', ['Day', 'Calls', 'Weighted units', 'Unknown-usage calls', 'Input tokens', 'Ledger'], trows, {1, 2, 3, 4}),
        '<h2>Models</h2>' + (_table(f'Models, last {days} days', ['Model', 'Calls', 'Weighted units', 'Share', 'Unknown-usage calls',
                                                                  'Cache-read share', 'Avg prompt tokens', 'p50', 'p95'], mrows,
                                    set(range(1, 9))) if mrows else '<p>No calls in this window.</p>'),
        f'<h2>Top sessions</h2><p class="note">Top {len(top)} of {sess["total_sessions"]} sessions by known weighted units. '
        f'{"Full session ids are included." if include_session_ids else "Ids are 8-character hashes."}</p>' +
        (_table('Top sessions', ['Session', 'Profile', 'Model', 'Calls', 'Weighted units', 'Unknown-usage calls', 'Peak prompt tokens',
                                 'First call', 'Last call'], srows, {3, 4, 5, 6}) if srows else '<p>No sessions in this window.</p>'),
        '<h2>Projects</h2><p class="note">' + ('Project names are included.' if include_projects else
                                               'Names are hidden; use --include-projects to show them.') + '</p>' +
        (_table('Projects (sessions grouped by project)', ['Project', 'Sessions', 'Weighted units', 'Unknown-usage calls'], prows,
                {1, 2, 3}) if prows else '<p>No sessions in this window.</p>')]
    dl = ''.join(f'<dt>{e(k)}</dt><dd>{e(v)}</dd>' for k, v in info)
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>TokenScope report</title>'
            f'<style>{CSS}</style></head><body><h1>TokenScope report</h1><p><strong>Weighted units are a proxy, not billing.</strong></p>'
            f'<dl>{dl}</dl>{"".join(sections)}'
            '<p class="note">Unknown means the ledger did not record it; it is never counted as zero. Generated offline by '
            'tokenscope from the local ledger.</p></body></html>\n')


def run(args):
    if not args.out and not args.stdout:
        print('tokenscope: report needs --out PATH or --stdout', file=sys.stderr)
        return 2
    home = sources.hermes_home(args.home)
    text = build(home, args.profile, args.days, None, getattr(args, 'multipliers', None), args.include_session_ids,
                 args.include_projects)
    if text is None:
        print(f'tokenscope: no ledger under {home} yet. Install and enable the plugin, restart Hermes, make one call; '
              'or pass --home <hermes home>.', file=sys.stderr)
        return 3
    if args.stdout:
        out = getattr(sys.stdout, 'buffer', None)
        if out is None:
            sys.stdout.write(text)
        else:  # UTF-8 bytes whatever the console codepage
            sys.stdout.flush()
            out.write(text.encode('utf-8'))
            out.flush()
        return 0
    try:
        export.write_atomic(args.out, text, args.force)
    except FileExistsError:
        print(f'tokenscope: {args.out} exists; pass --force to overwrite', file=sys.stderr)
        return 2
    except OSError as exc:
        print(f'tokenscope: could not write {args.out}: {exc}', file=sys.stderr)
        return 2
    print(f'tokenscope: wrote report to {args.out}', file=sys.stderr)
    return 0
