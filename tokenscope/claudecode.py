"""Read-only Claude Code transcript source (docs/claude-code.md).

Usage rows: one ``tokenscope.usage.v1`` event per API response, written through ``sdk.record_many`` as agent
``claude-code`` (idempotent on ``event_id``). Tool results: ``load_tool_results`` has the shape of
``sources.load_tool_results`` and is computed at report time, never stored. Invariants: transcripts are only read;
no prompt, reply, tool content, path, command line or file name is written anywhere (a Read path and Bash family
live in memory for one report); unreadable or unknown lines are skipped and counted, errors never echo content.
"""

import hashlib
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import sdk
from .sources import _words, command_family, distinctive

AGENT = 'claude-code'
SHELLS = ('Bash', 'PowerShell')
COMPACT = 'compact_boundary'


def default_dir(arg=None):
    """Transcript directory: --claude-dir, else $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects. A directory
    that has a ``projects`` child (a Claude config dir) resolves to that child."""
    base = Path(arg) if arg else Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
    return base / 'projects' if (base / 'projects').is_dir() or not arg else base


def transcripts(claude_dir):
    """Every ``*.jsonl`` under the directory: ``<slug>/<session>.jsonl`` and ``<slug>/<session>/subagents/*.jsonl``."""
    try:
        return sorted(p for p in Path(claude_dir).rglob('*.jsonl') if p.is_file())
    except OSError:
        return []


def _lines(path, skipped):
    """JSON objects of one transcript, streamed. Corrupt or non-object lines are counted, never shown."""
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for raw in fh:
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    obj = None
                if type(obj) is dict:
                    yield obj
                else:
                    skipped['corrupt_line'] += 1
    except OSError:
        skipped['unreadable_file'] += 1


