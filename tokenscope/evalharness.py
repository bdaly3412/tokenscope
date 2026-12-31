"""Regression eval harness: run a task suite against one configuration, then compare two runs.

`run` executes each attempt as a child process (no shell, stdout/stderr discarded unless --show-output), records pass/fail
in the outcome store (kind 'eval') and writes a manifest of ids, hashes, exit codes and times. Never stored: prompts,
responses, child output (but for the first line of a declared version command), env values (key + sha256 only). Cost per attempt is the ledger rows whose started_at lies in the
attempt's window: no rows, or a row without reported usage, is unknown (None), never 0, unless the task declares
"llm": false. Concurrent Hermes activity in the same home is attributed to the attempt. `compare` reports a measured
difference on this machine, association not proof; weighted units are a proxy, not billing.
"""

import contextlib
import datetime
import hashlib
import json
import math
import os
import re
import secrets
import select
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from statistics import median

from . import anomalies, attrib, capture, claims, experiment, latency, modelcaps, outcomes, pricing, sources
from .core import identifier, taskkill_tree
from .diagnose import DEFAULT_WEIGHTS, LABEL, usage_known
from .export import write_atomic
from .measure import UNBOUNDED, add, answered, bounds, claim_bounds, from_transcript, model_of, pct_range, pct_range_text, public, span_text

OK, REGRESSION, CONFIG, INCONCLUSIVE = 0, 1, 3, 4
MIN_N = 10  # attempts (or samples) per side before any verdict; below it the metric is inconclusive
PASS_THRESHOLD = 0.10  # absolute pass-rate drop that counts as material
VERSION_TRIES, VERSION_PAUSE = 3, 1.0  # how often a version command is tried, and the seconds between two tries
TOP = {'suite', 'config', 'tasks'}
TASK = {'id', 'cmd', 'check', 'cwd', 'timeout_s', 'repeats', 'llm'}
RUN_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.@+-]{0,127}', re.ASCII)  # a file name: no separators, ':' or leading '.'
NOTE = 'measured difference on this machine, association not proof; weighted units are a proxy, not billing'


class SuiteError(ValueError):
    pass


def _argv(v, name):
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
        raise SuiteError(f'{name}: expected a non-empty list of non-empty strings')
    if any('\0' in x for x in v):
        raise SuiteError(f'{name}: NUL character in argv')
    return v


def _task(t, seen):
    if not isinstance(t, dict) or set(t) - TASK:
        raise SuiteError(f'task: unknown keys {sorted(set(t) - TASK) if isinstance(t, dict) else t!r}')
    if not identifier(t.get('id')) or t['id'] in seen:
        raise SuiteError(f"task id {t.get('id')!r}: expected a unique identifier")
    seen.add(t['id'])
    _argv(t.get('cmd'), f"{t['id']}.cmd")
    if 'check' in t:
        _argv(t['check'], f"{t['id']}.check")
    if 'cwd' in t:
        c = t['cwd']
        if not (isinstance(c, str) and c) or '\0' in c or PureWindowsPath(c).anchor or PurePosixPath(c).is_absolute() \
                or '..' in re.split(r'[\\/]', c):
            raise SuiteError(f"{t['id']}.cwd: expected a relative path inside the suite directory")
    s = t.get('timeout_s', 600)
    if isinstance(s, bool) or not isinstance(s, (int, float)) or not math.isfinite(s) or s <= 0:
        raise SuiteError(f"{t['id']}.timeout_s: expected a number > 0")
    r = t.get('repeats', 1)
    if type(r) is not int or r < 1:
        raise SuiteError(f"{t['id']}.repeats: expected an integer >= 1")
    if not isinstance(t.get('llm', True), bool):
        raise SuiteError(f"{t['id']}.llm: expected true or false")


NO_INHERIT, child_env = outcomes.NO_INHERIT, outcomes.child_env  # approval-bypass filter (catalog rule 12)


def validate(s):
    """The suite dict if it is well formed; SuiteError otherwise. Unknown keys are rejected at every level."""
    if not isinstance(s, dict) or set(s) - TOP or not TOP <= set(s):
        raise SuiteError('suite: expected exactly the keys suite, config, tasks')
    if not identifier(s['suite']):
        raise SuiteError('suite: name must be an identifier')
    c = s['config']
    if not isinstance(c, dict) or set(c) - {'label', 'env', 'profiles'} or not identifier(c.get('label')):
        raise SuiteError('config: expected {"label": identifier, "env": {...}?, "profiles": [...]?}')
    check_profiles(c.get('profiles'), 'config.profiles')
    env = c.get('env', {})
    if not isinstance(env, dict) or any(not identifier(k) or not isinstance(v, str) for k, v in env.items()):
        raise SuiteError('config.env: expected {NAME: string}')
    if any('\0' in v for v in env.values()) or len({k.upper() for k in env}) != len(env):
        raise SuiteError('config.env: NUL in a value, or names that differ only by case')
    if any(k.upper() in NO_INHERIT for k in env):
        raise SuiteError('config.env: HERMES_YOLO_MODE cannot be set by a suite (it would skip Hermes approvals)')
    if not isinstance(s['tasks'], list) or not s['tasks']:
        raise SuiteError('tasks: expected a non-empty list')
    seen = set()
    for t in s['tasks']:
        _task(t, seen)
    return s


def check_profiles(p, where):
    """None, or a non-empty list of profile names: only those profiles' ledgers count towards an attempt's cost."""
    if p is not None and (not isinstance(p, list) or not p or any(not (isinstance(n, str) and identifier(n)) for n in p)):
        raise SuiteError(f'{where}: expected a non-empty list of profile names')


