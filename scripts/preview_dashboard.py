#!/usr/bin/env python3
"""Bundle the standalone dashboard and one ledger home into a single HTML file, for looking at the page without a server.

    python -m tokenscope demo --out demo
    python scripts/preview_dashboard.py --home demo --days 14 --out page.html

The page, its styles and its script are the shipped files; only `fetch` is replaced, by the payloads the server would
have sent. Nothing is loaded from the network. Use a demo home: the file holds that home's numbers, project names
included. `--run` adds a line of JavaScript after the page has settled, to look at an open menu or a selected mark;
`--drop` answers a route with an error, to look at a failed section.

Tool output and context parts come from the agents' own files. They are read only from folders that CLAUDE_CONFIG_DIR,
CODEX_HOME and OPENCODE_DATA_DIR name: without these the folders on this machine would be read, and their names shown."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tokenscope import webdash  # noqa: E402

STUB = """
window.previewData = %s;
history.replaceState = () => {};
window.IntersectionObserver = class {  // a section that loads when it is scrolled to loads at once: a preview is one long picture
  constructor(seen) { this.seen = seen; }
  observe() { setTimeout(() => this.seen && this.seen([{ isIntersecting: true }])); }
  disconnect() { this.seen = null; }
};
window.fetch = async (url) => {
  const [route, query] = String(url).split('/api/')[1].split('?');
  const body = previewData[route + '@' + new URLSearchParams(query).get('days')] || previewData[route];
  return { status: 200, ok: true, json: async () => structuredClone(body) };
};
"""


def payloads(home, days, source=None, drop=()):
    """{route: payload}, each for the range the page asks for (refreshAll in app.js). Below 7 days it asks for the sessions
    twice; the second answer is under 'sessions@7'."""
    ranges = {'trend': max(days, 7), 'anomalies': max(days, 14)}
    service = webdash.Service(home)
    try:
        out = {}
        for name in ('sources', *webdash.ROUTES, *(['sessions@7'] if days < 7 else [])):
            route, _, at = name.partition('@')
            query = {'days': [at or str(ranges.get(route, days))]}
            if source and route != 'sources':
                query['source'] = [source]
            out[name] = dict(status='error', issues=['preview: dropped']) if route in drop else service.handle(route, query)[1]
        return out
    finally:
        service.close()


def bundle(data, days, source=None, run=''):
    page, css, js = ((webdash.WEB / n).read_text(encoding='utf-8') for n in ('index.html', 'app.css', 'app.js'))
    css = re.sub(r'(\d+)vh\b', lambda m: f'{int(m[1]) * 9}px', css)  # some previewers grow with the page: assume 900 px high
    query = f'?token=preview&days={days}' + (f'&source={source}' if source else '')
    # a file opened directly has no query string: hand the script the one it would have had
    js = js.replace('new URLSearchParams(location.search)', f'new URLSearchParams({json.dumps(query)})')
    if run:
        js += f"""
const settled = setInterval(() => {{
  if (document.querySelector('[aria-busy=true]')) return;
  clearInterval(settled);
  {run}
}}, 100);
"""
    style, script = '<link rel="stylesheet" href="/static/app.css">', '<script type="module" src="/static/app.js"></script>'
    if style not in page or script not in page:
        raise SystemExit('index.html no longer links app.css and app.js the way this script expects')
    stub = STUB % json.dumps(data)

    def inline(code):
        return code.replace('</script', '<\\/script')
    page = page.replace(style, f'<style>\n{css}</style>')
    return page.replace(script, f'<script>{inline(stub)}</script>\n<script type="module">\n{inline(js)}</script>')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--home', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--days', type=int, default=7)
    p.add_argument('--source')
    p.add_argument('--run', default='', help='JavaScript to run once the page has settled')
    p.add_argument('--drop', nargs='*', default=[], metavar='ROUTE', help='routes that answer with an error')
    a = p.parse_args()
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'OPENCODE_DATA_DIR'):
        os.environ.setdefault(name, str(a.home / 'no-agent-files'))
    a.out.write_text(bundle(payloads(a.home, a.days, a.source, a.drop), a.days, a.source, a.run), encoding='utf-8')
    print(f'{a.out}: {a.out.stat().st_size:,} bytes')


if __name__ == '__main__':
    main()
