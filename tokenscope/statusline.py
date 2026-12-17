"""`tokenscope statusline`: one short line for Claude Code's `statusLine` setting. Reads Claude Code's status JSON on
stdin (bounded, any field may be missing) and adds one TokenScope signal: tokens in the last 24 h across every ledger,
cached in <home>/tokenscope/statusline-cache.json for 60 s so a call stays fast. Never prints money (Claude Code's
cost field is ignored on purpose), never raises, always exits 0. Tokens are what ledgers recorded; unknown stays unknown.
"""

import argparse
import json
import os
import sys
import time

MAX_STDIN = 256 * 1024
TTL = 60
CONFIG = {'statusLine': {'type': 'command', 'command': 'tokenscope statusline', 'padding': 0}}
CACHE = 'statusline-cache.json'


def _num(v):
    """A finite number or None (bools and strings are not numbers here)."""
    return v if type(v) in (int, float) and v == v and abs(v) != float('inf') else None


def _get(d, *path):
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def human(n):
    for limit, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if n >= limit:
            return f'{n / limit:.1f}'.rstrip('0').rstrip('.') + suffix
    return str(int(n))


def _name(text):
    return ''.join(c for c in str(text) if c.isprintable())[:24].strip()


def tokens_24h(home, now=None):
    """(tokens known in the last 24 h, rows with unknown usage) or None; cached for TTL seconds beside the ledgers."""
    now = now or time.time()
    path = home / 'tokenscope' / CACHE
    try:
        c = json.loads(path.read_text())
        if c['home'] == str(home) and 0 <= now - c['at'] < TTL and type(c['tokens']) is int:
            return c['tokens'], c['unknown']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    from . import sources

    rows = sources.load_requests(home, None, now - 86400, columns=('started_at', 'input_tokens', 'output_tokens'))
    known = [r for r in rows if r['input_tokens'] is not None or r['output_tokens'] is not None]
    total, unknown = sum((r['input_tokens'] or 0) + (r['output_tokens'] or 0) for r in known), len(rows) - len(known)
    try:
        if path.parent.is_dir():
            tmp = path.with_name(f'{CACHE}.{os.getpid()}')
            tmp.write_text(json.dumps({'home': str(home), 'at': now, 'tokens': total, 'unknown': unknown}))
            os.replace(tmp, path)
    except OSError:
        pass
    return (total, unknown) if rows else None


def render(data, home, ascii_only=False, now=None):
    parts = []
    used = _num(_get(data, 'context_window', 'used_percentage'))
    if used is not None:
        parts.append(f'ctx {used:.0f}%')
    ratio = _num(_get(data, 'prompt_cache', 'hit_ratio'))
    if ratio is not None and 0 <= ratio <= 1:
        parts.append(f'cache {ratio * 100:.0f}%')
    model = _name(_get(data, 'model', 'display_name') or '')
    if model:
        parts.append(model)
    try:
        seen = tokens_24h(home, now)
    except Exception:  # noqa: BLE001 - a broken ledger must not break the status line
        seen = None
    if seen:
        parts.append(f'24h {human(seen[0])} tok' + ('+?' if seen[1] else ''))
    line = (' | ' if ascii_only else ' \u00b7 ').join(parts) or 'tokenscope'
    return line.encode('ascii', 'replace').decode() if ascii_only else line


def add_arguments(p):
    p.add_argument('--print-config', action='store_true', help='print the settings.json snippet; edits nothing')
    p.add_argument('--ascii', action='store_true', help='ASCII-only output')
    p.add_argument('--home', help='Hermes home (default: HERMES_HOME root, else %%LOCALAPPDATA%%/hermes or ~/.hermes)')


def main(argv):
    p = argparse.ArgumentParser(prog='tokenscope statusline')
    add_arguments(p)
    return run(p.parse_args(argv))


def run(args):
    if args.print_config:
        print(json.dumps(CONFIG, indent=2))
        return 0
    line = 'tokenscope'
    try:
        from .sources import hermes_home

        raw = sys.stdin.buffer.read(MAX_STDIN)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = {}
        line = render(data if isinstance(data, dict) else {}, hermes_home(args.home), args.ascii)
    except Exception:  # noqa: BLE001 - status lines never fail
        pass
    try:
        sys.stdout.buffer.write((line.encode('ascii', 'replace') if args.ascii else line.encode('utf-8', 'replace')) + b'\n')
        sys.stdout.buffer.flush()
    except Exception:  # noqa: BLE001
        pass
    return 0