def suite_hash(s):
    """sha256 of the canonical suite minus `config`: two runs differing only in configuration share it."""
    body = json.dumps({k: v for k, v in s.items() if k != 'config'}, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(body.encode()).hexdigest()


def load_suite(path):
    try:
        return validate(json.loads(Path(path).read_text(encoding='utf-8')))
    except (OSError, ValueError) as e:  # SuiteError and JSONDecodeError are ValueErrors
        raise SuiteError(f'{path}: {e}') from None


# ---- running ---------------------------------------------------------------------------------------------------------

def _kill(proc):
    """Best effort: the child and its descendants (own process group on POSIX, taskkill /T on Windows)."""
    try:
        if os.name == 'posix':
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            taskkill_tree(proc.pid)
    except (OSError, subprocess.TimeoutExpired):
        pass
    proc.kill()


def _wait(proc, timeout):
    """proc.wait(timeout), which until Python 3.15 only looks every 50 ms on POSIX: an attempt then seems to last up to 50 ms longer than it did.
    Linux tells at once when a process has ended."""
    end = time.monotonic() + timeout
    with contextlib.suppress(AttributeError, OSError):  # no pidfd_open on this system: wait() below does it all
        fd = os.pidfd_open(proc.pid)
        try:
            ended = select.poll()
            ended.register(fd, select.POLLIN)
            ended.poll(min(timeout * 1000, 2 ** 31 - 1))
        finally:
            os.close(fd)
    return proc.wait(max(0, end - time.monotonic()))


def _exec(argv, cwd, env, timeout, show):
    """(exit code or None, reason or None): reason is 'timeout' or 'cannot_run' when no exit code exists."""
    out = None if show else subprocess.DEVNULL
    group = dict(start_new_session=True) if os.name == 'posix' else dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL, **group)
    except OSError:
        return None, 'cannot_run'
    try:
        return _wait(proc, timeout), None
    except subprocess.TimeoutExpired:
        _kill(proc)
        proc.wait()
        return None, 'timeout'
    except BaseException:  # Ctrl-C: do not leave the attempt running
        _kill(proc)
        with contextlib.suppress(BaseException):
            proc.wait(5)  # reap it (no zombie on POSIX); never block the interrupt for long
        raise


def attempt(task, base, env, show):
    """Run cmd, then check only if cmd exited 0. Pass = check (or, without one, cmd) exited 0."""
    cwd, t = str((base / task['cwd']).resolve()) if 'cwd' in task else str(base), task.get('timeout_s', 600)
    start = time.time()
    code, why = _exec(task['cmd'], cwd, env, t, show)
    check, checking = None, None
    if why is None and code == 0 and 'check' in task:
        checking = time.time()
        check, why = _exec(task['check'], cwd, env, t, show)
        passed = why is None and check == 0
        why = why or (None if passed else 'check_failed')
    else:
        passed = why is None and code == 0
        why = why or (None if passed else 'cmd_failed')
    end = time.time()  # check_s: the part of ended_at - started_at that the check took, 0 when no check ran
    return dict(task=task['id'], passed=passed, reason=why or 'passed', started_at=start, ended_at=end,
                check_s=0.0 if checking is None else round(max(0.0, end - checking), 3), exit_code=code, check_exit_code=check)


def agent_version(argv, cwd, env):
    """First line that the user's version command prints, or None when it failed or printed nothing VERSION_TRIES times in a row. It
    calls no model, and the attempt it is about is paid for, so one bad moment of the machine must not leave its version unknown."""
    for n in range(VERSION_TRIES):
        if n:
            time.sleep(VERSION_PAUSE)
        try:
            r = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        lines = r.stdout.decode('utf-8', 'replace').strip().splitlines()
        if r.returncode == 0 and lines:
            return lines[0].strip()[:200]
    return None


def fault(a):
    """Did the machine or the provider stop this attempt before the agent's first answer? True: its command could not start, or
    failed without an answered call. False: a call was answered, or it passed. None: cannot tell, because calls may be missing, or
    it timed out or ended normally without a recorded one."""
    c = a['cost']
    if a['reason'] == 'cannot_run' and a['exit_code'] is None:
        return True
    if c['calls'] or a['passed']:
        return False
    silent = c['status'] == 'known' or c['reason'] in ('no ledger rows in the window', 'only failed calls, which reported no usage')
    return True if silent and a['exit_code'] and 'capture_gap' not in c else None


def _tokens(rows):
    """Token sums of one attempt. A field any row did not report is None, never a partial sum."""
    def total(key):
        vals = [r.get(key) for r in rows]
        return None if None in vals else sum(vals)
    return dict(input_tokens=total('input_tokens'), output_tokens=total('output_tokens'),
                cache_read_tokens=total('cached_input_tokens'), cache_write_tokens=total('cache_write_tokens'))


def _evidence(rows, meta):
    """What the attempt's calls show about how it ran, for checking that an arm got its treatment and one model: models seen
    ('unknown' for a call that names none), prompt size of the first main call and the largest one, and recorded context
    compressions. None is unknown: no call, a size that was not reported, or calls of an agent other than Hermes, whose
    compressions are not recorded."""
    sizes = [r.get('input_tokens') for r in sorted(rows, key=lambda r: r['started_at']) if r.get('kind', 'main') == 'main' and answered(r)]
    return dict(models=sorted({model_of(r, meta) or 'unknown' for r in rows}), first_prompt_tokens=sizes[0] if sizes else None,
                peak_prompt_tokens=max(sizes) if sizes and None not in sizes else None,
                compressions=None if not rows or any(from_transcript(r.get('event_id')) or str(r.get('profile')).startswith('agent:') for r in rows) else
                sum(r.get('aux_task') == 'compression' and r.get('outcome') != 'failed' for r in rows))