def _epoch(text):
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except (AttributeError, ValueError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _int(v):
    return v if type(v) is int and v >= 0 else None


def _event(obj, ts):
    """The usage.v1 event for an assistant line (key = (message.id, requestId)); unknown parts stay None."""
    msg, usage = obj['message'], obj['message']['usage']
    parts = [_int(usage.get(k)) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')]
    rid, mid = obj.get('requestId'), msg.get('id')
    digest = hashlib.sha256(f'{rid or ""}\n{mid or ""}'.encode()).hexdigest()[:32]
    return {'agent': AGENT, 'event_id': f'cc-{digest}', 'outcome': 'success', 'provider': 'anthropic',
            'model': msg.get('model'), 'session_id': obj.get('sessionId'), 'started_at': ts,
            'input_tokens': None if None in parts else sum(parts), 'cached_input_tokens': parts[1],
            'cache_write_tokens': parts[2], 'output_tokens': _int(usage.get('output_tokens'))}


def _file_events(path, skipped, since):
    """Deduped events of one file. Repeated lines of one response (same message.id + requestId; one per content
    block, output_tokens grows while streaming) merge into one event: first timestamp, largest output_tokens."""
    found = {}
    for obj in _lines(path, skipped):
        msg = obj.get('message')
        if obj.get('type') != 'assistant' or type(msg) is not dict:
            continue
        if type(msg.get('usage')) is not dict or not any(
                _int(msg['usage'].get(k)) is not None for k in
                ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')):
            skipped['no_usage'] += 1
        elif type(msg.get('model')) is str and msg['model'].startswith('<'):
            skipped['synthetic_model'] += 1
        elif not (obj.get('requestId') or msg.get('id')):
            skipped['no_response_id'] += 1
        elif (ts := _epoch(obj.get('timestamp'))) is None:
            skipped['bad_timestamp'] += 1
        elif since is not None and ts < since:
            skipped['before_since'] += 1
        else:
            e = _event(obj, ts)
            old = found.setdefault(e['event_id'], e)
            if old is not e:
                skipped['merged_repeat_lines'] += 1  # informational: not a lost call
                if (e['output_tokens'] or 0) > (old['output_tokens'] or 0):
                    old['output_tokens'] = e['output_tokens']
    return list(found.values())


def ingest(claude_dir, home=None, since_days=None, dry_run=False, now=None):
    """Scan, map and (unless dry_run) record. Returns counts only."""
    since = (now or time.time()) - since_days * 86400 if since_days else None
    skipped, files, calls, written, seen = Counter(), 0, 0, 0, set()
    for path in transcripts(claude_dir):
        files += 1
        events = [e for e in _file_events(path, skipped, since) if e['event_id'] not in seen]
        seen.update(e['event_id'] for e in events)
        valid = []
        for e in events:
            try:
                sdk.validate(e)
                valid.append(e)
            except ValueError:
                skipped['rejected_invalid'] += 1
        calls += len(valid)
        if valid and not dry_run:
            saved, rejected = sdk.record_many(valid, home)
            written += saved
            if rejected:
                skipped['rejected_invalid'] += len(rejected)
    merged = skipped.pop('merged_repeat_lines', 0)  # repeated lines of one response: informational, not skipped calls
    return {'files': files, 'calls': calls, 'merged_lines': merged, 'written': written, 'duplicates': 0 if dry_run else calls - written,
            'skipped': dict(sorted(skipped.items())), 'dry_run': dry_run}


def run(args):
    """CLI handler for ``tokenscope ingest claude-code``."""
    try:
        out = ingest(default_dir(args.claude_dir), args.home, args.since, args.dry_run)
    except (OSError, sqlite3.Error) as exc:
        print(f'tokenscope ingest claude-code: could not write ledger: {type(exc).__name__}', file=sys.stderr)
        return 2
    except ValueError as exc:  # an invalid TOKENSCOPE_MAX_BYTES / TOKENSCOPE_RETENTION_SECONDS setting
        print(f'tokenscope ingest claude-code: {exc}', file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        skips = ', '.join(f'{k} {v}' for k, v in out['skipped'].items()) or 'none'
        print(f"files {out['files']}, calls {out['calls']}, written {out['written']}, "
              f"duplicates {out['duplicates']}, skipped: {skips}" + (' (dry run: nothing written)' if args.dry_run else ''))
    return 0


# --- tool results (report time, in memory only) ---------------------------------------------------------------

def _text(content):
    """(text, images) of a tool_result content: a string, or a list whose text parts are joined."""
    if isinstance(content, str):
        return content, 0
    parts = content if isinstance(content, list) else []
    return ('\n'.join(p['text'] for p in parts if type(p) is dict and type(p.get('text')) is str),
            sum(type(p) is dict and p.get('type') == 'image' for p in parts))


def load_tool_results(claude_dir, since=None, big_tokens=20_000, stats=None):
    """One dict per tool_result block, as ``sources.load_tool_results``: session, tool, chars, ts, later_calls
    (deduped assistant API calls after it in the same context, up to a compaction boundary), bounded (such a
    boundary exists), path (Read file_path, forward slashes), family (shell tools), unreferenced (results >=
    big_tokens: no later assistant text/tool input shares a distinctive identifier). A subagent is its own
    context (session = '<sessionId>:<agentId>'). ``stats`` (a Counter) gets 'images' and 'corrupt_line'."""
    stats = Counter() if stats is None else stats
    out = []
    for path in transcripts(claude_dir):
        ctx, uses, calls = {}, {}, set()  # ctx key -> [epoch, calls in epoch {epoch: n}]; tool_use id -> (name, path, family)
        agent = path.stem if path.parent.name == 'subagents' else ''
        pending, rows = {}, []  # ctx -> [(row, remaining ids, seen)]; (row, ctx, epoch, n_at_result)
        for obj in _lines(path, stats):
            kind, msg = obj.get('type'), obj.get('message')
            key = (obj.get('sessionId'), agent)  # not obj['agentId']: some user lines of a subagent file lack it
            st = ctx.setdefault(key, [0, Counter()])
            if kind == 'system' and obj.get('subtype') == COMPACT or obj.get('isCompactSummary') is True:
                st[0] += 1
            elif kind == 'assistant' and type(msg) is dict:
                blocks = [b for b in msg.get('content') or [] if type(b) is dict]
                for b in blocks:
                    if b.get('type') == 'tool_use' and type(b.get('id')) is str:
                        arg = b.get('input') if type(b.get('input')) is dict else {}
                        p = arg.get('file_path') if b.get('name') == 'Read' else None
                        fam = command_family(arg.get('command')) if b.get('name') in SHELLS else None
                        uses[b['id']] = (b.get('name') or 'unknown', p.replace('\\', '/') if type(p) is str else None, fam)
                call = (msg.get('id'), obj.get('requestId'))
                if not (str(msg.get('model')).startswith('<') or None in call and call == (None, None)) \
                        and (key, call) not in calls:
                    calls.add((key, call))
                    st[1][st[0]] += 1
                if pending.get(key):
                    text = ' '.join(b.get('text') or json.dumps(b.get('input')) for b in blocks
                                    if b.get('type') in ('text', 'tool_use')).replace('\\\\', '/').replace('\\', '/').lower()
                    words = _words(text)
                    for item in list(pending[key]):
                        item[2] = True
                        if item[1] & words:
                            item[0]['unreferenced'] = False
                            pending[key].remove(item)
            elif kind == 'user' and type(msg) is dict and isinstance(msg.get('content'), list):
                ts = _epoch(obj.get('timestamp'))
                for b in msg['content']:
                    if type(b) is not dict or b.get('type') != 'tool_result':
                        continue
                    text, images = _text(b.get('content'))
                    stats['images'] += images
                    name, p, fam = uses.get(b.get('tool_use_id'), ('unknown', None, None))
                    if since is not None and (ts or 0) < since:
                        continue
                    row = dict(session=f'{key[0]}:{key[1]}' if key[1] else key[0], tool=name, chars=len(text), ts=ts,
                               later_calls=0, bounded=False, path=p)
                    if fam is not None:
                        row['family'] = fam
                    if len(text) // 4 >= big_tokens:
                        ids = set(distinctive(text))
                        row['unreferenced'] = None
                        if len(ids) >= 3:
                            pending.setdefault(key, []).append([row, ids, False])
                    rows.append((row, key, st[0], st[1][st[0]]))
        for item in (i for items in pending.values() for i in items):
            item[0]['unreferenced'] = None if not item[2] else True
        for row, key, epoch, n in rows:
            st = ctx[key]
            row['later_calls'] = st[1][epoch] - n
            row['bounded'] = st[0] > epoch
            out.append(row)
    return out
