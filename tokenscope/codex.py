"""Read-only OpenAI Codex session source (docs/codex.md).

Usage rows: one ``tokenscope.usage.v1`` event per model response, written through ``sdk.record_files`` as agent
``codex`` (idempotent on ``event_id``). Invariants: session files are only read; no prompt, reply, tool content, path,
cwd, git data, instruction text or account/user id is written anywhere; unreadable or unknown lines are skipped and
counted, errors never echo content. Plan-window percentages (``load_limits``) are read by `ingest codex`, never stored.
"""

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from . import capture, core, sdk, sources
from .claudecode import _epoch, _int, _lines, _s, combine, complete, listed_names, new_context, transcripts

try:  # Python 3.14+; older interpreters count archived .zst files as skipped instead of adding a dependency
    from compression import zstd
except ImportError:
    zstd = None

AGENT = 'codex'
KEEP = ('"session_meta"', '"turn_context"', '"token_usage_record"', '"token_count"', '"task_complete"',
        '"task_started"')
CHECKPOINT = 'codex-checkpoint.json'
MAX_EPOCH = 32503680000  # 3000-01-01; Windows gmtime fails a little past it, so later values are treated as absent
MAX_LIMIT_FILES = 50
PLAN = re.compile(r'[A-Za-z0-9_.-]{1,32}')
FIELDS = {'input_tokens': 'input_tokens', 'cached_input_tokens': 'cached_input_tokens',
          'cache_write_tokens': 'cache_write_input_tokens', 'output_tokens': 'output_tokens',
          'reasoning_tokens': 'reasoning_output_tokens'}


CAPTURE = 1  # in every checkpoint mark: files read before their totals were compared are read once more


class ReadError(Exception):
    """Reading Codex files failed (message is only the OSError class name)."""


def default_dir(arg=None):
    """Codex home: --codex-dir, else $CODEX_HOME, else ~/.codex."""
    return Path(arg) if arg else Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def session_files(codex_dir, skipped):
    """``sessions/**`` and ``archived_sessions/*``, plain ``*.jsonl`` and ``*.jsonl.zst`` (links and escapes not
    followed). Codex compresses older rollouts where they are."""
    root = Path(codex_dir)
    found = transcripts(root / 'sessions', skipped, ('.jsonl', '.jsonl.zst')) if (root / 'sessions').is_dir() else []
    if (root / 'archived_sessions').is_dir():
        found += [p for p in transcripts(root / 'archived_sessions', skipped, ('.jsonl', '.jsonl.zst'))
                  if p.parent == root / 'archived_sessions']
    return found


def _opener(path):
    if str(path).endswith('.zst'):
        return lambda p, encoding, errors: zstd.open(p, 'rt', encoding=encoding, errors=errors)
    return open


def _usage(u):
    """Mapped token fields of a Codex usage dict (absent -> None), or None when it holds no counts at all."""
    if type(u) is not dict:
        return None
    out = {k: _int(u.get(v)) for k, v in FIELDS.items()}
    return out if out['input_tokens'] is not None or out['output_tokens'] is not None else None


def _step(own, last, calls):
    """What the running total moved by since the `last` one and `calls` (usage dicts) do not account for: a shortfall, or None
    when the two cannot be compared. The total starts again from 0 in some files. It leaves out the request that compacts a
    session, so of several calls one may be more than it moved by; of one call alone that is a contradiction."""
    if last is not None and any(own[k] is not None and last[k] is not None and own[k] < last[k] for k in FIELDS):
        last = None
    moved = {k: own[k] if last is None else None if None in (own[k], last[k]) else own[k] - last[k] for k in FIELDS}
    lost = capture.shortfall(moved, calls)
    if lost is None and len(calls) > 1:
        for one in calls:
            lost = lost or capture.shortfall(moved, [one])
    return lost