def _by_model(rows, meta, mult, caps):
    """The units of an attempt per model before its multiplier, so that pricing.align can price them again. A call that names no model
    has None. `weighted` is what the calls of known usage used, None when there are none; `most` None has no upper end."""
    of = {}
    for r in rows:
        of.setdefault(model_of(r, meta), []).append(r)
    out = []
    for model, rs in sorted(of.items(), key=lambda kv: kv[0] or ''):
        least, most = add(claim_bounds(r, DEFAULT_WEIGHTS, 1.0, modelcaps.resolve(caps or {}, model)[0]) for r in rs)
        known = [bounds(r, DEFAULT_WEIGHTS)[0] for r in rs if usage_known(r)]
        out.append(dict(model=model, multiplier=attrib._multiplier(model, mult), weighted=round(sum(known), 3) if known else None,
                        least=round(least, 3), most=None if most == UNBOUNDED else round(most, 3)))
    return out


# How attempt cost was attributed; recorded in every manifest so experiments never mix methods. Manifests without the
# key were priced by time window alone (before 2026-12-21).
ATTRIBUTION = 'scoped-v1'


def preexisting(sid, lo, meta, profile=None):
    """True when session `sid` (or any ancestor in its delegation chain) started before `lo`: it cannot belong to an
    attempt that started at `lo`. None when no start time is known for it (rows then count by time window only).
    A Claude Code subagent id '<session>:<agent>' is looked up by its session part. `profile`: whose session it is, when several
    use the id; a parent is in the state.db that names it."""
    seen, cur, known = set(), sid, False
    while isinstance(cur, str) and cur not in seen:
        seen.add(cur)
        part = cur.split(':', 1)[0]
        m = meta.get((profile, cur)) or meta.get(cur) or meta.get((profile, part)) or meta.get(part)
        if not m:
            break
        if isinstance(m.get('started'), (int, float)):
            known = True
            if m['started'] < lo:
                return True
        cur, profile = m.get('parent'), m.get('profile')
    return False if known else None


def scoped(rows, lo, hi, meta, key='session_id', ts='started_at'):
    """Rows inside [lo, hi] split into (kept, excluded, unscoped): excluded rows come from sessions that started before
    the attempt (another agent running at the same time, for example the one driving the experiment); unscoped rows
    have no known session start and are kept on the time window alone."""
    kept, excluded, unscoped = [], [], 0
    for r in rows:
        if not (isinstance(r.get(ts), (int, float)) and lo <= r[ts] <= hi):
            continue
        p = preexisting(r.get(key), lo, meta, r.get('profile'))
        if p:
            excluded.append(r)
            continue
        unscoped += p is None
        kept.append(r)
    return kept, excluded, unscoped


def exposure_evidence(home, attempt, declaration, profiles=None, tool_rows=None, meta=None):
    """Capture the two metadata-only treatment observations for this attempt now.

    Scope tool results like cost: the arm's profiles, attempt window and no
    sessions that started before it. Never retain tool result rows, arguments,
    command text, session IDs or message contents in the eval manifest.
    """
    try:
        rows = sources.load_tool_results(home, only=profiles, since=attempt['started_at'] - 1, strict=True) if tool_rows is None else tool_rows
        meta = sources.load_sessions(home, strict=True) if meta is None else meta
    except (OSError, sqlite3.Error):
        # Observation failure must not lose a completed attempt or become a zero.
        return None
    win, _, _ = scoped(rows, attempt['started_at'], attempt['ended_at'], meta, key='session', ts='ts')
    tools, families = set(declaration.get('tools', [])), set(declaration.get('families', []))
    return dict(declaration_sha256=exposure_hash(declaration), covered=bool(win),
                with_marker=any(r.get('tool') in tools or r.get('family') in families for r in win))


