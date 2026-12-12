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
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--mute:#59636e;--line:#d0d7de;--bar:#2f6f9f;--warn:#9a5b00;--band:#eef1f4}
@media (prefers-color-scheme:dark){:root{--bg:#14181d;--fg:#e6e9ed;--mute:#9aa4af;--line:#38414b;--bar:#6aa6d4;--warn:#e0a458;--band:#1e252c}}
body{margin:0 auto;padding:24px 16px 40px;max-width:60rem;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-variant-numeric:tabular-nums}
h1{font-size:2rem;line-height:1.15;font-weight:700;letter-spacing:-.01em;margin:0 0 .4rem;text-wrap:balance}
h2{font-size:1.2rem;font-weight:600;margin:2.5rem 0 .6rem}
.proxy{margin:0 0 1.25rem;color:var(--mute)}.proxy strong{color:var(--fg)}
.stats{display:flex;flex-wrap:wrap;gap:.75rem 2.5rem;margin:0 0 1.25rem;padding:1rem 0;border-block:1px solid var(--line)}
.stats div{min-width:8rem;display:flex;flex-direction:column}
.stats dt{font-size:.85rem;color:var(--mute);order:2}.stats dd{margin:0;font-size:1.75rem;font-weight:650;line-height:1.15;order:1}
.stats .u dd{color:var(--warn)}
dl{margin:0}.meta{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;font-size:.9rem}
.meta dt{color:var(--mute)}.meta dd{margin:0}.nw{white-space:nowrap}
summary{cursor:pointer}summary:focus-visible,.scroll:focus-visible{outline:2px solid var(--bar);outline-offset:2px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}
caption{text-align:left;color:var(--mute);padding-bottom:.4rem}
th,td{padding:.3rem .6rem;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th[scope=col].n,td.n{text-align:right}
.note,.legend{color:var(--mute);font-size:.9rem}.legend{display:flex;flex-wrap:wrap;gap:.3rem 1.2rem;padding:0;margin:.5rem 0;list-style:none}
.legend li{display:flex;align-items:center;gap:.4rem}.legend svg{flex:none;width:14px;height:14px}
.cs{direction:rtl}.cs svg{direction:ltr;margin-right:auto}.legend .gap{stroke:var(--line)}
svg.chart{display:block;max-width:none}.chart text{fill:var(--mute);font-size:12px}
.gap{fill:var(--band)}.chart .lbl{paint-order:stroke;stroke:var(--bg);stroke-width:4px}
.bar,.sw{fill:var(--bar)}.hatch{stroke:var(--mute);stroke-width:1;opacity:.35}.mark{fill:var(--warn)}
.chart .q,.legend .q{fill:var(--warn);font-weight:700}.axis{stroke:var(--line)}.grid{stroke:var(--line);stroke-dasharray:2 3}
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


def _compact(v):
    for lim, suf in ((10**9, 'B'), (10**6, 'M'), (10**3, 'k')):
        if v >= lim:
            return f'{v / lim:.1f}'.removesuffix('.0') + suf
    return f'{v:g}'


def _nice(v):
    """Round a positive number up to 1, 2 or 5 x 10^k."""
    mag = 10 ** (len(str(int(v))) - 1) if v >= 1 else 1
    return next(m * mag for m in (1, 2, 5, 10) if m * mag >= v)


def _hhmm(t):
    return datetime.datetime.fromtimestamp(t, UTC).strftime('%H:%M UTC')


def _partial(start, buckets):
    """(index, covered fraction) of the day holding the ledger start when it is not midnight, else (None, 1).
    Same day rule as breakdown.trend_report: that day is covered; only the hours before `start` are unknown."""
    if start is None:
        return None, 1
    t = datetime.datetime.fromtimestamp(start, UTC)
    frac = (t.hour * 3600 + t.minute * 60 + t.second) / 86400
    for i, b in enumerate(buckets):
        if b['day'] == t.date().isoformat():
            return (i, 1 - frac) if frac and b['covered'] else (None, 1)
    return None, 1


def chart(buckets, start=None):
    """Bar chart of known weighted units per day at a fixed 1:1 pixel size (scrolls when narrow; text stays 12px).
    Days before ledger coverage are a hatched background band, never a bar; the ledger-start day is partly banded."""
    n, left, top, bottom, right, h = len(buckets), 46, 20, 30, 10, 230
    step = max(36, (900 - left - right) / n)
    w, ph = round(left + n * step + right), h - top - bottom
    hi = max((b['weighted'] for b in buckets if b['weighted']), default=0)
    ymax = _nice(hi) if hi else 1
    pi, cov = _partial(start, buckets)
    bands, run = [], None  # [x0, x1] of each unknown stretch, merged across neighbouring days
    for i, b in enumerate(buckets):
        x0, x1 = left + i * step, left + (i + 1) * step
        if not b['covered']:
            run = (run[0], x1) if run else (x0, x1)
            continue
        if i == pi:
            end = x0 + (1 - cov) * step
            run = (run[0], end) if run else (x0, end)
        if run:
            bands.append(run)
            run = None
    if run:
        bands.append(run)
    parts = []
    for x0, x1 in bands:
        lab = ''
        if x1 - x0 >= 90:
            lab = f'<text class="lbl" x="{(x0 + x1) / 2:.1f}" y="{top + ph / 2 + 4:.1f}" text-anchor="middle">not covered</text>'
        parts.append(f'<g><title>{e(NOT_COVERED)}</title><rect class="gap" x="{x0:.1f}" y="{top}" width="{x1 - x0:.1f}" height="{ph}"/>'
                     f'<rect fill="url(#hatch)" x="{x0:.1f}" y="{top}" width="{x1 - x0:.1f}" height="{ph}"/>{lab}</g>')
    grid = ''.join(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}"/>'
                   f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{_compact(ymax * f)}</text>'
                   for f in (1, .5) for y in [top + ph * (1 - f)])
    for i, b in enumerate(buckets):
        if not b['covered']:
            continue
        x, bw, wt = left + i * step + step * 0.12, step * 0.76, b['weighted']
        if wt is None:
            tip = f"{b['day']}: usage unknown ({b['calls']} calls)"
            parts.append(f'<g><title>{e(tip)}</title><rect class="gap" x="{x:.1f}" y="{top}" width="{bw:.1f}" height="{ph}"/>'
                         f'<text class="q" x="{x + bw / 2:.1f}" y="{top + ph / 2 + 5:.1f}" text-anchor="middle">?</text></g>')
            continue
        bh = max(wt / ymax * ph, 2) if wt else 0  # a non-zero day is never thinner than 2px; exact values are in the table
        tip = f"{b['day']}: {wt:,} weighted units, {b['calls']} calls"
        if i == pi:
            tip += f", ledger covers this day from {_hhmm(start)}"
        if b['weighted_unknown_rows']:
            tip += f", {b['weighted_unknown_rows']} calls with unknown usage left out"
        bar = f'<rect class="bar" x="{x:.1f}" y="{top + ph - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}"/>' if bh else ''
        mark = f'<circle class="mark" cx="{x + bw / 2:.1f}" cy="{top - 9}" r="4"/>' if b['weighted_unknown_rows'] else ''
        parts.append(f'<g><title>{e(tip)}</title>{bar}{mark}</g>')
    ticks = ''.join(f'<text x="{left + (i + .5) * step:.1f}" y="{h - 8}" text-anchor="middle">{e(b["day"][5:])}</text>'
                    for i, b in enumerate(buckets))
    label = f"Weighted units per day, {buckets[0]['day']} to {buckets[-1]['day']}"
    return (f'<div class="scroll cs" role="region" aria-label="Weighted units per day chart" tabindex="0">'
            f'<svg class="chart" width="{w}" height="{h}" viewBox="0 0 {w} {h}" font-size="12" role="img" aria-labelledby="ct">'
            f'<title id="ct">{e(label)}</title><defs>{_hatch("hatch")}</defs>{grid}'
            f'<text x="{left - 8}" y="{top + ph + 4}" text-anchor="end">0</text>'
            f'<line class="axis" x1="{left}" y1="{top + ph}" x2="{w - right}" y2="{top + ph}"/>'
            f'{"".join(parts)}{ticks}</svg></div>')


def _sw(inner):
    return f'<svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">{inner}</svg>'


def legend(buckets, start=None):
    """Entries only for what the chart actually shows."""
    items = [(_sw('<rect class="sw" x="2" y="2" width="10" height="12"/>'), 'weighted units (known usage)')]
    if any(not b['covered'] for b in buckets) or _partial(start, buckets)[0] is not None:
        items.append((_sw('<defs>' + _hatch('hatch2') + '</defs><rect class="gap" x="1" y="1" width="12" height="12"/>'
                          '<rect fill="url(#hatch2)" x="1" y="1" width="12" height="12"/>'), NOT_COVERED))
    if any(b['covered'] and b['weighted_unknown_rows'] and b['weighted'] is not None for b in buckets):
        items.append((_sw('<circle class="mark" cx="7" cy="7" r="4"/>'), 'calls of unknown usage left out of the bar'))
    if any(b['covered'] and b['weighted'] is None for b in buckets):
        items.append((_sw('<rect class="gap" x="1" y="1" width="12" height="12"/><text class="q" x="7" y="11" '
                          'text-anchor="middle" font-size="11">?</text>'), 'unknown-usage day (every call lacks usage)'))
    return '<ul class="legend">' + ''.join(f'<li>{i}<span>{e(t)}</span></li>' for i, t in items) + '</ul>'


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
    pi, _ = _partial(start, b)
    gen = datetime.datetime.fromtimestamp(now, UTC).strftime('%Y-%m-%d %H:%M UTC')
    nw = lambda t: f'<span class="nw">{e(t)}</span>'
    stats = ''.join(f'<div{c}><dt>{e(k)}</dt><dd>{e(v)}</dd></div>' for k, v, c in (
        ('calls in window', f"{models['calls']:,}", ''), ('weighted units (known)', _n(models['weighted']), ''),
        ('calls with unknown usage, left out', f'{left_out:,}', ' class="u"' if left_out else '')))
    info = [('Generated', nw(gen)), ('Window', f"last {days} days (UTC days {nw(b[0]['day'])} to {nw(b[-1]['day'])})"),
            ('Ledger coverage starts', nw('unknown (no rows)' if start is None else bd._iso(start))),
            ('Profiles', f'<details><summary>{len(names)} profile{"" if len(names) == 1 else "s"}</summary>'
                         f'{e(", ".join(names))}</details>')]
    meta_dl = ''.join(f'<dt>{e(k)}</dt><dd>{v}</dd>' for k, v in info)
    mrows = [[m['model'], f"{m['calls']:,}", _n(m['weighted']), 'unknown' if m['share_pct'] is None else f"{m['share_pct']}%",
              m['weighted_unknown_rows'], _pct(m['cache_read_share']), _n(m['avg_prompt_tokens']), _s(m['latency_p50_s']),
              _s(m['latency_p95_s'])] for m in models['models']]
    trows = [[d['day'], *['unknown'] * 4, NOT_COVERED] if not d['covered'] else
             [d['day'], f"{d['calls']:,}", _n(d['weighted']), d['weighted_unknown_rows'], _n(d['input_tokens']),
              f'covered from {_hhmm(start)}' if i == pi else 'covered']
             for i, d in enumerate(b)]
    top = sess['sessions'][:SESSIONS]
    srows = [[ids.get(s['session'], s['session']) if include_session_ids else s['session'], s['profile'], s['model'],
              f"{s['calls']:,}", _n(s['weighted']), s['weighted_unknown_rows'], _n(s['peak_prompt_tokens']),
              s['first_call'], s['last_call']] for s in top]
    prows = [[lab, f'{c:,}', _n(w), u] for lab, c, w, u in _projects(sess['sessions'], include_projects)]
    sections = [
        f'<h2>Weighted units per day</h2>{chart(b, start)}{legend(b, start)}'
        '<p class="note">A covered day whose calls all lack usage is shown as "?". The table below has the same data.</p>',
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
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>TokenScope report</title>'
            f'<style>{CSS}</style></head><body><h1>TokenScope report</h1>'
            '<p class="proxy"><strong>Weighted units are a proxy, not billing.</strong></p>'
            f'<dl class="stats">{stats}</dl><dl class="meta">{meta_dl}</dl>{"".join(sections)}'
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