def _scan(path, skipped, stats):
    """One session file as read: its usage records, the token_count lines no record stands for, the signature of every
    token_count that moved the running total, and the ids those paired with a record would have had. token_usage_record
    lines count. A token_count line describes the response of the record just before it, so it counts only when that
    record is absent (older builds) or the ledger would not take it. File order decides, not timestamps: they can be
    equal, out of order or missing."""
    state = {'provider': 'openai', 'model': None, 'turn': None, 'session': None, 'setup': {}}
    records, counts, seen, paired, ancestors = [], [], [], set(), set()
    last_total, covered, spare, done, reported = None, False, None, False, False
    own, since_step, missing, times = None, [], dict.fromkeys(capture.COUNTERS, 0), []
    try:
        for obj in _lines(path, skipped, KEEP, _opener(path)):
            kind, p = obj.get('type'), obj.get('payload')
            if type(p) is not dict:
                continue
            at = _epoch(obj.get('timestamp'))
            if at is not None:
                times = [min([at, *times[:1]]), max([at, *times[1:]])]
            if kind == 'session_meta':
                sid = _s(p.get('id')) or _s(p.get('session_id'))
                if state['session'] is None:
                    state['session'] = sid
                    ancestors.update((_s(p.get('forked_from_id')), _s(p.get('parent_thread_id'))))
                    if sdk.identifier(p.get('model_provider')):
                        state['provider'] = p['model_provider']
                    state['setup'] = {'agent_version': p.get('cli_version')}
                    if type(p.get('source')) is dict:
                        stats['subagent_threads'] += 1
                else:
                    ancestors.add(sid)  # a fork copies its parent's lines, this one included, after its own header
            elif kind == 'turn_context':
                state['model'] = _s(p.get('model')) or state['model']
                state['turn'] = _s(p.get('turn_id')) or state['turn']
                sandbox, plan = p.get('sandbox_policy'), p.get('collaboration_mode')
                state['setup'] = {**state['setup'], 'effort': p.get('effort'), 'permission_mode': p.get('approval_policy'),
                                  'sandbox': sandbox.get('type') if type(sandbox) is dict else None,
                                  'mode': plan.get('mode') if type(plan) is dict else None}
            elif kind == 'event_msg' and p.get('type') == 'task_started':
                state['setup'] = {**state['setup'], 'context_window': p.get('model_context_window')}
            elif kind == 'task_complete' or (kind == 'event_msg' and p.get('type') == 'task_complete'):
                done = done or p.get('error') is None
                if type(p.get('error')) is dict:
                    stats['failed_turns'] += 1
                    err = p['error'].get('codex_error_info')
                    stats['usage_limit_turns'] += err == 'usage_limit_exceeded'
            elif kind == 'token_usage_record':
                reported = True
                u = _usage(p.get('usage'))
                ts, rid = _epoch(obj.get('timestamp')), _s(p.get('response_id'))
                thread = _s(p.get('thread_id')) or _s(p.get('session_id')) or state['session']
                model, turn = _s(p.get('model')), _s(p.get('turn_id'))
                eid = _record_id(thread, rid) if rid and thread else None
                covered = bool(u is not None and eid) and _accepted(_event(
                    ts, eid, u, model or state['model'], thread, turn or state['turn'], state['provider'], Counter()))
                if covered:
                    since_step.append(u)
                spare = None if covered else eid  # a count standing in takes the record's id, so copies count once
                records.append((ts, u, thread, rid, model, turn, dict(state)))
            elif kind == 'event_msg' and p.get('type') == 'token_count':
                info = p.get('info')
                reported = reported or type(info) is dict
                total = info.get('total_token_usage') if type(info) is dict else None
                sums = _totals(total) if total != last_total else None
                if sums:
                    use = _usage(info.get('last_token_usage'))
                    if not covered and _countable(use, _epoch(obj.get('timestamp')), state):
                        since_step.append(use)
                    if own is not None or not ancestors - {None}:  # a fork's own total starts with its parent's use
                        step = _step(sums, own, since_step)
                        missing = missing and step and capture.plus(missing, step)
                    own, since_step = sums, []
                if type(info) is dict and type(info.get('last_token_usage')) is dict and total != last_total:
                    tot = _int(total.get('total_tokens')) if type(total) is dict else None
                    use = _usage(info['last_token_usage'])
                    if tot is not None and use is not None:
                        # no cache writes: a build that added the field may write 0 into the lines it copies
                        seen.append((tot, *(v for k, v in use.items() if k != 'cache_write_tokens')))
                        if covered and state['session']:
                            paired.add(_count_id(state['session'], tot))
                    if not covered:
                        counts.append((_epoch(obj.get('timestamp')), use, tot, dict(state), spare,
                                       len(seen) - 1 if tot is not None and use is not None else None))
                    covered, spare = False, None  # one record stands for one response
                last_total = total if total is not None else last_total
    except Exception:  # noqa: BLE001 - a corrupt .zst stream or similar: skip the rest of this file, never echo it
        skipped['unreadable_file'] += 1
    if done and not reported:  # a turn finished and no usage line was recognised: a format this reader does not know
        skipped['turns_without_usage_file'] += 1
    ancestors -= {None, state['session']}
    first, last = times or (None, None)
    if done and not reported:  # calls were made and none left a number
        captured = dict(missing=capture.UNSIZED, first=first, last=last)
    else:
        captured = dict(missing=missing, first=first, last=last) if own else None
    return {'session': state['session'], 'ancestors': ancestors, 'records': records, 'counts': counts, 'seen': seen,
            'paired': paired, 'captured': captured}


def _totals(total):
    """The counters of a running total, which may exceed what one call can hold (_int), or None without input and output."""
    if type(total) is not dict:
        return None
    out = {k: v if type(v := total.get(name)) is int and v >= 0 else None for k, name in FIELDS.items()}
    return None if None in (out['input_tokens'], out['output_tokens']) else out


def _countable(use, ts, state):
    """Whether a token_count line becomes a row of the ledger."""
    return bool(use and state['session']) and _accepted(_event(
        ts, _count_id(state['session'], 0), use, state['model'], state['session'], state['turn'], state['provider'], Counter()))


def _replayed(own, parent):
    """How many of ``own``'s leading signatures appear, in order, in ``parent``: the history a fork copied."""
    rest, n = iter(parent), 0
    for signature in own:
        if signature not in rest:  # consumes ``rest`` up to the match
            break
        n += 1
    return n


def _setup(raw, key):
    """The setup fields of an event from what ``_scan`` read; a value in another shape is left out."""
    return {k: core._integer(v) or None if k == 'context_window' else sdk.setup_word(k, v, key) for k, v in raw.items()}