def exposure_hash(declaration):
    """Bind a saved observation to the exact marker declaration, not a later edit."""
    return hashlib.sha256(json.dumps(declaration, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def saved_exposure(attempt, declaration):
    """A missing, malformed or differently scoped saved observation is unknown."""
    evidence = attempt.get('exposure_evidence')
    if (not isinstance(evidence, dict) or set(evidence) != {'declaration_sha256', 'covered', 'with_marker'}
            or evidence['declaration_sha256'] != exposure_hash(declaration)
            or type(evidence['covered']) is not bool or type(evidence['with_marker']) is not bool
            or (evidence['with_marker'] and not evidence['covered'])):
        return None
    return evidence


def window_cost(a, rows, failed, meta, mult, llm=True, caps=None, gaps=None):
    """Cost block of one attempt from ledger `rows` (answered) with a.started_at <= started_at <= a.ended_at, minus
    rows of sessions that started before the attempt (`excluded_calls`; see `scoped`). status 'known' with weighted
    units, or 'unknown' with a reason and weighted None. llm=False declares zero. `failed` attempts are paid for too: one
    with reported usage is in `weighted`; one without is counted in `failed_unknown_calls`. `weighted_bounds` = [least, most]
    the attempt can have used, for a comparison: measure.claim_bounds of every call, most = None without an upper end. `gaps`
    (capture.load): what the source of its sessions counted and stored no call for, or of a session without calls that began in
    the attempt. It is in the most, and in `capture_gap` (None without a known size), never in `weighted`."""
    lo, hi = a['started_at'], a['ended_at']
    inw, out, unscoped = scoped(rows, lo, hi, meta)
    lost = scoped(failed, lo, hi, meta)[0]
    block = dict(calls=len(inw), failed_calls=len(lost), ttfc_s=[], excluded_calls=len(out),
                 unscoped_calls=unscoped, transcript_calls=sum(from_transcript(r.get('event_id')) for r in inw + lost),
                 by_model=_by_model(inw + lost if llm else [], meta, mult, caps), **_evidence(inw + lost, meta))
    if not llm:
        return dict(block, status='known', reason='declared no llm', weighted=0.0, weighted_bounds=[0.0, 0.0], unknown_calls=0,
                    input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
    least, most = add(claim_bounds(r, DEFAULT_WEIGHTS, attrib._multiplier(model_of(r, meta), mult), modelcaps.resolve(caps or {}, model_of(r, meta))[0])
                      for r in inw + lost) if inw or lost else (0.0, UNBOUNDED)
    here, elsewhere = ({(r.get('profile'), r.get('session_id')) for r in rs} for rs in (inw + lost, out))
    more = [m for k, (m, first, _) in (gaps or {}).items() if k in here or k not in elsewhere and lo <= first <= hi]
    if more:
        beyond = sum(more)
        most += beyond
        block['capture_gap'] = None if beyond == UNBOUNDED else round(beyond, 3)
    block['weighted_bounds'] = [round(least, 3), None if most == UNBOUNDED else round(most, 3)]
    unknown = [r for r in inw if not usage_known(r)]
    blank = dict(weighted=None, input_tokens=None, output_tokens=None, cache_read_tokens=None, cache_write_tokens=None)
    if not inw and not any(map(usage_known, lost)):
        why = ('only failed calls, which reported no usage' if lost else
               'every ledger row in the window belongs to a session that started before the attempt' if out
               else 'no ledger rows in the window')
        return dict(block, status='unknown', reason=why, unknown_calls=0, **blank)
    if unknown:
        return dict(block, status='unknown', reason='usage not reported', unknown_calls=len(unknown), **blank)
    ws = [attrib.weighted_or_none(r, DEFAULT_WEIGHTS, mult, meta) for r in inw]
    if None in ws:
        return dict(block, status='unknown', reason='weight unknown', unknown_calls=ws.count(None), **blank)
    paid = [x for r in lost if (x := attrib.weighted_or_none(r, DEFAULT_WEIGHTS, mult, meta)) is not None]
    blind, w = len(lost) - len(paid), sum(ws) + sum(paid)
    return dict(block, status='known', reason='ledger rows', weighted=round(w, 3), unknown_calls=0,
                failed_unknown_calls=blind, weighted_max=block['weighted_bounds'][1],
                **_tokens(inw + [r for r in lost if usage_known(r)]))


def _first_chunks(lat, lo, hi, meta=None):
    """([seconds to first chunk], streamed answers whose first chunk was not recorded or makes no sense)."""
    out, missing = [], 0
    for r in scoped(lat, lo, hi, meta or {})[0]:
        if answered(r):
            status, ttfc, _ = latency.classify(r)
            if status in ('ok', 'retried') and ttfc is not None:
                out.append(round(ttfc, 4))
            else:
                missing += status != 'not_streamed'
    return out, missing


def attach_costs(home, attempts, llm_of, since, profiles=None, priced=None):
    """Fill attempts[i]['cost'] from the ledgers (loaded once, read-only): every profile, or only `profiles`. Running
    the arm in its own profile and naming it here is the strongest guard against counting someone else's calls. `priced`, a dict, receives the pricing.record of these costs."""
    every = sources.load_attempts(home, only=profiles, since=since)  # failed auxiliary calls too: they were paid for
    rows, failed = [r for r in every if answered(r)], [r for r in every if not answered(r)]
    lat = sources.load_latency_rows(home, only=profiles, since=since)
    meta, mult = sources.load_sessions(home), pricing.usable(sources.load_config(home).get('multipliers'))
    lost, caps = sources.unreadable(home, profiles, since), modelcaps.load(home)
    cut = capture.deleted(home, profiles or [name for name, _ in sources.profile_dirs(home)], min(a['started_at'] for a in attempts), meta)
    gaps = {k: v for k, v in capture.load(home, every, mult).items() if not profiles or k[0] in profiles}
    for a in attempts:
        c = a['cost'] = window_cost(a, rows, failed, meta, mult, llm_of[a['task']], caps, gaps)
        if lost and llm_of[a['task']]:  # its calls may be in the ledger that was skipped
            c.update(status='unknown', weighted=None, weighted_bounds=[c['weighted_bounds'][0], None],
                     reason=f"the ledger of {', '.join(lost)} could not be read")
        elif llm_of[a['task']] and capture.gone_before(cut, cut, a['started_at'], a['ended_at']) is not None:
            c.update(status='unknown', weighted=None, weighted_bounds=[c['weighted_bounds'][0], None],
                     reason='calls of this time are no longer all stored')
        c['ttfc_s'], c['ttfc_missing'] = _first_chunks(lat, a['started_at'], a['ended_at'], meta)
    first, last = min(a['started_at'] for a in attempts), max(a['ended_at'] for a in attempts)
    if priced is not None:
        priced.update(pricing.record(mult, {r['profile'] for r in every if first <= r['started_at'] <= last}))
    return capture.beside(home, {r['profile'] for r in every if first <= r['started_at'] <= last}
                          | {p for p, _ in capture.within(gaps, capture.OWN_TOTALS, first, last)}, since)


def _utc(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def eval_dir(home):
    return Path(home) / 'tokenscope' / 'eval'


def _manifest_path(home, run_id):
    """<eval dir>/<run_id>.json; ValueError unless run_id is a plain file name that stays in the eval dir."""
    if not (isinstance(run_id, str) and RUN_ID.fullmatch(run_id) and '..' not in run_id
            and not run_id.lower().endswith('.json') and identifier(run_id)):  # '.json' would be read as a path
        raise ValueError(f'run id {run_id!r}: expected letters, digits and _.@+- (no separators, no leading dot)')
    path = (eval_dir(home) / f'{run_id}.json').resolve()
    if path.parent != eval_dir(home).resolve():
        raise ValueError(f'run id {run_id!r} escapes the eval directory')
    return path


def run_suite(home, suite_path, label=None, run_id=None, show=False, extra_env=None, profiles=None, exposure=None, version_cmd=None):
    """Run every attempt sequentially, record outcomes, write and return the manifest. SuiteError/ValueError/
    FileExistsError for bad input (before anything runs); OSError when the store cannot be written.
    `extra_env` ({NAME: str}, e.g. a compression arm) is merged over config.env and hashed into the manifest the same way.
    `profiles` overrides config.profiles. `exposure` is an optional validated compression arm marker declaration;
    its metadata-only observation is saved immediately after each LLM attempt. `version_cmd` (argv) prints the agent's version: run before each LLM attempt and
    saved as its `agent_version`."""
    suite = load_suite(suite_path)
    profiles = profiles if profiles is not None else suite['config'].get('profiles')
    check_profiles(profiles, 'profiles')
    label = label or suite['config']['label']
    run_id = run_id or f"{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"
    if not identifier(label):
        raise ValueError('label must be an identifier')
    path = _manifest_path(home, run_id)
    if path.exists():
        raise FileExistsError(run_id)
    # A reused id would fail at the first record, after an attempt was wasted; a corrupt store fails here (exit 3),
    # before any attempt runs. Attempts of run 'r1.x' carry label run=r1.x, so they do not block run 'r1'.
    tasks = outcomes.load_store(home)[0] if outcomes.store_path(home).is_file() else []
    if any(t['id'].startswith(f'{run_id}.') and (t.get('labels') or {}).get('run', run_id) == run_id for t in tasks):
        raise FileExistsError(run_id)
    extra_env = extra_env or {}
    cfg_env = {**suite['config'].get('env', {}), **extra_env}
    if any(not identifier(k) or not isinstance(v, str) or '\0' in v for k, v in extra_env.items()) \
            or len({k.upper() for k in cfg_env}) != len(cfg_env):
        raise SuiteError('extra env: expected {NAME: string} without NUL, and no names that differ only by case from config.env')
    if any(k.upper() in NO_INHERIT for k in extra_env):
        raise SuiteError('extra env: HERMES_YOLO_MODE cannot be set (it would skip Hermes approvals)')
    env = {**child_env(), **cfg_env}
    base, started, attempts, n = Path(suite_path).resolve().parent, time.time(), [], {}
    for task in suite['tasks']:
        for _ in range(task.get('repeats', 1)):
            n[task['id']] = n.get(task['id'], 0) + 1
            version = {'agent_version': agent_version(version_cmd, base, env)} if version_cmd and task.get('llm', True) else {}
            a = dict(attempt(task, base, env, show), **version)
            a['attempt'] = n[task['id']]
            if exposure is not None and task.get('llm', True):
                a['exposure_evidence'] = exposure_evidence(home, a, exposure, profiles)
            attempts.append(a)
            outcomes.record_outcome(home, f"{run_id}.{a['task']}.{a['attempt']}", a['passed'], kind='eval', start=a['started_at'],
                                    end=a['ended_at'], labels=dict(suite=suite['suite'], run=run_id, task=a['task'],
                                                                  attempt=str(a['attempt']), config=label))
    ended, priced = time.time(), {}
    captured = attach_costs(home, attempts, {t['id']: t.get('llm', True) for t in suite['tasks']}, started, profiles, priced)
    for a in attempts:
        if a['cost']['reason'] != 'declared no llm':
            a['fault'] = fault(a)
    m = dict(version=1, run_id=run_id, suite=suite['suite'], suite_sha256=suite_hash(suite), label=label,
             attribution=ATTRIBUTION, **({'profiles': profiles} if profiles else {}),
             env={k: hashlib.sha256(v.encode()).hexdigest() for k, v in sorted(cfg_env.items())},
             started_at=started, ended_at=ended, started=_utc(started), ended=_utc(ended), capture=captured, pricing=priced, attempts=attempts)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(path, json.dumps(m, indent=2) + '\n')
    return m


# ---- comparing -------------------------------------------------------------------------------------------------------

def load_manifest(home, ref):
    """Manifest from a path or a run id under <home>/tokenscope/eval. SuiteError when missing or malformed."""
    try:
        is_path = any(c in ref for c in '/\\') or ref.endswith('.json')
        p = Path(ref) if is_path else _manifest_path(home, ref)
        m = json.loads(p.read_text(encoding='utf-8'))
        _check_manifest(m)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SuiteError(f'{ref}: not a readable eval manifest ({type(e).__name__})') from None
    return m


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _check_manifest(m):
    """ValueError unless every field compare and list read has the right type."""
    ok = m['version'] == 1 and all(isinstance(m[k], str) for k in ('run_id', 'label', 'suite', 'suite_sha256', 'started'))
    ok = ok and _num(m['started_at']) and isinstance(m['attempts'], list) and m['attempts']
    ok = ok and ('pricing' not in m or pricing.valid(m['pricing']))
    for a in m['attempts'] if ok else ():
        c = a['cost']
        ok = ok and isinstance(a['task'], str) and isinstance(a['passed'], bool) and _num(a['started_at']) and _num(a['ended_at'])
        ok = ok and isinstance(c, dict) and c['status'] in ('known', 'unknown') and isinstance(c['ttfc_s'], list) and all(map(_num, c['ttfc_s']))
        ok = ok and (c['status'] != 'known' or _num(c['weighted']))
        b = c.get('weighted_bounds', [0, None])  # absent in manifests written before it existed
        ok = ok and isinstance(b, list) and len(b) == 2 and _num(b[0]) and (b[1] is None or _num(b[1]) and b[0] <= b[1])
        ok = ok and ('by_model' not in c or pricing.whole(c['by_model']))
    if not ok:
        raise ValueError('malformed manifest')


def _verdict(lo, hi, point, thr, n, bad_when_up):
    """regression | improvement | no detectable change | inconclusive for a difference with interval (lo, hi).
    Material = |point| >= thr. Interval excludes 0 and material -> regression/improvement; material but the interval
    spans 0 or too few samples -> inconclusive; otherwise no detectable change
    (which includes a change below the threshold)."""
    if n < MIN_N:
        return 'inconclusive'
    up, down, material = lo > 0, hi < 0, abs(point) >= thr - 1e-12  # 0.9 - 1.0 is a little under 0.1
    if (up or down) and material:
        return 'regression' if up == bad_when_up else 'improvement'
    if material and not (up or down):
        return 'inconclusive'
    return 'no detectable change'


def pass_rate(base, head):
    kb, kh = sum(a['passed'] for a in base), sum(a['passed'] for a in head)
    nb, nh = len(base), len(head)
    lo, hi = anomalies.newcombe(kh, nh, kb, nb)
    d = kh / nh - kb / nb
    return dict(metric='pass_rate', base=kb / nb, head=kh / nh, base_n=nb, head_n=nh, difference=round(d, 4),
                interval95=[round(lo, 4), round(hi, 4)], verdict=_verdict(lo, hi, d, PASS_THRESHOLD, min(nb, nh), False))


def _mean_diff(xs_base, xs_head):
    """Bootstrap (experiment.bootstrap, 90%) of the mean difference head - base as a share of the base mean, over samples that
    were all measured. What was not measured is the caller's to set against the verdict."""
    nb, nh = len(xs_base), len(xs_head)
    out = dict(base_n=nb, head_n=nh, unknown_excluded=[0, 0], base_median=_med(xs_base), head_median=_med(xs_head))
    if min(nb, nh) < MIN_N:
        return dict(out, verdict='inconclusive', relative_change=None, interval90=None)
    sb, sh = [(x, 1) for x in xs_base], [(x, 1) for x in xs_head]
    mb = sum(xs_base) / nb
    if mb == 0:
        return dict(out, verdict='no detectable change' if not any(xs_head) else 'inconclusive', relative_change=None, interval90=None)
    diff, lo, hi = experiment.bootstrap(sb, sh)
    r = lambda v: round(v / mb, 4)
    return dict(out, verdict=_verdict(lo, hi, diff / mb, experiment.THRESHOLD, min(nb, nh), True),
                relative_change=r(diff), interval90=[r(lo), r(hi)])


def _med(xs):
    return round(median(xs), 4) if xs else None


def cost_bounds(cost):
    """(least, most) an attempt can have used. A manifest from before `weighted_bounds` says nothing about calls of unknown
    size: its `weighted_max` came from the calls being compared, which docs/measurement.md does not allow."""
    if 'weighted_bounds' in cost:
        least, most = cost['weighted_bounds']
        return least, UNBOUNDED if most is None else most
    if cost['status'] != 'known':
        return 0.0, UNBOUNDED
    return cost['weighted'], UNBOUNDED if cost.get('failed_unknown_calls', cost.get('failed_calls')) else cost['weighted']


def _cost_verdict(ub, uh, short=0):
    """(verdict, reason or None) for units (least, most, count): every attempt, whether or not its cost is known. A direction
    comes from claims.cheaper, with every missing number against it; with a missing number and no direction nothing is
    concluded, not even "no change". `short`: how many attempts have a capture gap (window_cost)."""
    t = experiment.THRESHOLD
    if min(len(ub), len(uh)) < MIN_N:
        return 'inconclusive', f'fewer than {MIN_N} attempts on a side'
    if experiment._cheaper(ub, uh, t):
        return 'improvement', None
    if experiment._cheaper(uh, ub, t / (1 + t)):  # a rise of t over base is a fall of t / (1 + t) from head
        return 'regression', None
    missing = sum(lo != hi for lo, hi, _ in ub + uh)
    if missing:
        return 'inconclusive', f'{missing} attempts include ' + ('use that their source counted and stored no call for' if short == missing
                                                                 else 'calls whose usage is not known')
    if not all(sum(n for *_, n in u) for u in (ub, uh)):
        return 'inconclusive', 'no accepted attempt on a side: its cost per accepted attempt is undefined'
    w = claims.worst_case(ub, uh, reps=experiment._reps(ub, uh))
    if w is None:  # the base cost nothing
        return ('inconclusive', 'the base used nothing') if any(hi for _, hi, _ in uh) else ('no detectable change', None)
    v = _verdict(w[2], w[3], w[1] / w[0], t, len(ub), True)
    return (v, None) if v == 'no detectable change' else ('inconclusive', 'the difference is large but its interval includes 0')


def recorded_differently(ab, ah):
    """experiment.recorded_differently for two lists of attempts. None also for manifests that do not say (older ones)."""
    costs = [[a['cost'] for a in x] for x in (ab, ah)]
    if not all('transcript_calls' in c for x in costs for c in x):
        return None
    return experiment.recorded_differently(*((sum(c['transcript_calls'] for c in x), sum(c['calls'] + c['failed_calls'] for c in x)) for x in costs),
                                           names=('in the base', 'in the other'))


def _cost_metric(ab, ah, accepted=False, unlike=None):
    """Weighted units per attempt, or per accepted attempt (everything the run used, rejected attempts included). `unlike`: why the two
    sides were not priced alike (pricing.align), which leaves the figures and no verdict."""
    ub, uh = ([(*cost_bounds(a['cost']), a['passed'] if accepted else 1) for a in x] for x in (ab, ah))
    kb, kh = ([a['cost']['weighted'] for a in x if a['cost']['status'] == 'known'] for x in (ab, ah))
    unknown, (nb, nh) = [len(ab) - len(kb), len(ah) - len(kh)], (sum(n for *_, n in u) for u in (ub, uh))
    verdict, reason = _cost_verdict(ub, uh, sum('capture_gap' in a['cost'] for x in (ab, ah) for a in x))
    why = unlike or recorded_differently(ab, ah)
    if why:
        verdict, reason = 'inconclusive', why
    spans = [(sum(u[0] for u in x) / n, sum(u[1] for u in x) / n) if n else None for x, n in ((ub, nb), (uh, nh))]
    if accepted:
        exact = [s and s[0] == s[1] for s in spans]
        w = claims.worst_case(ub, uh, reps=experiment._reps(ub, uh)) if all(exact) and min(len(ub), len(uh)) >= MIN_N else None
        out = dict(base_n=len(ab), head_n=len(ah), unknown_excluded=[0, 0], base_accepted=nb, head_accepted=nh,
                   base=round(spans[0][0], 2) if exact[0] else None, head=round(spans[1][0], 2) if exact[1] else None,
                   base_bounds=spans[0] and public(spans[0]), head_bounds=spans[1] and public(spans[1]),
                   relative_change=w and round(w[1] / w[0], 4), interval90=w and [None if x == UNBOUNDED else round(x / w[0], 4) for x in w[2:]])
    else:
        out = dict(_mean_diff(kb, kh), unknown_excluded=unknown)  # describes the attempts of known cost; the verdict covers all
    return dict(out, unit='weighted units (proxy)', verdict=verdict, unknown_attempts=unknown,
                change_pct_bounds=pct_range(*spans) if all(spans) else None, **({'reason': reason} if reason else {}))


def _overall(metrics):
    """One word for the comparison. Cheaper attempts alone are no improvement: accepted work has to get cheaper, or more of it
    accepted, and neither may be in doubt."""
    main = {metrics[k]['verdict'] for k in ('pass_rate', 'cost_per_accepted')}
    if any(m['verdict'] == 'regression' for m in metrics.values()):
        return 'regression'
    return next((v for v in ('inconclusive', 'improvement') if v in main), 'no detectable change')


def priced_alike(*runs):
    """pricing.align for whole manifests, the oldest first."""
    return pricing.align([(m['run_id'], m.get('pricing'), m['attempts']) for m in runs])


def compare_runs(base, head):
    """Per-metric verdicts for HEAD against BASE, plus the overall exit code (0, or 1 when any metric regressed; --strict's 4 is applied by the CLI).
    Cost is compared at one set of prices, or it gets no verdict."""
    status, words, (ab, ah) = priced_alike(base, head)
    unlike = words if status in pricing.UNLIKE else None
    metrics = {'pass_rate': pass_rate(ab, ah), 'cost_per_accepted': _cost_metric(ab, ah, True, unlike), 'cost_per_attempt': _cost_metric(ab, ah, unlike=unlike)}
    metrics['wall_time_s'] = _mean_diff([a['ended_at'] - a['started_at'] for a in ab], [a['ended_at'] - a['started_at'] for a in ah])
    tb, th = ([t for a in x for t in a['cost'].get('ttfc_s') or ()] for x in (ab, ah))
    ttfc = metrics['ttfc_s'] = _mean_diff(tb, th) if tb or th else dict(verdict='not measured', base_n=0, head_n=0)
    untimed = [sum(a['cost'].get('ttfc_missing') or 0 for a in x) for x in (ab, ah)]
    if any(untimed) and ttfc['verdict'] in ('improvement', 'regression'):
        ttfc.update(verdict='inconclusive', unknown_excluded=untimed, reason=f'{sum(untimed)} streamed answers have no recorded first chunk')
    tasks = {}
    for t in sorted({a['task'] for a in ab} & {a['task'] for a in ah}):
        tasks[t] = pass_rate([a for a in ab if a['task'] == t], [a for a in ah if a['task'] == t])
    verdicts = [m['verdict'] for m in metrics.values()]
    code = REGRESSION if 'regression' in verdicts else OK
    return dict(note=NOTE, label=LABEL, base=_ident(base), head=_ident(head), overall=_overall(metrics), metrics=metrics, tasks=tasks,
                pricing=dict(status=status, note=words),
                capture={k: _captured(m) for k, m in (('base', base), ('head', head))}, regressed_tasks=[t for t, m in tasks.items() if m['verdict'] == 'regression'],
                any_inconclusive='inconclusive' in verdicts), code


NOT_COMPARED = 'whether every call was recorded is not checked: the run was made before that was compared'


def _captured(m):
    """What a run says about calls that were never recorded (capture.beside), None when it was made before that was asked."""
    c = m.get('capture')
    return c if isinstance(c, dict) and isinstance(c.get('notes'), list) and isinstance(c.get('profiles'), dict) else None


def _ident(m):
    return dict(run_id=m['run_id'], label=m['label'], attempts=len(m['attempts']), suite_sha256=m['suite_sha256'][:12])


def capture_lines(sides):
    """_captured() of each named side as text, what several of them say only once."""
    said = {}
    for name, c in sides.items():
        for x in [NOT_COMPARED] if c is None else c['notes']:
            said.setdefault(x, []).append(name)
    return [f"capture ({', '.join(names)}): {x}" for x, names in said.items()]


def render(r):
    lines = [f"tokenscope eval compare: {r['base']['label']} ({r['base']['run_id']}) -> {r['head']['label']} ({r['head']['run_id']})",
             r['note']]
    for name, m in r['metrics'].items():
        extra = ''
        if 'difference' in m:
            extra = f"  {m['base']:.2f} -> {m['head']:.2f}, difference {m['difference']:+.2f} (95% {m['interval95']})"
        elif name == 'cost_per_accepted':
            each = ['undefined' if m[f'{s}_bounds'] is None else span_text(m[f'{s}_bounds']) if m[s] is None else f'{m[s]:.10g}' for s in ('base', 'head')]
            extra = f"  {each[0]} -> {each[1]} units, {m['base_accepted']}/{m['base_n']} and {m['head_accepted']}/{m['head_n']} accepted"
        elif m.get('relative_change') is not None and not any(m.get('unknown_attempts', ())):
            extra = f"  median {m['base_median']} -> {m['head_median']}, mean change {m['relative_change']:+.1%} (90% {m['interval90']})"
        elif m.get('base_n') or m.get('head_n'):
            extra = f"  n {m['base_n']}/{m['head_n']}, unknown excluded {m.get('unknown_excluded', '-')}"
            extra += f", change {pct_range_text(m['change_pct_bounds'])}" if m.get('change_pct_bounds') else ''
        lines.append(f"{name:<18}{m['verdict'].upper()}{extra}" + (f"; {m['reason']}" if m.get('reason') else ''))
    lines.append(f"overall: {r['overall']}")
    lines += [f"pricing: {r['pricing']['note']}"] if r['pricing']['note'] else []
    lines += capture_lines(r['capture'])
    for t, m in r['tasks'].items():
        lines.append(f"  task {t}: {m['verdict']} ({m['base_n']}/{m['head_n']} attempts)")
    return '\n'.join(lines)


# ---- CLI -------------------------------------------------------------------------------------------------------------

def _err(msg):
    print(f'tokenscope eval: {msg}', file=sys.stderr)
    return CONFIG


def list_runs(home):
    out = []
    for p in sorted(eval_dir(home).glob('*.json')):
        try:
            m = load_manifest(home, str(p))
        except (SuiteError, ValueError, KeyError, TypeError):
            continue
        out.append(dict(run_id=m['run_id'], suite=m['suite'], label=m['label'], attempts=len(m['attempts']),
                        passed=sum(a['passed'] for a in m['attempts']), started=m['started'], started_at=m['started_at']))
    return sorted(out, key=lambda r: r['started_at'])


def run(args):
    home = sources.hermes_home(args.home)
    try:
        if args.eval == 'run':
            m = run_suite(home, args.suite, args.label, args.run_id, args.show_output)
            done = dict(run_id=m['run_id'], suite=m['suite'], label=m['label'], attempts=len(m['attempts']),
                        passed=sum(a['passed'] for a in m['attempts']), manifest=str(eval_dir(home) / f"{m['run_id']}.json"))
            print(json.dumps(done, indent=2) if args.json else
                  f"{done['run_id']}: {done['passed']}/{done['attempts']} attempts passed ({done['label']}); manifest {done['manifest']}")
            return OK
        if args.eval == 'list':
            rows = list_runs(home)
            head = f"{'run':<28}{'suite':<16}{'label':<16}{'passed':<9}started"
            body = [f"{r['run_id']:<28}{r['suite']:<16}{r['label']:<16}{r['passed']}/{r['attempts']:<7}{r['started']}" for r in rows]
            print(json.dumps(rows, indent=2) if args.json else '\n'.join([head, *body] if rows else ['no eval runs']))
            return OK
        base, head = load_manifest(home, args.base), load_manifest(home, args.head)
        if base['suite_sha256'] != head['suite_sha256'] and not args.allow_suite_change:
            return _err('the two runs used different suites (hash differs); pass --allow-suite-change to compare anyway')
    except (SuiteError, ValueError) as e:
        return _err(str(e))
    except FileExistsError as e:
        return _err(f'{e} already exists')
    except OSError as e:
        return _err(f'{type(e).__name__}: {e}')
    try:
        r, code = compare_runs(base, head)
    except (ValueError, KeyError, TypeError) as e:
        return _err(f'cannot compare: {type(e).__name__}')
    r['suite_changed'] = base['suite_sha256'] != head['suite_sha256']
    if code == OK and args.strict and r['any_inconclusive']:
        code = INCONCLUSIVE
    r['exit_code'] = code
    print(json.dumps(r, indent=2) if args.json else render(r) + f'\nexit {code}')
    return code