def _file_events(path, skipped, stats, related, key):
    """``(events, paired, (session, captured))`` of one session file (before ``since`` and validation). ``related(session_id)`` gives the
    scans of the other files of that session: a fork's copy of its parent's token_count lines is the parent's usage,
    and a token_count that a copy of this session paired with a record is that record's response."""
    scan = _scan(path, skipped, stats)
    paired, replayed = set(scan['paired']), 0
    if scan['counts']:  # only a count with no record beside it can duplicate another file's response
        for other in related(scan['session']):
            paired |= other['paired']
        replayed = max((_replayed(scan['seen'], other['seen'])
                        for sid in scan['ancestors'] for other in related(sid)), default=0)
    events = []
    for ts, use, thread, rid, model, turn, st in scan['records']:
        if use is None or not rid or not thread:
            skipped['no_usage'] += 1
            continue
        # a line that a fork copied from its parent: the header and turn context it follows here are not the ones it was made under
        setup = _setup(st['setup'], key) if thread == st['session'] else {}
        events.append(_event(ts, _record_id(thread, rid), {**use, **setup}, model or st['model'], thread, turn or st['turn'],
                             st['provider'], skipped))
    for ts, use, total, st, eid, at in scan['counts']:
        if use is None or total is None or not st['session']:
            skipped['no_usage'] += 1
            continue
        if at is not None and at < replayed:
            skipped['fork_replay'] += 1
            continue
        use = {**use, **_setup(st['setup'], key)}
        events.append(_event(ts, eid or _count_id(st['session'], total), use, st['model'], st['session'], st['turn'],
                             st['provider'], skipped))
    return [e for e in events if e], paired, (scan['session'], scan['captured'])


def _record_id(thread, rid):
    return 'cx-' + hashlib.sha256(f'{thread}\n{rid}'.encode()).hexdigest()[:32]


def _count_id(session, total):
    """Id of a response known only from a token_count line: its session and running total."""
    return 'cx-' + hashlib.sha256(f'{session}\ntc\n{total}'.encode()).hexdigest()[:32]


def _accepted(event):
    """Whether the ledger would take this event."""
    try:
        return event is not None and bool(sdk.validate(event))
    except ValueError:
        return False


def _event(ts, event_id, use, model, session, turn, provider, skipped):
    if ts is None:
        skipped['bad_timestamp'] += 1
        return None
    return {'agent': AGENT, 'outcome': 'success', 'kind': 'main', 'provider': provider, 'event_id': event_id,
            'model': model, 'session_id': session, 'turn_id': turn, 'started_at': ts, **use}


# --- checkpoint (file path hash -> size, mtime) ----------------------------------------------------------------

def _checkpoint_path(home):
    return sdk.ledger_path(sources.hermes_home(home), AGENT).parent / CHECKPOINT


def _key(path, root):
    """Hash of the path relative to the Codex dir (posix form), so no absolute path or user name is derivable."""
    try:
        rel = Path(path).relative_to(root).as_posix()
    except ValueError:
        try:
            rel = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        except (OSError, ValueError):
            rel = Path(path).name  # never the absolute path: the name holds only the thread id and a timestamp
    return hashlib.sha256(rel.encode('utf-8', 'replace')).hexdigest()


def _load_checkpoint(home):
    try:
        data = json.loads(_checkpoint_path(home).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if type(data) is dict else {}


def _save_checkpoint(home, data):
    path = _checkpoint_path(home)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _merged(a, b):
    """Two files of one session: which calls either lost is not worked out, so the larger amount of each counter stays."""
    if a['missing'] is None or b['missing'] is None:
        missing = None
    else:
        missing = {k: None if None in (a['missing'][k], b['missing'][k]) else max(a['missing'][k], b['missing'][k]) for k in capture.COUNTERS}
    times = [[x[k] for x in (a, b) if x[k] is not None] for k in ('first', 'last')]
    return dict(missing=missing, first=min(times[0], default=None), last=max(times[1], default=None))


def ingest(codex_dir, home=None, since_days=None, dry_run=False, full=False, now=None):
    """Scan, map and (unless dry_run) record. Returns counts only. A file whose size and mtime match the checkpoint
    is skipped; the checkpoint is saved only after a successful write and never when ``since_days`` cut calls off."""
    now = now or time.time()
    since = now - since_days * 86400 if since_days else None
    skipped, stats, found = Counter(), Counter(), {}
    try:
        files = session_files(codex_dir, skipped)
    except OSError as exc:
        raise ReadError(type(exc).__name__) from None
    # the checkpoint holds only while the ledger does: not for one that was deleted, or that now keeps calls for longer
    old = _load_checkpoint(home) if not full and sdk.file_state(home, AGENT, now)[1] else {}
    old = {k: v for k, v in old.items() if type(v) is dict}  # an old/foreign checkpoint is just a full re-read
    new, paired, scans, named, captured = {}, set(), {}, defaultdict(list), {}
    key = sdk.setup_key(home, AGENT, dry_run)
    for path in files:  # Codex ends a rollout's name with its thread id: index every dash-separated ending
        parts = path.name.split('.', 1)[0].split('-')
        for i in range(len(parts)):
            named['-'.join(parts[i:])].append(path)

    def related(session, current):
        """The signatures and paired ids of the other files named for ``session``."""
        for other in named.get(session, ()):
            if other != current:
                if other not in scans:
                    scan = _scan(other, Counter(), Counter())
                    scans[other] = {'seen': scan['seen'], 'paired': scan['paired']}
                yield scans[other]

    for path in files:
        try:
            st = path.stat()
        except OSError:
            skipped['unreadable_file'] += 1
            continue
        mark = {'size': st.st_size, 'mtime_ns': st.st_mtime_ns, 'capture': CAPTURE}
        if old.get(_key(path, codex_dir)) == mark:
            stats['unchanged_files'] += 1
            new[_key(path, codex_dir)] = mark
            continue
        if str(path).endswith('.zst') and zstd is None:
            skipped['zst_unsupported'] += 1
            continue
        bad = skipped['unreadable_file']
        # read errors inside a file are counted as unreadable_file
        events, described, (session, own) = _file_events(path, skipped, stats, partial(related, current=path), key)
        if session and own:
            captured[session] = _merged(captured[session], own) if session in captured else own
        paired |= described
        for e in events:
            # one call per response, even across forked/archived copies; an unusable one never takes a usable one's place,
            # and a second usable one only fills what the first did not know
            had = found.get(e['event_id'])
            if had is None or not _accepted(had):
                found[e['event_id']] = e
            elif _accepted(e):
                found[e['event_id']] = combine(had, e)
        if skipped['unreadable_file'] == bad:  # an unreadable file is retried next run
            new[_key(path, codex_dir)] = mark
    events = [e for eid, e in found.items() if eid not in paired]  # another copy has this response's record
    if since is not None:
        kept = [e for e in events if e['started_at'] >= since]
        skipped['before_since'] = len(events) - len(kept)
        events = kept
    valid = []
    for e in events:
        try:
            sdk.validate(e)
            valid.append(e)
        except ValueError:
            skipped['rejected_invalid'] += 1
    out, upgraded, issues = {}, 0, []
    stored = sdk.ingest_files(AGENT, valid, home, out, skipped, full=since is None, dry_run=dry_run, now=now)
    if stored:  # some were already stored: fill what this read knows and the row does not
        try:
            upgraded = complete(stored, home)
        except (OSError, sqlite3.Error) as exc:  # the new rows are committed; the files are read again next run
            upgraded = None
            issues.append(f'upgrade skipped: {type(exc).__name__}')
    if captured and not dry_run:
        try:
            capture.save(sdk.ledger_path(sources.hermes_home(home), AGENT), captured, replace=not old, now=now)
        except (OSError, sqlite3.Error) as exc:
            issues.append(f'capture check not kept: {type(exc).__name__}')
    if not dry_run and since is None and not issues:
        _save_checkpoint(home, new)
    skipped = {k: v for k, v in sorted(skipped.items()) if v}
    return {'files': len(files), **out, 'upgraded': upgraded, 'skipped': skipped,
            **dict(sorted(stats.items())), 'capture': capture.summary(captured), 'dry_run': dry_run, **({'issues': issues} if issues else {})}


# --- tool results and session metadata (report time, in memory only) ---------------------------------------------

RESULT_KEEP = ('"session_meta"', '"response_item"', '"token_usage_record"', '"token_count"', '"compacted"',
               '"context_compacted"')
CALLS = ('function_call', 'custom_tool_call', 'local_shell_call')
OUTPUTS = ('function_call_output', 'custom_tool_call_output', 'local_shell_call_output')
SHELL_CALLS = frozenset({'shell', 'exec_command', 'shell_command', 'local_shell'})


def _rollouts(codex_dir, wanted):
    """Rollout files named for a wanted thread id, oldest name first, so a fork's parent comes before the fork."""
    found = []
    for path in session_files(codex_dir, Counter()):
        parts = path.name.split('.', 1)[0].split('-')
        if not (str(path).endswith('.zst') and zstd is None) and any('-'.join(parts[i:]) in wanted for i in range(len(parts))):
            found.append(path)
    return sorted(found, key=lambda p: p.name)


def _header(p):
    """cwd and the parent thread of one session_meta payload. Only a subagent thread has a parent: a fork does not."""
    source, parent = p.get('source'), None
    child = type(source) is dict and 'subagent' in source
    if child:
        sub = source['subagent']
        spawn = sub.get('thread_spawn') if type(sub) is dict else None
        parent = _s(spawn.get('parent_thread_id')) if type(spawn) is dict else None
        parent = parent or _s(p.get('parent_thread_id'))
    return {'cwd': _s(p.get('cwd')), 'parent': parent,
            'parent_known': parent is not None if child else source is not None}


def session_meta(codex_dir, wanted):
    """{thread id: dict(cwd, parent, parent_known)} from each wanted session's own header."""
    out = {}
    for path in _rollouts(codex_dir, wanted):
        try:
            for obj in _lines(path, Counter(), ('"session_meta"',), _opener(path)):
                p = obj.get('payload')
                if obj.get('type') == 'session_meta' and type(p) is dict:
                    sid = _s(p.get('id')) or _s(p.get('session_id'))
                    if sid in wanted:
                        source = p.get('source')
                        out.setdefault(sid, dict(_header(p), child=type(source) is dict and 'subagent' in source))
                    break  # the first is the file's own; later ones are a fork's copy of its parent
        except Exception:  # noqa: BLE001 - a corrupt .zst stream: this session stays unattributed
            pass
    return out


_CHILD = {}  # (directory, thread id) -> is a subagent's: a header never changes


def main_calls(codex_dir, sid):
    """Whether this thread is a chat and not a subagent's, by its own header; None when that header is not there. A
    Codex subagent is a thread of its own."""
    key = (str(codex_dir), sid)
    if key not in _CHILD:
        meta = session_meta(codex_dir, {sid}).get(sid)
        if meta is None:
            return None
        _CHILD[key] = meta['child']
    return not _CHILD[key]


_WINDOWS = {}  # rollout path -> ((size, mtime), {model: context window})


def context_windows(codex_dir, sid):
    """{model: context window} as Codex's own token_count lines of this thread recorded it."""
    out = {}
    for path in _rollouts(codex_dir, {sid}):
        try:
            st = path.stat()
            stamp, found = _WINDOWS.get(path, (None, None))
            if stamp != (st.st_size, st.st_mtime_ns):
                found, model = {}, None
                for obj in _lines(path, Counter(), ('"turn_context"', '"model_context_window"'), _opener(path)):
                    p = obj.get('payload')
                    if type(p) is not dict:
                        continue
                    info = p.get('info')
                    if obj.get('type') == 'turn_context':
                        model = _s(p.get('model')) or model
                    elif model and p.get('type') == 'token_count' and type(info) is dict and _int(info.get('model_context_window')):
                        found[model] = info['model_context_window']
                if len(_WINDOWS) >= 64:
                    _WINDOWS.clear()
                _WINDOWS[path] = ((st.st_size, st.st_mtime_ns), found)
            out.update(found)
        except Exception:  # noqa: BLE001 - a corrupt .zst stream: this thread's window stays unknown
            pass
    return out


def _output(v):
    """(text, images) of a tool output: a string, a list of content parts, or an object holding either. None when
    the shape is none of these: its size is then unknown, not 0."""
    if type(v) is dict:
        v = v['content'] if 'content' in v else v.get('output')
    if type(v) is str:
        return v, 0
    if type(v) is not list:
        return None
    return ('\n'.join(p['text'] for p in v if type(p) is dict and type(p.get('text')) is str),
            sum(type(p) is dict and 'image' in str(p.get('type')) for p in v))


def _call(p):
    """(tool, shell command family or None, input text) of a call item."""
    kind = p.get('type')
    name = 'local_shell' if kind == 'local_shell_call' else sources.tool_name(p.get('name'))
    space = _s(p.get('namespace'))
    if space and space.startswith('mcp__'):
        name = sources.tool_name(f'{space.rstrip("_")}__{name}')
    text = _s(p.get('arguments')) or _s(p.get('input')) or ''
    if name not in SHELL_CALLS:
        return name, None, text
    args = p.get('action')
    if kind == 'function_call':
        try:
            args = json.loads(text)
        except (ValueError, RecursionError):
            args = None
    command = (args.get('command') or args.get('cmd')) if type(args) is dict else None
    if type(command) is list and all(type(x) is str for x in command):
        shell = len(command) > 2 and command[1] in ('-c', '-lc')
        command = command[2] if shell else ' '.join(command)
    return name, sources.command_family(command), text or (command if type(command) is str else '')


def _results(path, wanted, since, big, stats, seen):
    """(thread id, result rows) of one rollout, or (None, []) when its thread is not wanted."""
    context, sid, uses, asked, done = sources.ToolContext(big), None, {}, set(), set()
    covered, last_total, responses, here = False, None, set(), set()

    def responded():
        context.call()
        asked.clear()  # an output recorded from here on follows the call that asked for it

    for obj in _lines(path, stats, RESULT_KEEP, _opener(path)):
        kind, p = obj.get('type'), obj.get('payload')
        if kind == 'compacted':
            context.compact()
            continue
        if type(p) is not dict:
            continue
        if kind == 'session_meta':
            if sid is None:
                sid = _s(p.get('id')) or _s(p.get('session_id'))
                if sid not in wanted:
                    return None, []
            elif (_s(p.get('id')) or _s(p.get('session_id'))) not in (None, sid):
                stats['copied_lines'] += 1  # a fork: its parent's lines follow
        elif kind == 'token_usage_record':
            rid = _s(p.get('response_id'))
            if rid not in responses:
                responses.add(rid)
                responded()
                covered = True
        elif kind == 'event_msg' and p.get('type') == 'token_count':
            info = p.get('info')
            total = info.get('total_token_usage') if type(info) is dict else None
            if total is not None and total != last_total:
                if not covered:
                    responded()
                covered, last_total = False, total
        elif kind == 'event_msg' and p.get('type') == 'context_compacted':
            context.compact()
        elif kind == 'response_item':
            what, cid = p.get('type'), _s(p.get('call_id'))
            if what == 'message' and p.get('role') == 'assistant' and type(p.get('content')) is list:
                context.later_text(' '.join(_s(c.get('text')) or '' for c in p['content'] if type(c) is dict))
            elif what in CALLS:
                name, family, text = _call(p)
                context.later_text(text)
                if cid:
                    uses[cid] = (name, family)
                    asked.add(cid)
            elif what in OUTPUTS:
                got = _output(p.get('output'))
                if got is None:
                    stats['unreadable_result'] += 1
                    continue
                if cid is not None:
                    if cid in done:
                        continue
                    done.add(cid)
                    key = (cid, hashlib.sha256(got[0].encode('utf-8', 'replace')).digest())
                    if key in seen:  # a fork or an archived copy repeats its parent's lines
                        continue
                    here.add(key)
                stats['images'] += got[1]
                ts = _epoch(obj.get('timestamp'))
                # an output with no call line of its own (seen in real rollouts) names its tool itself
                name, family = uses.get(cid) or (_call(p)[0], None)
                row = context.result(sid, name, got[0], ts, family=family,
                                     keep=since is None or (ts or 0) >= since)
                if row is not None and cid in asked:
                    row['skip'] = 1  # the next call counted is the one that made this call
    seen |= here
    return sid, context.close()


def load_tool_results(codex_dir, wanted, since=None, big_tokens=20_000, stats=None):
    """``(rows, read)``: one dict per tool output of the wanted threads, as ``sources.load_tool_results``, and the thread
    ids whose rollout was read. Codex has no whole-file read tool, so ``path`` is always None. Sizes are characters of
    the recorded output."""
    stats = Counter() if stats is None else stats
    paths = _rollouts(codex_dir, wanted)
    if since is not None:  # a file last written over a day before `since` cannot hold a result of the window
        recent = [p for p in paths if _written_since(p, since - 86400)]
        out, read = _read(recent, wanted, since, big_tokens, stats)
        if not stats['copied_lines']:
            return out, read
        stats.clear()  # a fork repeats its parent's results: the parent is read, so they are not counted twice
    return _read(paths, wanted, since, big_tokens, stats)


def _written_since(path, floor):
    try:
        return path.stat().st_mtime >= floor
    except OSError:
        return True  # opening it says what is wrong


def _read(paths, wanted, since, big_tokens, stats):
    out, read, seen = [], set(), set()
    for path in paths:
        bad = stats['unreadable_file']
        try:
            sid, rows = _results(path, wanted, since, big_tokens, stats, seen)
        except Exception:  # noqa: BLE001 - a corrupt .zst stream or similar: nothing from this file, never echo it
            continue
        if sid is not None and stats['unreadable_file'] == bad:
            read.add(sid)
            out += rows
    return out, read


# --- what each context held and what was loaded into it (report time, in memory only) ------------------------------

_CONTEXT_KEEP = ('"session_meta"', '"message"', '"additional_tools"', '"function_call"', '"custom_tool_call"', '"local_shell_call"',
                 '"reasoning"', '"agent_message"', '"compaction"', '"compacted"', '"context_compacted"', '"token_usage_record"',
                 '"token_count"')
# What a developer or user message part is: Codex says so since 0.149 (`content_item_kinds`); before, its opening does.
_PART_KINDS = (('host_skills.', 'skills'), ('agents_md.', 'memory_files'), ('memories.', 'memory_files'),
               ('tools.deferred_namespaces', 'tools'), ('model.base_instructions', 'base'), ('user.', None))
_OPENINGS = (('<skills_instructions>', 'skills'), ('# AGENTS.md instructions', 'memory_files'), ('<environment_context>', 'instructions'),
             ('<user_instructions>', 'instructions'), ('<recommended_plugins>', 'instructions'))
_SKILL_FILE = re.compile(r'([A-Za-z0-9_.-]+)[\\/]+SKILL\.md')
_MCP_NAME = re.compile(r'mcp__[A-Za-z0-9_-]+')
_MENTION = re.compile(r'\$([A-Za-z0-9_.:-]+)|<name>([A-Za-z0-9_.:-]+)</name>')  # how a user names a skill, and how Codex adds it


def _part_kind(role, said, text):
    """The kind of one message part, None for conversation."""
    if type(said) is str and said != 'unknown':
        return next((kind for start, kind in _PART_KINDS if said.startswith(start)), 'instructions')
    return next((kind for start, kind in _OPENINGS if text.startswith(start)), 'instructions' if role == 'developer' else None)


def _parts(p):
    """(kind, text) of every part of a developer or user message."""
    meta = p.get('internal_chat_message_metadata_passthrough')
    said = meta.get('content_item_kinds') if type(meta) is dict else None
    for i, c in enumerate(p['content'] if type(p.get('content')) is list else ()):
        text = (_s(c.get('text')) if type(c) is dict else None) or ''
        yield _part_kind(p.get('role'), said[i] if type(said) is list and i < len(said) else None, text), text


def _definitions(p, ts):
    """{name: definition} of an `additional_tools` item: functions, grouped in namespaces."""
    out = {}
    for space in p['tools'] if type(p.get('tools')) is list else ():
        if type(space) is not dict:
            continue
        inner = space.get('tools')
        for tool in inner if type(inner) is list else [space]:
            if type(tool) is dict:
                name = _call(dict(name=tool.get('name'), namespace=space.get('name') if type(inner) is list else None))[0]
                out[name] = dict(component='tool definitions', name=name, ts=ts, until=None, lasting=False,
                                 chars=len(json.dumps(tool, separators=(',', ':'), ensure_ascii=False)))
    return out


def _context(path, ctx, used):
    """Fill ``ctx`` and ``used`` from the rollout ``path`` (see ``claudecode.new_context``)."""
    start, base, headers, summed, answering, stats = ctx['start'], 0, 0, False, False, Counter()
    calls, folders, tools = [], {}, None

    def text_part(role, ts, p):
        for kind, text in _parts(p):
            if start['by'] is None and not answering and not (kind == 'base' and base):
                start['chars'] += len(text)
            if kind == 'base' and base or not text:
                continue  # the same text as in the header
            if kind is None:
                used.update(('skills', a or b) for a, b in _MENTION.findall(text))
                continue
            names = listed_names(text) if kind in ('skills', 'tools') else {}
            if kind == 'skills':
                for line in text.split('\n'):
                    name, folder = next(iter(listed_names(line)), None), _SKILL_FILE.search(line)
                    if name and folder:
                        folders.setdefault(folder.group(1), set()).add(name)
            ctx['loaded'].append(('instructions' if kind == 'base' else kind, ts, len(text), names))

    for obj in _lines(path, stats, _CONTEXT_KEEP, _opener(path)):
        kind, p, ts = obj.get('type'), obj.get('payload'), _epoch(obj.get('timestamp'))
        if type(p) is not dict or ts is None:
            continue
        what = p.get('type')
        if kind == 'session_meta':
            headers += 1
            if headers == 1:
                text = p.get('base_instructions')
                text = _s(text.get('text')) if type(text) is dict else _s(text)
                base = len(text or '')
                if base:
                    ctx['defined'].append(dict(component='system prompt', name=None, chars=base, ts=0, until=None, lasting=True))
                    start['chars'] += base
            if headers > 1 or p.get('forked_from_id'):
                start['sized'] = False  # a fork starts with its parent's history
        elif kind == 'compacted':
            ctx['compactions'].append(ts)
            summed = True
            history = p.get('replacement_history')
            for x in history if type(history) is list else ():
                if type(x) is dict and x.get('type') == 'message' and x.get('role') in ('developer', 'user'):
                    text_part(x['role'], ts, x)
                elif type(x) is dict and x.get('type') == 'additional_tools':
                    tools = _definitions(x, ts)
                    ctx['defined'] += tools.values()
        elif kind == 'event_msg' and what == 'context_compacted':
            if not summed:  # newer builds write both lines for one compaction
                ctx['compactions'].append(ts)
            summed = False
        elif kind == 'token_usage_record' or kind == 'event_msg' and what == 'token_count':
            info = p.get('info')
            if start['by'] is None and (kind == 'token_usage_record' or type(info) is dict and type(info.get('last_token_usage')) is dict):
                start['by'] = ts
                start['missing'] = [c for c, there in (('system prompt', base), ('tool definitions', tools)) if not there]
        elif kind != 'response_item':
            continue
        elif what == 'additional_tools':
            more = _definitions(p, ts)
            if start['by'] is None:
                start['chars'] += sum(d['chars'] for d in more.values())
            else:  # added to the prompt, not in place of the first ones: the next prompt grows by about their size
                ctx['changes'].append((ts, 'tool_set', dict(added=sorted(more.keys() - (tools or {}).keys()), removed=[])))
            tools = {**(tools or {}), **more}
            ctx['defined'] += more.values()
        elif what == 'message' and p.get('role') in ('developer', 'user'):
            content = p.get('content')
            if start['by'] is None and type(content) is list and any(type(c) is dict and 'image' in str(c.get('type')) for c in content):
                start['sized'] = False
            text_part(p['role'], ts, p)
        elif what in ('agent_message', 'compaction') and start['by'] is None:
            start['sized'] = False  # encrypted, or a summary without its text
        elif what in CALLS:
            answering = True
            name, _, text = _call(p)
            used.add(('tools', name))
            calls.append(text)
        else:
            answering = True  # the first response: logged before its own counters, and not in its prompt
    for text in calls:
        used.update(('skills', f) for f in _SKILL_FILE.findall(text))
        used.update(('tools', m) for m in _MCP_NAME.findall(text))  # called from inside the `exec` script
    used.update([('skills', name) for f in {n for k, n in used if k == 'skills'} for name in folders.get(f, ())])
    called = [n for k, n in used if k == 'tools']
    used.update([('tools', name) for k, _, _, names in ctx['loaded'] if k == 'tools' for name in names  # a namespace
                 if any(c.startswith(name.rstrip('_') + '__') for c in called)])
    ctx['complete'] = not any(stats[k] for k in ('corrupt_line', 'oversize_line', 'unreadable_file'))


def load_contexts(codex_dir, wanted):
    """``(contexts, used)`` of the wanted threads, as ``claudecode.load_contexts``: one thread is one context.

    Base instructions are in every header since 0.89 or earlier. Tool definitions are recorded only where Codex sends them
    as an `additional_tools` item (seen from 0.163, not with every model); elsewhere they are named as missing."""
    contexts, used = {}, {}
    for path in _rollouts(codex_dir, wanted):
        try:
            sid = next((_s(p.get('id')) or _s(p.get('session_id')) for o in _lines(path, Counter(), ('"session_meta"',), _opener(path))
                        if type(p := o.get('payload')) is dict and o.get('type') == 'session_meta'), None)
            if sid not in wanted or sid in contexts:
                continue
            ctx, names = new_context(sid), set()
            _context(path, ctx, names)
        except Exception:  # noqa: BLE001 - a corrupt .zst stream or similar: nothing from this file, never echo it
            continue
        contexts[sid], used[sid] = ctx, names
    return contexts, used


# --- plan windows (shown by ingest codex, never stored) ------------------------------------------------------------------

def _plan(v):
    return v if type(v) is str and PLAN.fullmatch(v) else None


def _label(minutes):
    return {300: '5h', 10080: 'weekly'}.get(minutes) or f'{minutes}m'


def _iso(epoch):
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    except (OverflowError, OSError, ValueError):  # out of the platform's range (Windows: past year 3000)
        return None


def load_limits(codex_dir, now=None):
    """The newest ``rate_limits`` snapshot Codex itself reported, or None. Files are read newest-mtime first and the
    search stops once no remaining file can hold a newer line. Percentages are Codex's, not TokenScope measurements."""
    now = now or time.time()
    found = []
    for path in session_files(codex_dir, Counter()):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            pass
    best = None
    for mtime, path in sorted(found, reverse=True)[:MAX_LIMIT_FILES]:
        if str(path).endswith('.zst') and zstd is None:
            continue
        try:
            for obj in _lines(path, Counter(), ('"rate_limits"',), _opener(path)):
                p = obj.get('payload')
                ts = _epoch(obj.get('timestamp'))
                if type(p) is dict and p.get('type') == 'token_count' and type(p.get('rate_limits')) is dict \
                        and ts is not None and 0 <= ts < MAX_EPOCH and (best is None or ts >= best[0]):
                    best = (ts, p['rate_limits'])
        except Exception:  # noqa: BLE001 - a file that fails midway still ends the search if it yielded limits
            pass
        if best:  # newest file that reports limits wins
            break
    if best is None:
        return None
    ts, rl = best
    windows = []
    for name in ('primary', 'secondary'):
        w = rl.get(name)
        pct = w.get('used_percent') if type(w) is dict else None
        if type(pct) not in (int, float) or not math.isfinite(pct):
            continue
        minutes, reset = _int(w.get('window_minutes')), w.get('resets_at')
        reset = reset if type(reset) in (int, float) and 0 <= reset < MAX_EPOCH else None
        windows.append({'window': _label(minutes) if minutes else name, 'used_percent': pct,
                        'resets_at': _iso(reset) if reset is not None else None,
                        'stale': reset is not None and reset < now, 'source': 'reported by Codex'})
    return {'at': _iso(ts), 'plan_type': _plan(rl.get('plan_type')), 'windows': windows}


def _limits_text(limits):
    parts = []
    for w in limits['windows']:
        reset = f" (resets {w['resets_at']}{', already passed: stale' if w['stale'] else ''})" if w['resets_at'] else ''
        parts.append(f"{w['window']} {w['used_percent']:g}% used{reset}")
    plan = f", plan {limits['plan_type']}" if limits['plan_type'] else ''
    return (f"Codex plan windows (reported by Codex at {limits['at']}{plan}; Codex's percentages, "
            f"not TokenScope measurements): " + ', '.join(parts))


def run(args):
    """CLI handler for ``tokenscope ingest codex``."""
    root = default_dir(args.codex_dir)
    try:
        out = ingest(root, args.home, args.since, args.dry_run, args.full)
    except ReadError as exc:  # fixed text only: never a path or content
        print(f'tokenscope ingest codex: could not read Codex files: {exc}', file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f'tokenscope ingest codex: could not write ledger: {type(exc).__name__}', file=sys.stderr)
        return 2
    except ValueError:  # an invalid TOKENSCOPE_MAX_BYTES / TOKENSCOPE_RETENTION_SECONDS setting; fixed text only
        print('tokenscope ingest codex: invalid TOKENSCOPE_MAX_BYTES or TOKENSCOPE_RETENTION_SECONDS setting',
              file=sys.stderr)
        return 3
    try:
        out['limits'] = load_limits(root)
    except (OSError, ValueError, OverflowError):
        out['limits'] = None
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    skips = ', '.join(f'{k} {v}' for k, v in out['skipped'].items()) or 'none'
    extra = ''.join(f', {k.replace("_", " ")} {out[k]}' for k in ('unchanged_files', 'subagent_threads', 'failed_turns',
                                                                  'usage_limit_turns') if out.get(k))
    print(f"files {out['files']}, calls {out['calls']}, written {out['written']}, duplicates {out['duplicates']}"
          f"{extra}, skipped: {skips}" + (' (dry run: nothing written)' if args.dry_run else '') + sdk.full_text(out))
    if out['capture']['sessions_compared']:
        print(capture.compared(AGENT, out['capture']))
    if out['limits']:
        print(_limits_text(out['limits']))
    return 0
