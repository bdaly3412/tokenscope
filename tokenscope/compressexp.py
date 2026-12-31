"""Context-compression quality experiment: the same task suite run under several arms, paired and order-balanced.

An arm is applied by the user's own task command, which reads its environment (TOKENSCOPE_ARM=<label> plus the arm's
`env`); TokenScope never edits Hermes config and cannot verify the setting took effect. Each arm-block is one eval run
(`evalharness.run_suite`, run id `<experiment>.<arm>.b<n>`). `report` pairs attempts by (block, task, attempt) and
reports, per task type, the quality difference and cost change against the baseline arm with seeded bootstrap
intervals. Never stored: prompts, responses, env values (key + sha256 only, as eval does).
"""

import contextlib
import datetime
import errno
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import evalharness as ev
from . import outcomes, paired, sources
from .core import identifier, base_model
from .export import write_atomic
from .measure import add, public, span_text

OK, CONFIG, NO_RESULT = 0, 3, 4
SCHEMA = 'tokenscope.compress.v1'
MAX_BYTES = 1 << 20
MIN_TASKS = 10  # paired tasks per (arm, type) before any verdict ...
MIN_PAIRS = 30  # ... and paired attempts
RESAMPLES = (100, 100000)
TOP = {'experiment', 'suite', 'arms', 'baseline', 'blocks', 'task_types', 'margin', 'cooldown_s', 'sigma_prior', 'target_saving', 'conditions', 'model',
       'agent_version', 'max_fault_share'}
ARM = {'label', 'env', 'kind', 'exposure', 'profiles'}
EXPOSURE = {'tools', 'families', 'expect'}
CONDITION = {'arm', 'measure', 'per'}
BELOW, WITHIN = ('below_baseline_by', 'below_baseline_share'), ('at_least', 'at_most')  # exactly one of the four in a condition
MEASURES = {'first_prompt_tokens': 'first prompt', 'calls': 'calls', 'compressions': 'compressions'}  # what a condition can be about: recorded per attempt in the eval manifests
UNITS = {'first_prompt_tokens': ' token'}
WIDE = ('model', 'agent_version', 'max_fault_share')  # declared for the whole experiment, judged over every attempt
SAME = 'same'
MET, FAILED, UNKNOWN = 'met', 'failed', 'unknown'
# an attempt of unknown cost still has all its calls when only their usage or weight is missing; for any other reason some may be lost
COUNTED = ('usage not reported', 'weight unknown')
SIGMA_PRIOR = 0.32  # σ of the per-task ln(cost ratio) at one block, from the 2026-12 CCE pilot (4 tasks: very uncertain)
TARGET_SAVING = 0.2
MIN_EXPOSED = 0.8  # share of an arm's attempts that must show the treatment before its cost result counts
KINDS = ('prune', 'summarise', 'compress', 'batch', 'other')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', re.ASCII)  # no dots: run ids are <experiment>.<arm>.b<n>
LABEL = 'EXPERIMENT on this machine; paired association, not proof; weighted proxy units, not money'
CAVEATS = [
    'the arm is applied by your task command; declare "exposure" so the report checks a marker, and have the wrapper log it',
    'cache state differs across arms (cold vs warm); use cooldown_s and order-balanced blocks, and read cost with that in mind',
    'cost is attributed by time window minus sessions older than the attempt; give each arm its own profile ("profiles") '
    'or run on an otherwise idle Hermes home',
    'pin the model version for the whole experiment',
]


class ExpError(ValueError):
    pass


class Stopped(ExpError):
    """The conditions leave no arm that can still be recommended, so the remaining runs were not started."""


def _dups(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ExpError(f'duplicate key {next(k for k in keys if keys.count(k) > 1)!r}')
    return dict(pairs)


def _const(name):
    raise ExpError(f'{name} is not valid in an experiment file')


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate(e):
    """The experiment dict (with defaults filled in) if well formed; ExpError otherwise. Unknown keys are rejected."""
    if not isinstance(e, dict) or set(e) - TOP or not {'experiment', 'suite', 'arms', 'baseline'} <= set(e):
        raise ExpError('experiment: expected keys experiment, suite, arms, baseline (+ blocks, task_types, margin, cooldown_s)')
    if not (isinstance(e['experiment'], str) and NAME.fullmatch(e['experiment'])):
        raise ExpError('experiment: expected an id of letters, digits, _ and -')
    s = e['suite']
    if not (isinstance(s, str) and s) or '\0' in s or PureWindowsPath(s).anchor or PurePosixPath(s).is_absolute() \
            or '..' in re.split(r'[\\/]', s):
        raise ExpError('suite: expected a relative path without ..')
    arms = e['arms']
    if not isinstance(arms, list) or not 2 <= len(arms) <= 6:
        raise ExpError('arms: expected 2 to 6 arms')
    seen = set()
    for a in arms:
        if not isinstance(a, dict) or set(a) - ARM or not (isinstance(a.get('label'), str) and NAME.fullmatch(a['label'])):
            raise ExpError('arm: expected {"label": id, "env": {...}?, "kind": ...?}')
        if a['label'] in seen:
            raise ExpError(f"arm {a['label']!r}: duplicate label")
        seen.add(a['label'])
        env = a.get('env', {})
        if not isinstance(env, dict) or any(not identifier(k) or not isinstance(v, str) or '\0' in v for k, v in env.items()):
            raise ExpError(f"arm {a['label']!r}: env expected {{NAME: string}} without NUL")
        if 'TOKENSCOPE_ARM' in {k.upper() for k in env}:
            raise ExpError(f"arm {a['label']!r}: TOKENSCOPE_ARM is set by TokenScope")
        if a.get('kind', 'other') not in KINDS:
            raise ExpError(f"arm {a['label']!r}: kind must be one of {', '.join(KINDS)}")
        if 'exposure' in a:
            _check_exposure(a['label'], a['exposure'])
        try:
            ev.check_profiles(a.get('profiles'), f"arm {a['label']!r}: profiles")
        except ev.SuiteError as x:
            raise ExpError(str(x)) from None
    if e['baseline'] not in seen:
        raise ExpError('baseline: must be the label of one of the arms')
    b = e.setdefault('blocks', 2 * len(arms))
    if type(b) is not int or not 1 <= b <= 50:
        raise ExpError('blocks: expected an integer 1-50')
    m = e.get('margin', 0.05)
    if not _num(m) or not 0 < m < 1:
        raise ExpError('margin: expected a number between 0 and 1')
    c = e.get('cooldown_s', 0)
    if not _num(c) or not 0 <= c <= 86400:
        raise ExpError('cooldown_s: expected a number 0-86400')
    tt = e.get('task_types', {})
    if not isinstance(tt, dict) or any(not identifier(k) or not (isinstance(v, str) and NAME.fullmatch(v)) for k, v in tt.items()):
        raise ExpError('task_types: expected {task-id: type}')
    s = e.get('sigma_prior', SIGMA_PRIOR)
    if not _num(s) or not 0 < s <= 5:
        raise ExpError('sigma_prior: expected a number above 0 (σ of ln(cost ratio) per task pair), at most 5')
    t = e.get('target_saving', TARGET_SAVING)
    if not _num(t) or not 0 < t < 1:
        raise ExpError('target_saving: expected a number between 0 and 1')
    _check_wide(e)
    if 'conditions' in e:
        if not isinstance(e['conditions'], list) or not e['conditions']:
            raise ExpError('conditions: expected a non-empty list')
        for n, x in enumerate(e['conditions'], 1):
            _check_condition(f'condition {n}', x, seen, e['baseline'])
    return e


def _check_exposure(label, x):
    """An arm's treatment marker: tool names and/or terminal command families (sources.FAMILIES) seen in an attempt's
    time window, and whether the arm expects them 'present' (the treatment) or 'absent' (a clean control)."""
    if not isinstance(x, dict) or set(x) - EXPOSURE or x.get('expect') not in ('present', 'absent'):
        raise ExpError(f'arm {label!r}: exposure expected {{"tools": [...], "families": [...], "expect": "present"|"absent"}}')
    lists = (x.get('tools', []), x.get('families', []))
    if any(not isinstance(v, list) for v in lists):
        raise ExpError(f'arm {label!r}: exposure tools and families must be lists')
    names = [*lists[0], *lists[1]]
    if not names or any(not (isinstance(n, str) and identifier(n)) for n in names):
        raise ExpError(f'arm {label!r}: exposure needs at least one tool or family name (identifiers)')
    unknown = sorted(set(lists[1]) - set(sources.FAMILIES))
    if unknown:  # a misspelt family never matches, which would pass an "absent" check vacuously
        raise ExpError(f"arm {label!r}: unknown command families {unknown}; known: {', '.join(sorted(sources.FAMILIES))}")


def _check_condition(where, x, arms, baseline):
    """One thing the eval manifests have to show before this experiment says anything about an arm. ExpError unless well formed."""
    bound = [k for k in (*BELOW, *WITHIN) if isinstance(x, dict) and k in x]
    if not isinstance(x, dict) or not CONDITION <= set(x) or set(x) - CONDITION - {*BELOW, *WITHIN, 'share'} or len(bound) != 1:
        raise ExpError(f"{where}: expected arm, measure, per and one of {', '.join((*BELOW, *WITHIN))} (+ share)")
    [k] = bound
    if not isinstance(x['arm'], str) or x['arm'] not in arms or (k in BELOW and x['arm'] == baseline):
        raise ExpError(f'{where}: arm must be the label of an arm, and not the baseline with {" or ".join(BELOW)}')
    if not isinstance(x['measure'], str) or x['measure'] not in MEASURES:
        raise ExpError(f"{where}: measure must be one of {', '.join(MEASURES)}")
    each = 'pair' if k in BELOW else 'attempt'
    if x['per'] not in (each, 'average'):
        raise ExpError(f"{where}: per must be {each} or average with {k}")
    top = 1 if k == 'below_baseline_share' else math.inf
    if not _num(x[k]) or not 0 <= x[k] <= top or (k in BELOW and x[k] == 0):
        raise ExpError(f"{where}: {k} expected a number {'above 0' if k in BELOW else 'of 0 or more'}" + (', at most 1' if top == 1 else ''))
    if 'share' in x and (x['per'] == 'average' or not _num(x['share']) or not 0 < x['share'] <= 1):
        raise ExpError(f'{where}: share expected a number above 0, at most 1, and does not go with an average')


def _check_wide(e):
    """What has to hold for every attempt of the experiment: one model, one agent version, few faults."""
    if 'model' in e and not (isinstance(e['model'], str) and e['model'].strip()):
        raise ExpError(f'model: expected the model id of every attempt, or "{SAME}"')
    v = e.get('agent_version')
    if 'agent_version' in e and not (
            isinstance(v, dict) and set(v) == {'cmd', 'expect'} and isinstance(v['cmd'], list) and v['cmd']
            and all(isinstance(w, str) and w and '\0' not in w for w in v['cmd']) and isinstance(v['expect'], str) and v['expect'].strip()):
        raise ExpError(f'agent_version: expected {{"cmd": [...], "expect": the first line it prints, or "{SAME}"}}')
    f = e.get('max_fault_share', 0)
    if not _num(f) or not 0 <= f < 1:
        raise ExpError('max_fault_share: expected a number from 0 to below 1')


def load(path):
    """(experiment, suite, suite path, warnings, sha256 of the file). ExpError for anything wrong, before anything runs."""
    try:
        with open(path, 'rb') as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ExpError(f'larger than {MAX_BYTES} bytes')
        e = validate(json.loads(raw.decode('utf-8'), object_pairs_hook=_dups, parse_constant=_const))
        sp = (Path(path).resolve().parent / e['suite']).resolve()
        suite = ev.load_suite(sp)
    except OSError as ex:
        raise ExpError(f'{path}: cannot read ({ex.strerror or ex})') from None
    except (ValueError, RecursionError) as ex:  # ExpError, SuiteError, JSONDecodeError, UnicodeDecodeError
        raise ExpError(f'{path}: {ex}') from None
    ids = {t['id'] for t in suite['tasks']}
    extra = sorted(set(e.get('task_types', {})) - ids)
    if extra:
        raise ExpError(f'task_types names tasks not in the suite: {extra}')
    cfg = suite['config'].get('env', {})
    if any(k.upper() == 'TOKENSCOPE_ARM' for k in cfg):
        raise ExpError('the suite config.env names TOKENSCOPE_ARM, which is set by TokenScope')
    for a in e['arms']:
        merged = {**cfg, **a.get('env', {}), 'TOKENSCOPE_ARM': a['label']}
        if len({k.upper() for k in merged}) != len(merged):
            raise ExpError(f"arm {a['label']!r}: env names differ only by case from another name in the suite or arm env")
    missing = sorted(ids - set(e.get('task_types', {})))
    warns = [f"tasks without a type, grouped as 'untyped': {missing}"] if missing else []
    if e['blocks'] % len(e['arms']):
        warns.append(f"blocks ({e['blocks']}) is not a multiple of the number of arms ({len(e['arms'])}): arm order is not fully balanced")
    return e, suite, sp, warns, hashlib.sha256(raw).hexdigest()


def types_of(e, suite):
    return {t['id']: e.get('task_types', {}).get(t['id'], 'untyped') for t in suite['tasks']}


def schedule(e, gen=0):
    arms = [a['label'] for a in e['arms']]
    out = []
    for b in range(e['blocks']):
        k = b % len(arms)
        for arm in arms[k:] + arms[:k]:
            out.append(dict(block=b, arm=arm, run_id=f"{e['experiment']}.{arm}.b{b}" + (f'.r{gen}' if gen else '')))
    return out


def counts(e, suite):
    per = sum(t.get('repeats', 1) for t in suite['tasks'])
    llm = sum(t.get('repeats', 1) for t in suite['tasks'] if t.get('llm', True))
    n = e['blocks'] * len(e['arms'])
    return n * per, n * llm


# ---- files -----------------------------------------------------------------------------------------------------------

def exp_dir(home):
    return Path(home) / 'tokenscope' / 'compress'


def _path(home, name):
    if not (isinstance(name, str) and NAME.fullmatch(name)):
        raise ExpError(f'experiment id {name!r}: expected letters, digits, _ and -')
    return exp_dir(home) / f'{name}.json'


def load_manifest(home, name):
    try:
        m = json.loads(_path(home, name).read_text(encoding='utf-8'))
        ok = m['schema'] == SCHEMA and isinstance(m['schedule'], list) and isinstance(m['runs'], dict)
        ok = ok and isinstance(m['task_types'], dict) and isinstance(m['arms'], list) and _num(m['margin'])
        ok = ok and all(isinstance(s['run_id'], str) and isinstance(s['block'], int) and isinstance(s['arm'], str) for s in m['schedule'])
        if not ok:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise ExpError(f'{name}: no readable experiment manifest under {exp_dir(home)}') from None
    return m


def _save(home, m):
    p = _path(home, m['experiment'])
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(p, json.dumps(m, indent=2) + '\n', force=True)


@contextlib.contextmanager
def only_copy(home, name, what=None):
    """Hold the one place to run experiment `name` in, or ExpError with what holds it: two copies would each spend quota and spoil the
    other's runs. The system frees the place when this process ends in any way, so nothing has to be cleaned up; the file stays, and
    reports do not look at it. `what` is anything else that must not run beside the experiment (benchmarks/focused/calibrate.py)."""
    what, path = what or f'experiment {name}', _path(home, name).with_suffix('.lock')
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0), 0o600)
    except OSError as ex:
        raise ExpError(f'cannot open {path} ({ex.strerror}). No attempt was started') from None
    try:
        try:
            outcomes._try_lock(fd)
        except OSError as ex:
            if ex.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                raise ExpError(f'cannot lock {path} ({ex.strerror}), so another copy could run at the same time. No attempt was started') from None
            os.lseek(fd, 1, os.SEEK_SET)  # Windows locks the first byte for reading too
            who = os.read(fd, 500).decode('utf-8', 'replace').strip() or f'{what} is already running'
            raise ExpError(f'{who}. Side by side they would spend quota and spoil each other\'s runs. No attempt was started') from None
        try:
            with contextlib.suppress(OSError):  # who it is only makes the message better
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, f'{what} is already running (process {os.getpid()}, since {ev._utc(time.time())})'.ljust(300).encode())
            yield
        finally:
            outcomes._unlock(fd)
    finally:
        os.close(fd)


def _used_run_ids(home):
    """Run ids that already own outcomes in the store (a run that crashed before its manifest)."""
    if not outcomes.store_path(home).is_file():
        return set()
    return {(t.get('labels') or {}).get('run') for t in outcomes.load_store(home)[0]}


def _eval_done(home, rid, sha, arm, env, profiles=None, exposure=None):
    """True when a complete eval manifest for rid exists and was produced by this suite, arm label and environment
    (`env` = {NAME: value} the child gets: config.env + arm env + TOKENSCOPE_ARM, compared by hash), with the current
    cost attribution over the same profiles; False when absent; ExpError when unusable or different (never reported as
    complete)."""
    if not ev._manifest_path(home, rid).exists():
        return False
    try:
        m = ev.load_manifest(home, rid)
        got, label, msha = m['env'], m['label'], m['suite_sha256']
    except (ev.SuiteError, KeyError, TypeError):
        raise ExpError(f'{rid}: unreadable eval manifest') from None
    want = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in sorted(env.items())}
    if msha != sha or label != arm or got != want:
        raise ExpError(f'{rid}: existing eval manifest used a different suite, arm label or environment; use --restart --force')
    if m.get('attribution') != ev.ATTRIBUTION or sorted(m.get('profiles') or []) != sorted(profiles or []):
        raise ExpError(f'{rid}: existing eval manifest priced cost with another attribution method or profile set; '
                       'use --restart --force')
    if exposure is not None and any(ev.saved_exposure(a, exposure) is None for a in m['attempts']
                                    if a['cost'].get('reason') != 'declared no llm'):
        raise ExpError(f'{rid}: existing eval manifest lacks valid stored exposure evidence; use --restart --force')
    return True


# ---- plan / run ------------------------------------------------------------------------------------------------------

def min_pairs(margin):
    """Fewest paired attempts at which an all-pass result can show non-inferiority: one per task for `min_tasks`."""
    return max(MIN_PAIRS, min_tasks(margin))


def min_tasks(margin):
    """Fewest tasks n that can speak for tasks like them: a harm that breaks a share `margin` of such tasks stays out of a
    sample of n with a chance of at most 2.5%. Repeating the same tasks does not help."""
    return math.ceil(math.log(0.025) / math.log(1 - margin))


def quality_bound(diffs):
    """How much worse the arm may be on tasks like these: the lower of two 95% bounds. `diffs` is each task's pass rate under
    the arm minus the baseline's.
    1. The lower end of a Student-t interval over them, with one added task in which the arm loses everything.
    2. The exact binomial bound on the share of tasks lost. The first alone is wrong in up to 4.6% at 5 points, when an arm
       breaks tasks and gains none. Gains cancel losses here, except the largest one: one lucky task would hide a broken one.
    Together they are wrong in at most 2.5% of experiments (benchmarks/noninferiority_power.py)."""
    d = [*diffs, -1.0]
    n, m = len(d), sum(d) / len(d)
    t = m - paired.t_quantile(0.975, n - 1) * math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n)
    lost = max(0.0, max(0.0, *diffs) - sum(diffs))
    return min(t, -paired.share_upper(lost, len(diffs)))


def _pct(x):
    return 'n/a' if x is None else f'{x:.0%}'


def power(e, suite):
    """Cost power of the design before anything runs. The independent unit is the task: its blocks are summed into one
    paired log ratio. `sigma_prior` is the σ of that per-task log ratio at the planned number of blocks (the report's
    `sd_log_ratio` from a run with the same blocks). Extra blocks shrink only the run-to-run part of σ, never the
    task-by-arm part, so the conservative plan counts tasks alone; `detectable_saving_if_run_noise` is the optimistic
    bound if all of σ were run noise measured at one block."""
    n, sigma = len(suite['tasks']), e.get('sigma_prior', SIGMA_PRIOR)
    target, blocks = e.get('target_saving', TARGET_SAVING), e['blocks']  # every block runs every arm once
    det = paired.detectable_saving(sigma, n) if n >= 2 else None
    opt = paired.detectable_saving(sigma / math.sqrt(blocks), n) if n >= 2 and blocks > 1 and 'sigma_prior' not in e else None
    need = paired.pairs_needed(sigma, target)
    return dict(tasks=n, sigma=sigma, target_saving=target, detectable_saving=None if det is None else round(det, 4),
                detectable_saving_if_run_noise=None if opt is None else round(opt, 4), tasks_needed=need,
                underpowered=need is None or n < need,
                sigma_source='declared' if 'sigma_prior' in e else
                'default: 2026-12 CCE pilot, 4 tasks at one block; its 95% range is about 0.18-1.2')


def plan_text(e, suite, warns):
    total, llm = counts(e, suite)
    lines = [f"tokenscope compress-experiment plan: {e['experiment']}  (baseline {e['baseline']}, margin {e.get('margin', 0.05)})"]
    lines += [f'warning: {w}' for w in warns]
    for b in range(e['blocks']):
        lines.append(f"block {b}: " + ' -> '.join(s['arm'] for s in schedule(e) if s['block'] == b))
    margin = e.get('margin', 0.05)
    n = min_pairs(margin)
    lines.append(f"to show non-inferiority at margin {margin}, a task type needs at least {min_tasks(margin)} different tasks "
                 f'and {n} paired attempts per arm; repeats do not replace tasks, and any lost pass needs more tasks '
                 '(docs/experiment-design.md)')
    p = power(e, suite)
    lines.append(f"cost: {p['tasks']} tasks per arm comparison; at σ {p['sigma']} of ln(cost ratio) per task ({p['sigma_source']}) "
                 f"the smallest saving this detects with 80% power is {_pct(p['detectable_saving'])}; a {_pct(p['target_saving'])} "
                 f"saving needs about {p['tasks_needed'] or 'more than 10000'} tasks")
    if p['underpowered']:
        if p['detectable_saving_if_run_noise'] is not None:
            lines.append(f"  (if all of σ is run-to-run noise, {e['blocks']} runs per arm and task would "
                         f"bring that to {_pct(p['detectable_saving_if_run_noise'])}; task-by-arm variation does not shrink)")
        lines.append(f"warning: underpowered for a {_pct(p['target_saving'])} saving: a 'no detectable difference' result "
                     'will not mean there is no saving. Add tasks (blocks repeat the same tasks and do not add independent pairs)')
    wanted = conditions_text(e)
    if wanted:
        lines.append('conditions (one that fails or cannot be judged means no result about the treatment and no recommendation; '
                     'they are also judged between arm-blocks, and the runs stop when no arm can meet them):')
        lines += [f'  - {x}' for x in wanted]
    if not wanted and not any('exposure' in a for a in e['arms'] if a['label'] != e['baseline']):
        lines.append('warning: no arm declares "exposure", so the report cannot check that a treatment arm used the treatment '
                     '(the 2026-12 CCE pilot ran an ON arm that never called CCE)')
    lines.append(f'{total} attempts in total, {llm} of them LLM attempts (tasks not declaring "llm": false)')
    lines.append('Running this spends model quota; `run` needs --confirm-spend when any attempt is an LLM attempt. Nothing was run.')
    return '\n'.join(lines)


def run_experiment(home, path, confirm, restart, force, show, sleep=time.sleep, log=print):
    e, suite, sp, warns, sha = load(path)
    _, llm = counts(e, suite)
    if llm and not confirm:
        raise ExpError(f'{llm} LLM attempts would spend model quota; re-run with --confirm-spend (see `plan`)')
    with only_copy(home, e['experiment']):
        return _run(home, e, suite, sp, warns, sha, llm, restart, force, show, sleep, log)


def _run(home, e, suite, sp, warns, sha, llm, restart, force, show, sleep, log):
    ssha = ev.suite_hash(suite)
    gen, old = 0, None
    with contextlib.suppress(ExpError):
        old = load_manifest(home, e['experiment'])
    if old is None and _path(home, e['experiment']).exists():
        raise ExpError(f"{e['experiment']}: unreadable experiment manifest; move it away to start over")
    if old is not None:
        gen = old.get('generation', 0)
        if restart:
            if not force:
                raise ExpError(f"{e['experiment']}: manifests exist; --restart needs --force (old eval runs are kept, new run ids)")
            gen += 1
        elif old['experiment_sha256'] != sha:
            raise ExpError('the experiment file changed since the first run; --restart --force starts a new generation')
    elif any(ev._manifest_path(home, s['run_id']).exists() for s in schedule(e)):
        if not force:
            raise ExpError(f"{e['experiment']}: eval manifests for its run ids exist without an experiment manifest; --force starts new run ids")
        used = _used_run_ids(home)
        while any(ev._manifest_path(home, s['run_id']).exists() or s['run_id'] in used for s in schedule(e, gen)):
            gen += 1
    sched = schedule(e, gen)
    for w in warns:
        log(f'warning: {w}')
    m = dict(schema=SCHEMA, experiment=e['experiment'], experiment_sha256=sha, suite_sha256=ssha, generation=gen,
             baseline=e['baseline'], margin=e.get('margin', 0.05), blocks=e['blocks'], cooldown_s=e.get('cooldown_s', 0),
             task_types=types_of(e, suite), sigma_prior=e.get('sigma_prior', SIGMA_PRIOR),
             target_saving=e.get('target_saving', TARGET_SAVING), suite_profiles=suite['config'].get('profiles'),
             arms=[dict(label=a['label'], kind=a.get('kind', 'other'),
                        env={k: hashlib.sha256(v.encode()).hexdigest() for k, v in sorted(a.get('env', {}).items())},
                        **({'exposure': a['exposure']} if 'exposure' in a else {}),
                        **({'profiles': a['profiles']} if 'profiles' in a else {}))
                   for a in e['arms']],
             **{k: e[k] for k in ('conditions', *WIDE) if k in e},
             schedule=sched, runs={s['run_id']: 'pending' for s in sched},
             started=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'))
    cfg = suite['config'].get('env', {})
    arm_env = {a['label']: a.get('env', {}) for a in e['arms']}
    # the profile set that prices each arm's cost: its own, else the suite's config.profiles (None = every profile)
    arm_profiles = {a['label']: a.get('profiles') or suite['config'].get('profiles') for a in e['arms']}
    arm_exposure = {a['label']: a['exposure'] for a in e['arms'] if 'exposure' in a}
    env_of = {k: {**cfg, **v, 'TOKENSCOPE_ARM': k} for k, v in arm_env.items()}
    # Validate every existing run before launching any pending child, even
    # when an unusable old manifest occurs late in the schedule.
    completed = {s['run_id']: _eval_done(home, s['run_id'], ssha, s['arm'], env_of[s['arm']],
                                       arm_profiles.get(s['arm']), arm_exposure.get(s['arm'])) for s in sched}
    if not all(completed.values()):
        _check_pricing(home, [r for r, ok in completed.items() if ok])
    version_cmd = e['agent_version']['cmd'] if 'agent_version' in e else None
    if version_cmd and llm and not all(completed.values()):
        _check_version(home, e, sp.parent, {**ev.child_env(), **env_of[e['baseline']]}, [r for r, ok in completed.items() if ok])
    used = set() if all(completed.values()) else _used_run_ids(home)
    if cut := next((r for r, ok in completed.items() if not ok and r in used), None):  # run_suite would refuse it too, after the wait
        raise FileExistsError(cut)
    ran = False
    for i, s in enumerate(sched):
        rid = s['run_id']
        if i:
            _stop_if_void(home, m, i)
        if completed[rid]:
            m['runs'][rid] = 'complete'
            log(f'skip {rid}: already complete')
            continue
        _save(home, m)
        wait = _wait(home, e, completed, ran)
        if wait > 0:
            log(f'wait {wait:.0f} s (cooldown_s)')
            sleep(wait)
        log(f"run  {rid} (block {s['block']}, arm {s['arm']})")
        ev.run_suite(home, sp, label=s['arm'], run_id=rid, show=show, extra_env={**arm_env[s['arm']], 'TOKENSCOPE_ARM': s['arm']},
                     profiles=arm_profiles.get(s['arm']), **({'exposure': arm_exposure[s['arm']]} if s['arm'] in arm_exposure else {}),
                     **({'version_cmd': version_cmd} if version_cmd else {}))
        ran = True
        m['runs'][rid] = 'complete'
    m['status'] = 'complete'
    _save(home, m)
    return m


def _check_pricing(home, done):
    """Before any quota is spent: the runs to come will follow the rules of the finished ones, else their cost cannot be compared
    (pricing.align). Other multipliers are no obstacle. A run that does not say how it was priced says nothing here either."""
    for r in done:
        rec = ev.load_manifest(home, r).get('pricing')
        if rec and (apart := ev.pricing.outdated(rec)):
            raise ExpError(f"{r} was priced under other rules than this version of TokenScope has ({'; '.join(apart)}), so the cost of the "
                           f"remaining runs could not be compared with it. No attempt was started. Go on with the copy of TokenScope that "
                           f"made it (version {rec['tokenscope']}), or use --restart --force")


def _wait(home, e, completed, ran):
    """Seconds until the next arm-block may start. A resumed experiment waits for what is left since its last finished attempt, or
    the block would start on a warm cache that the others did not have."""
    cooldown = e.get('cooldown_s', 0)
    if ran or not cooldown:
        return cooldown
    ended = [a['ended_at'] for r, ok in completed.items() if ok for a in ev.load_manifest(home, r)['attempts']]
    return min(cooldown, max(ended) + cooldown - time.time()) if ended else 0  # at most all of it: the clock may have been set back


def _check_version(home, e, base, env, done):
    """Before any quota is spent: the agent's version can be read and is the one that this experiment declares or started with."""
    now, want = ev.agent_version(e['agent_version']['cmd'], base, env), e['agent_version']['expect']
    if now is None:
        raise ExpError(f"the agent version cannot be read: {e['agent_version']['cmd']} failed or printed nothing. No attempt was started")
    before = {a.get('agent_version') for r in done for a in ev.load_manifest(home, r)['attempts']} - {None} if want == SAME else {want}
    if before - {now}:
        raise ExpError(f"the agent is version {now}; this experiment {'started with' if want == SAME else 'declares'} "
                       f"{', '.join(sorted(before - {now}))}. No attempt was started")


def _stop_if_void(home, m, i):
    """Before scheduled run `i`: Stopped when the finished runs leave no arm that can still be recommended. What holds for the
    whole experiment is judged after every arm-block, a condition on an arm when all arms have finished the block. This look
    reads what the conditions name and never whether an attempt passed or what it cost, so it cannot favour an arm."""
    if not _declares(m):
        return
    done = dict(m, schedule=m['schedule'][:i])
    if m['schedule'][i]['block'] == m['schedule'][i - 1]['block']:
        done['conditions'] = []
    blocked = _not_met(m, _conditions(done, _collect(home, done)[0], look=True))
    if all(blocked.values()):
        m['status'], m['stopped'] = 'stopped', _why(blocked)
        _save(home, m)
        raise Stopped(f"stopped after {i} of {len(m['schedule'])} arm-blocks, the others were not started: {m['stopped']}")


# ---- conditions ------------------------------------------------------------------------------------------------------

def _declares(e):
    return any(k in e for k in ('conditions', *WIDE))


def _bound(x):
    return next(k for k in (*BELOW, *WITHIN) if k in x)


def _amount(x, measure):
    unit = UNITS.get(measure, '')
    return f'{x:,.10g}{unit}' + ('s' if unit and x != 1 else '')


def _condition_text(x, baseline):
    k = _bound(x)
    each = 'pair' if k in BELOW else 'attempt'
    size = f'{100 * x[k]:.4g}%' if k == 'below_baseline_share' else _amount(x[k], x['measure'])
    where = (f'on average over the {each}s' if x['per'] == 'average' else f'in every {each}' if x.get('share', 1) == 1
             else f"in at least {100 * x['share']:.4g}% of the {each}s")
    return (f"{MEASURES[x['measure']]} of {x['arm']} at {'most' if k == 'at_most' else 'least'} {size}"
            + (f' below {baseline}' if k in BELOW else '') + f', {where}')


def _wide_text(k, v):
    if k == 'max_fault_share':
        return f'at most {100 * v:.4g}% of the attempts stopped by a machine or provider fault before the first answer'
    what, want = ('model', v) if k == 'model' else ('agent version', v['expect'])
    return f'one {what} for all attempts' if want == SAME else f'{what} {want} in every attempt'


def conditions_text(e):
    return [_condition_text(x, e['baseline']) for x in e.get('conditions', ())] + [_wide_text(k, e[k]) for k in WIDE if k in e]


def _no_llm(a):
    return (a.get('cost') or {}).get('reason') == 'declared no llm'


def _whole(a):
    """The cost block of an attempt whose calls are all there; {} when some may be missing, or the attempt is."""
    c = (a or {}).get('cost') or {}
    return c if 'capture_gap' not in c and (c.get('status') == 'known' or c.get('reason') in COUNTED) else {}


def _measured(a, measure):
    v = _whole(a).get(measure)
    return v if _num(v) else None


def _below_zero(d, look):
    """Is the mean of `d` below 0? At a look before the end it also has to be clear of the spread (upper end of a Student-t 95%
    interval): the runs to come may make up for a near miss."""
    n, m = len(d), sum(d) / len(d)
    spread = paired.t_quantile(0.975, n - 1) * math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n) if look and n > 1 else 0
    return m + spread < -1e-9


def _judge(x, baseline, by, keys, ahead=1.0):
    """One condition over the scheduled attempts `keys`. A value that is missing leaves it unknown, unless the known ones already
    fail it: what was not recorded might have been the one against it. `ahead`: scheduled attempts of the whole experiment for
    each one in `keys`. It is above 1 at a look before the end, where only what the rest cannot repair fails."""
    k, name, n = _bound(x), MEASURES[x['measure']], len(keys)
    each, want = 'pair' if k in BELOW else 'attempt', x[k]
    arm = [_measured(by.get(x['arm'], {}).get(i), x['measure']) for i in keys]
    base = [_measured(by.get(baseline, {}).get(i), x['measure']) for i in keys] if k in BELOW else arm
    known = [(b, a) for b, a in zip(base, arm) if a is not None and b is not None]
    # how far each one is on the right side of the bound: below 0 misses it. Nothing cannot be undercut
    room = [b - a - want if k == 'below_baseline_by' else (b - a - want * b if b else -1.0) if k == 'below_baseline_share'
            else a - want if k == 'at_least' else want - a for b, a in known]
    bad, unknown = sum(r < -1e-9 for r in room), n - len(known)
    average, failed, why = None, False, []
    if known:
        total, own = sum(b for b, _ in known), sum(a for _, a in known)
        average = (total - own if k in BELOW else own) / len(known)
        if k == 'below_baseline_share':
            average = 1 - own / total if total else None
    if x['per'] == 'average':
        if known and _below_zero(room, ahead > 1):
            failed = not unknown
            shown = 'nothing to undercut' if average is None else f'{100 * average:.4g}%' if k == 'below_baseline_share' else _amount(round(average, 1), x['measure'])
            why.append(('the gap is too small: ' if k in BELOW else '') + f'{shown} on average' + (' over the known ones' if unknown else ''))
    elif bad:
        failed = bad > (1 - x.get('share', 1)) * n * ahead + 1e-9
        if failed or unknown:
            wrong = sum(a > b for b, a in known)
            why.append(f'{bad} of {n} {each}s do not meet it' + (f', {wrong} the wrong way round ({name} larger than under {baseline})' if wrong else ''))
    if unknown:
        why.append(f'{name} unknown for {unknown} of {n} {each}s')
    if not n:
        why.append('no scheduled attempt calls a model')
    return dict(state=FAILED if failed else UNKNOWN if unknown or not n else MET, unit=each, scheduled=n, unknown=unknown,
                meeting=len(known) - bad, average=None if average is None else round(average, 4), why='; '.join(why) or None)


def _judge_wide(k, v, attempts, ahead):
    """One model, one agent version or few faults over `attempts` (None: not there). Missing values count as in `_judge`."""
    if k == 'model':  # an attempt that a fault stopped before the first answer used none; the fault condition judges it
        attempts = [a for a in attempts if (a or {}).get('fault') is not True]
    n = len(attempts)
    if k == 'max_fault_share':
        seen = [(a or {}).get('fault') for a in attempts]
        faults, unknown, what = sum(x is True for x in seen), sum(type(x) is not bool for x in seen), 'machine fault or failed work'
        failed = faults > v * n * ahead + 1e-9
        why = [f'{faults} of {n} attempts'] if failed else []
    else:
        if k == 'model':
            seen = [{base_model(x) for x in _whole(a).get('models') or ()} for a in attempts]
            unknown, what, want = sum(not x or 'unknown' in x for x in seen), 'model', v if v == SAME else base_model(v)
        else:
            seen = [{x} if isinstance(x := (a or {}).get('agent_version'), str) else set() for a in attempts]
            unknown, what, want = sum(not x for x in seen), 'agent version', v['expect']
        count = {x: sum(x in s for s in seen) for x in sorted({x for s in seen for x in s} - {'unknown'})}
        failed = len(count) > 1 if want == SAME else bool(count.keys() - {want})
        why = ['seen ' + ', '.join(f'{x} in {c}' for x, c in count.items()) + f' of {n} attempts'] if failed else []
    if unknown:
        why.append(f'{what} unknown for {unknown} of {n} attempts')
    if not n:
        why.append('no scheduled attempt calls a model')
    return dict(state=FAILED if failed else UNKNOWN if unknown or not n else MET, unit='attempt', scheduled=n, unknown=unknown, why='; '.join(why) or None)


def _conditions(m, by, look=False):
    """Every declared condition judged over all attempts and, for an arm, per task type: another type cannot supply the
    evidence for one. `look`: the schedule of `m` is only the part that has run."""
    if not _declares(m):
        return []
    types, runs = m['task_types'], m['schedule']
    free = {k[1] for v in by.values() for k, a in v.items() if _no_llm(a)}  # tasks that call no model have nothing to show
    keys = sorted(k for k in _scheduled(m, by) if k[1] not in free)
    ahead = m['blocks'] * len(m['arms']) / len(runs) if look else 1.0
    out = [dict(condition=x, text=_condition_text(x, m['baseline']), **_judge(x, m['baseline'], by, keys, ahead),
                by_task_type={t: _judge(x, m['baseline'], by, [k for k in keys if types.get(k[1]) == t], ahead) for t in sorted(set(types.values()))})
           for x in m.get('conditions', ())]
    every = [by.get(s['arm'], {}).get(k) for s in runs for k in keys if k[0] == s['block']]
    return out + [dict(condition={k: m[k]}, text=_wide_text(k, m[k]), **_judge_wide(k, m[k], every, ahead)) for k in WIDE if k in m]


def _not_met(m, judged):
    """{(arm, task type): why its conditions are not met, one text each}; an empty list when all of them are."""
    out = {}
    for lab in (a['label'] for a in m['arms'] if a['label'] != m['baseline']):
        for t in sorted(set(m['task_types'].values())):
            out[lab, t] = []
            for c in judged:
                if c['condition'].get('arm', lab) in (lab, m['baseline']):  # one without an arm holds for all of them
                    bad = next((x for x in (c, c.get('by_task_type', {}).get(t, c)) if x['state'] != MET), None)
                    if bad:
                        part = '' if bad is c else f' for {t}'
                        out[lab, t].append(f"{'cannot be judged' if bad['state'] == UNKNOWN else 'failed'}{part}: {c['text']} ({bad['why']})")
    return out


def _why(blocked):
    return '; '.join(dict.fromkeys(x for v in blocked.values() for x in v))


# ---- report ----------------------------------------------------------------------------------------------------------

def _boot(units, seed, reps):
    """Seeded 95% percentile interval of sum(num)/sum(den) resampling whole tasks (units = [(num, den)])."""
    rng, vals = random.Random(seed), []
    for _ in range(reps):
        s = rng.choices(units, k=len(units))
        d = sum(u[1] for u in s)
        vals.append(sum(u[0] for u in s) / d if d else 0.0)
    vals.sort()
    return vals[int(0.025 * reps)], vals[int(0.975 * reps) - 1]


def _rate(vals):
    return round(vals, 4) if vals is not None else None


def _workflow(attempts):
    """Per-attempt means of what the whole attempt used, failed attempts included. A mean is None as soon as one
    attempt did not report the field: unknown is never averaged in as zero."""
    def mean(vals):
        return None if not vals or None in vals else round(sum(vals) / len(vals), 4)
    cost = [a.get('cost') or {} for a in attempts]
    fresh = [None if None in (t := [c.get(k) for k in ('input_tokens', 'cache_read_tokens', 'cache_write_tokens')])
             else t[0] - t[1] - t[2] for c in cost]
    fresh = [None if f is None or f < 0 else f for f in fresh]  # parts above the total: the split is unusable, not negative
    return dict(calls=mean([c.get('calls') for c in cost]), failed_calls=mean([c.get('failed_calls') for c in cost]),
                fresh_input_tokens=mean(fresh), cache_read_tokens=mean([c.get('cache_read_tokens') for c in cost]),
                cache_write_tokens=mean([c.get('cache_write_tokens') for c in cost]),
                output_tokens=mean([c.get('output_tokens') for c in cost]),
                wall_s=mean([a['ended_at'] - a['started_at'] for a in attempts]), check_s=mean([a.get('check_s') for a in attempts]),
                **{k: mean([c.get(k) for c in cost]) for k in ('first_prompt_tokens', 'peak_prompt_tokens', 'compressions')})


def _exact(*attempts):
    """Every call of these attempts reported its usage and none is known to be missing, so their cost is one number and not a lower
    bound. Not even a gap of known size will do here: the paired interval can narrow when one ratio moves (paired.verdict)."""
    return all(lo == hi for lo, hi in (ev.cost_bounds(a['cost']) for a in attempts))


def _cell(attempts):
    n, k = len(attempts), sum(a['passed'] for a in attempts)
    span = add(ev.cost_bounds(a['cost']) for a in attempts)
    known = [a for a in attempts if a['cost']['status'] == 'known']
    spent = sum(a['cost']['weighted'] for a in known)
    kpass = sum(a['passed'] for a in known)
    w = outcomes.wilson(k, n)
    return dict(attempts=n, passes=k, pass_rate=round(k / n, 4), wilson95=[round(x, 4) for x in w],
                cost_known_attempts=len(known), cost_unknown_attempts=n - len(known), cost_incomplete_attempts=sum(not _exact(a) for a in attempts),
                cost_per_attempt=round(spent / len(known), 4) if known else None,
                cost_per_success=round(spent / kpass, 4) if kpass else None,
                # the two figures above describe the attempts of known cost; these every attempt, for every pass
                cost_per_attempt_bounds=public([x / n for x in span]), cost_per_success_bounds=public([x / k for x in span]) if k else None,
                per_attempt=_workflow(attempts),
                # None for manifests from before models were recorded
                models=sorted({x for a in attempts for x in a['cost']['models']}) if all('models' in a['cost'] for a in attempts) else None)


def _pairs(base, arm):
    out = {}
    for key in base.keys() & arm.keys():
        out.setdefault(key[1], []).append((base[key], arm[key]))
    return out  # task -> [(base attempt, arm attempt)]


def _other_models(pairs):
    """How many pairs ran on models that have none in common: their cost differs by the model, whatever the arm did. A model that only
    one side adds (a cheap one that writes the summary) is part of the arm. Attempts that name no model say nothing."""
    seen = [[{base_model(x) for x in a['cost'].get('models') or () if x != 'unknown'} for a in p] for v in pairs.values() for p in v]
    return sum(bool(b and a and not b & a) for b, a in seen)


def _scheduled(m, by):
    """Every (block, task, attempt) that each arm was scheduled to run. Repeats per task are not in the experiment
    manifest: any run that has an attempt shows that all of them should."""
    each = {(t, 1) for t in m['task_types']} | {k[1:] for v in by.values() for k in v}
    return {(b, *k) for b in {s['block'] for s in m['schedule']} for k in each}


def _newcombe_paired(a, b, c, d):
    """Newcombe (1998) method 10 95% interval for p_arm - p_base over paired attempts. a both pass, b arm only,
    c base only, d both fail. Treats attempts as independent, so it is the optimistic side of the hull."""
    n = a + b + c + d
    p1, p2 = (a + b) / n, (a + c) / n
    l1, u1 = outcomes.wilson(a + b, n)
    l2, u2 = outcomes.wilson(a + c, n)
    den = (a + b) * (c + d) * (a + c) * (b + d)
    phi = (a * d - b * c) / math.sqrt(den) if den else 0.0
    lo = (p1 - l1, u2 - p2)
    hi = (u1 - p1, p2 - l2)
    dd = p1 - p2
    return (dd - math.sqrt(max(0.0, lo[0] ** 2 + lo[1] ** 2 - 2 * phi * lo[0] * lo[1])),
            dd + math.sqrt(max(0.0, hi[0] ** 2 + hi[1] ** 2 - 2 * phi * hi[0] * hi[1])))


def _compare(pairs, margin, seed, reps, tag, target=TARGET_SAVING, unpaired=0):
    """Arm against baseline over `pairs`. `unpaired` scheduled pairs are not in it, because a run is missing or invalid:
    the figures describe the others and no verdict gives a direction, since those may have been the ones against it."""
    nt, npair = len(pairs), sum(len(v) for v in pairs.values())
    both = sum(b['passed'] and a['passed'] for v in pairs.values() for b, a in v)
    neither = sum(not b['passed'] and not a['passed'] for v in pairs.values() for b, a in v)
    arm_only = sum(a['passed'] and not b['passed'] for v in pairs.values() for b, a in v)
    base_only = sum(b['passed'] and not a['passed'] for v in pairs.values() for b, a in v)
    out = dict(paired_tasks=nt, paired_attempts=npair, both_pass=both, both_fail=neither, arm_only_pass=arm_only,
               base_only_pass=base_only, quality_difference=None, interval95=None, quality_bound=None,
               tasks_for_quality=min_tasks(margin), cost_change=None, cost_ratio=None,
               unpaired_attempts=unpaired, verdict='too little data',
               capture_gap_attempts=sum('capture_gap' in x['cost'] for v in pairs.values() for p in v for x in p))
    if not npair:  # no paired attempt at all (pairs only holds tasks with at least one pair)
        return out
    q = [(sum(a['passed'] - b['passed'] for b, a in v), len(v)) for v in pairs.values()]
    d = sum(u[0] for u in q) / npair
    blo, bhi = _boot(q, f'{seed}:{tag}:q', reps)
    nlo, nhi = _newcombe_paired(both, arm_only, base_only, neither)
    lo, hi = min(blo, nlo), max(bhi, nhi)  # hull: the wider of the task bootstrap and the paired Newcombe interval
    # `interval95` describes these tasks; "no worse" is a claim about tasks like them, so it has its own bound and floor
    bound = quality_bound([u[0] / u[1] for u in q])
    out.update(quality_difference=round(d, 4), interval95=[round(lo, 4), round(hi, 4)], quality_bound=round(bound, 4))
    known = [[(b, a) for b, a in v if _exact(b, a)] for v in pairs.values()]
    cu = [(sum(a['cost']['weighted'] - b['cost']['weighted'] for b, a in kv), len(kv)) for kv in known if kv]
    if cu:
        n = sum(u[1] for u in cu)
        bm = sum(b['cost']['weighted'] for kv in known for b, a in kv) / n
        clo, chi = _boot(cu, f'{seed}:{tag}:c', reps)
        diff = sum(u[0] for u in cu) / n
        rel = (lambda x: round(x / bm, 4)) if bm else (lambda x: None)
        out['cost_change'] = dict(known_pairs=n, total_pairs=npair, known_tasks=len(cu), total_tasks=nt,
                                  eligible=nt >= MIN_TASKS and n == npair and not unpaired,  # a pair left out may have been the dear one
                                  mean_difference=round(diff, 4), interval95=[round(clo, 4), round(chi, 4)],
                                  relative_change=rel(diff), relative_interval95=[rel(clo), rel(chi)])
    out['cost_ratio'] = _cost_ratio(pairs, target, unpaired)
    if nt >= MIN_TASKS and npair >= MIN_PAIRS:
        # where nothing passes the arm cannot do worse, so equal rates say nothing about quality (a broken check, an agent that is signed out)
        out['verdict'] = ('inconclusive' if unpaired or neither == npair else 'quality cost detected' if hi < 0
                          else 'non-inferior within margin' if nt >= min_tasks(margin) and bound >= -margin else 'inconclusive')
    return out


def _sum4(attempts):
    return {k: sum(a['cost'][k] for a in attempts) for k in paired.COMPONENTS}


def _cost_ratio(pairs, target, unpaired=0):
    """Paired cost ratio arm/base with the task as the unit: per task, ln(sum of arm units / sum of base units) over the
    task's pairs with known cost; geometric mean over tasks with a Student-t 95% interval (benchmarks/paired_intervals.py),
    an exact sign-flip p, the observed σ (the planning input for the next run), the smallest saving this many tasks
    detects, and the same analysis at every price corner (paired.CORNERS) from the token counts. The figures describe the
    pairs of known cost; with an unknown pair (`unknown_pairs`) or a scheduled pair that is
    not there (`unpaired`) the verdict gives no direction."""
    d, four, unreported, unknown, lopsided = [], [], False, 0, 0
    for _, v in sorted(pairs.items()):
        kv = [(b, a) for b, a in v if _exact(b, a)]
        unknown += len(v) - len(kv)
        sb, sa = sum(b['cost']['weighted'] for b, _ in kv), sum(a['cost']['weighted'] for _, a in kv)
        lopsided += bool(kv) and paired.left_out([(sb, sa)])  # one arm used nothing: no ratio, but not nothing to say
        if kv and sb > 0 and sa > 0:
            d.append(math.log(sa / sb))
            unreported |= any(k in x['cost'] and x['cost'][k] is None for p in kv for x in p for k in paired.COMPONENTS)
            with contextlib.suppress(KeyError, TypeError):
                four.append((_sum4([b for b, _ in kv]), _sum4([a for _, a in kv])))
    iv = paired.ratio_interval(d)
    out = dict(unit='task', tasks=len(d), method='paired log ratio, Student-t 95%', ratio=None, interval95=None,
               sd_log_ratio=None, signflip_p=None, detectable_saving=None, tasks_needed=None, target_saving=target,
               verdict=paired.verdict(iv, unknown=unknown + lopsided + unpaired), unknown_pairs=unknown, price_corners=None)
    if iv is None:
        return out
    var = not iv['degenerate']
    det = paired.detectable_saving(iv['sd_log_ratio'], len(d)) if var else None
    out.update(ratio=round(iv['ratio'], 4), interval95=[round(x, 4) for x in iv['interval']],
               sd_log_ratio=round(iv['sd_log_ratio'], 4), signflip_p=round(paired.signflip_p(d), 4),
               detectable_saving=None if det is None else round(det, 4),
               tasks_needed=paired.pairs_needed(iv['sd_log_ratio'], target) if var else None)
    if unreported or unknown or unpaired:
        out['price_corners'] = dict(robust='unreliable', corners=[],
                                    reason='some calls did not report cache reads or writes: the token split is unknown' if unreported
                                    else f'{unknown} pairs have an unknown cost' if unknown
                                    else f'{unpaired} scheduled pairs are missing')
    elif len(four) == len(d):
        # priced() takes input_tokens as the whole prompt (cache reads and writes inside it). A sum that is smaller than
        # its own cache tokens means the source reports input without cache, and every corner would be wrong.
        if any(x['input_tokens'] < x['cache_read_tokens'] + x['cache_write_tokens'] for pair in four for x in pair):
            out['price_corners'] = dict(robust='unreliable', corners=[],
                                        reason='input_tokens is smaller than its cache tokens: the token split is not whole-prompt')
        else:
            out['price_corners'] = paired.corner_robustness(four)
    return out


def _exposure_summary(expect, observations):
    n = len(observations)
    missing = sum(item is None for item in observations)
    if missing:
        return dict(expect=expect, attempts=n, with_marker=None, covered=None,
                    share=None, ok=False, missing_evidence=missing)
    hit = sum(item['with_marker'] for item in observations)
    covered = sum(item['covered'] for item in observations)
    if not n:
        ok = False
    elif expect == 'present':
        ok = hit / n >= MIN_EXPOSED
    else:
        ok = covered / n >= MIN_EXPOSED and (n - hit) / n >= MIN_EXPOSED  # not 1 - MIN_EXPOSED, which is 0.19999999999999996
    return dict(expect=expect, attempts=n, with_marker=hit, covered=covered,
                share=round(hit / n, 4) if n else None, ok=ok)


def _exposure(m, by, home, tool_rows=None, meta=None):
    """Per-arm exposure overall and by task type, from metadata captured in
    the eval manifest at execution time.

    'present' passes when at least MIN_EXPOSED of the attempts show the marker;
    'absent' needs coverage as well as absence. An old run, missing observation,
    or changed declaration cannot pass. Explicit `tool_rows` is a test seam;
    a normal report never scans live tool history to reconstruct exposure.
    """
    decl = {a['label']: a['exposure'] for a in m['arms'] if 'exposure' in a}
    if not decl:
        return {}, {}
    if tool_rows is not None and meta is None:
        meta = sources.load_sessions(home)
    out, typed = {}, {}
    types = m['task_types']
    for lab, x in decl.items():
        all_attempts, by_type = [], {t: [] for t in sorted(set(types.values()))}
        for key, a in by.get(lab, {}).items():
            # Attempts of tasks declared llm:false can neither show a marker nor be covered.
            if (a.get('cost') or {}).get('reason') == 'declared no llm':
                continue
            observation = (ev.saved_exposure(a, x) if tool_rows is None
                           else ev.exposure_evidence(home, a, x, tool_rows=tool_rows, meta=meta))
            all_attempts.append(observation)
            task_type = types.get(key[1])
            if task_type in by_type:
                by_type[task_type].append(observation)
        out[lab] = _exposure_summary(x['expect'], all_attempts)
        typed[lab] = {t: _exposure_summary(x['expect'], attempts) for t, attempts in by_type.items()}
    return out, typed


def _scoping_warnings(m, by):
    """An arm restricted to its own profiles (or the suite's) should have nothing older than the attempt in its window. If it does, the
    arm command most likely resumed an existing session (hermes --resume, a long-lived gateway), and scoping left that
    session's calls out of the arm's cost."""
    out = []
    for a in m['arms']:
        if not (a.get('profiles') or m.get('suite_profiles')):
            continue
        n = sum((x.get('cost') or {}).get('excluded_calls', 0) > 0 for x in by.get(a['label'], {}).values())
        if n:
            out.append(f"arm {a['label']!r}: {n} attempts had calls from sessions older than the attempt in its own "
                       "profile and they were left out of cost; if the arm resumes a session, its cost is understated")
    return out


def _collect(home, m):
    """(attempts per arm, missing run ids, invalid runs, capture state per run, how they were priced) of the scheduled runs. The last
    is the status and the words of pricing.align."""
    by, used = {}, []  # by: arm -> {(block, task, attempt): attempt}
    missing, invalid, captured = [], [], {}
    for s in m['schedule']:
        try:
            r = ev.load_manifest(home, s['run_id'])
        except ev.SuiteError:
            missing.append(s['run_id'])
            continue
        arm = next(a for a in m['arms'] if a['label'] == s['arm'])
        want = arm['env']
        env = r.get('env') or {}
        if (r['suite_sha256'] != m['suite_sha256'] or r['label'] != s['arm'] or not isinstance(env, dict)
                or any(env.get(k) != v for k, v in want.items())
                or env.get('TOKENSCOPE_ARM') != hashlib.sha256(s['arm'].encode()).hexdigest()):
            invalid.append(dict(run_id=s['run_id'], reason='suite hash, label or environment differs from the experiment manifest'))
            continue
        want_prof = arm.get('profiles') or m.get('suite_profiles')  # the arm's own, else the suite's config.profiles at the first run
        if r.get('attribution') != ev.ATTRIBUTION or sorted(r.get('profiles') or []) != sorted(want_prof or []):
            # cost frozen by another attribution method or another profile set: pairing it would mix methods across arms
            invalid.append(dict(run_id=s['run_id'], reason=f"cost attributed by {r.get('attribution', 'time window (old)')} "
                                f"over profiles {r.get('profiles') or 'all'}; this experiment needs {ev.ATTRIBUTION} over "
                                f"{want_prof or 'all profiles'}. Re-run it"))
            continue
        captured[s['run_id']] = s['arm'], ev._captured(r)
        used.append((s, r))
    # the runs of a resumed experiment may have been priced with other multipliers: one set for all of them, or no verdict on cost
    priced, priced_note, costed = ev.priced_alike(*(r for _, r in used))
    for (s, _), attempts in zip(used, costed):
        for a in attempts:
            by.setdefault(s['arm'], {})[(s['block'], a['task'], a['attempt'])] = a
    return by, missing, invalid, captured, (priced, priced_note)


def report(home, name, resamples=2000, seed=0, tool_rows=None, meta=None):
    """tool_rows / meta: explicit exposure fixtures for tests; normal reports use saved evidence."""
    m = load_manifest(home, name)
    by, missing, invalid, captured, (priced, priced_note) = _collect(home, m)
    unlike = priced_note if priced in ev.pricing.UNLIKE else None
    judged = _conditions(m, by)
    blocked = _not_met(m, judged)
    types = m['task_types']
    expo, expo_by_type = _exposure(m, by, home, tool_rows, meta)
    labels = [a['label'] for a in m['arms']]
    arms, comps, tnames = {}, [], sorted(set(types.values()))
    for lab in labels:
        arms[lab] = dict(kind=next(a['kind'] for a in m['arms'] if a['label'] == lab), types={})
        for t in tnames:
            at = [a for k, a in by.get(lab, {}).items() if types.get(k[1]) == t]
            if at:
                arms[lab]['types'][t] = _cell(at)
    recs, sched = {}, _scheduled(m, by)
    for t in tnames:
        eligible = []
        due = {k for k in sched if types.get(k[1]) == t}
        for lab in labels:
            if lab == m['baseline']:
                continue
            base = {k: a for k, a in by.get(m['baseline'], {}).items() if types.get(k[1]) == t}
            arm = {k: a for k, a in by.get(lab, {}).items() if types.get(k[1]) == t}
            c = dict(arm=lab, task_type=t, **_compare(_pairs(base, arm), m['margin'], seed, resamples, f'{lab}:{t}',
                                                      m.get('target_saving', TARGET_SAVING), len(due - (base.keys() & arm.keys()))))
            cc = c['cost_change']
            # A passing aggregate cannot supply treatment evidence for a type where the marker was absent.
            bad = [x for x in (m['baseline'], lab) if x in expo and (not expo[x]['ok'] or not expo_by_type[x][t]['ok'])]
            c['exposure_failed'] = bad
            if judged:
                c['conditions_not_met'] = blocked[lab, t]
            # a batch arm has to make fewer calls than its baseline, or the batching never happened and a cost
            # difference is something else. None: not a batch arm, or calls unknown.
            c['batched'] = None
            if arms[lab]['kind'] == 'batch' and base and arm:
                n0, n1 = (arms[x]['types'][t]['per_attempt']['calls'] for x in (m['baseline'], lab))
                c['batched'] = None if n0 is None or n1 is None else n1 < n0
            cr = c['cost_ratio']
            c['priced_differently'] = unlike
            if unlike:  # the figures stay, without a direction
                for part, no in ((cc, dict(eligible=False)), (cr, dict(verdict='inconclusive', price_corners=None))):
                    if part is not None:
                        part.update(no)
            c['recorded_differently'] = ev.recorded_differently(base.values(), arm.values())
            # kind 'other' may be a comparison of models; every other kind says that the context is what differs
            c['other_models'] = 0 if arms[lab]['kind'] == 'other' else _other_models(_pairs(base, arm))
            # cost must be down on two estimands: the total (additive cost_change, dominated by large tasks) and the
            # typical task (paired log-ratio t interval). Requiring both (an intersection-union rule) cannot raise the
            # false-claim rate above the t interval's; it costs power. The t interval is what holds the rate near 5%: the
            # additive percentile bootstrap alone claimed ~10% two-sided at 12 tasks (benchmarks/reports/paired-intervals.json)
            # A scheduled pair that is not there leaves both verdicts inconclusive (_compare), so it blocks this too (#133).
            # A saving that holds only at some assumed prices is not a verdict: when the token split is known, the ratio
            # must say 'saves' at every price corner too (paired.CORNERS); without a split the corners cannot be run.
            pc = None if cr is None else cr['price_corners']
            c['recommended'] = (c['verdict'] == 'non-inferior within margin' and cc is not None and cc['eligible']
                                and cc['interval95'][1] < 0 and cr is not None and cr['verdict'] == 'saves' and not bad and not blocked[lab, t]
                                and not unlike and not c['recorded_differently'] and not c['other_models']
                                and (arms[lab]['kind'] != 'batch' or c['batched'] is True)
                                and (pc is None or pc['robust'] == 'saves'))
            comps.append(c)
            if c['recommended']:
                eligible.append((cr['ratio'], lab))
        recs[t] = dict(arm=min(eligible)[1], eligible=sorted(x[1] for x in eligible)) if eligible else None
    return dict(schema=SCHEMA, label=LABEL, experiment=m['experiment'], baseline=m['baseline'], margin=m['margin'],
                resamples=resamples, seed=seed, status=m.get('status', 'incomplete'), missing_runs=missing, invalid_runs=invalid, arms=arms,
                **(dict(conditions=judged, no_result={f'{lab} / {t}': v for (lab, t), v in blocked.items() if v}) if judged else {}),
                exposure=expo, exposure_by_task_type=expo_by_type,
                comparisons=comps, capture=[dict(run_id=k, arm=arm, **(c or dict(profiles=None, notes=[ev.NOT_COMPARED]))) for k, (arm, c) in captured.items()],
                pricing=dict(status=priced, note=priced_note), recommendations=recs, caveats=CAVEATS + _scoping_warnings(m, by))


def _n(x):
    return 'unknown' if x is None else f'{x:,.0f}'


def _f(x, spec='.2f'):
    return 'undefined' if x is None else format(x, spec)


def render(r):
    lines = []
    if r.get('no_result'):
        whole = len(r['no_result']) == len(r['comparisons'])
        same = dict.fromkeys(x for v in r['no_result'].values() for x in v)
        lines = [f"no result about the treatment{'' if whole else ' for ' + ', '.join(r['no_result'])}, whatever the figures below say:",
                 *(f'  - {x}' for x in same)]
    lines += [f"tokenscope compress-experiment report: {r['experiment']} (baseline {r['baseline']}, status {r['status']})", r['label']]
    if r['missing_runs']:
        lines.append(f"missing eval runs (left out): {', '.join(r['missing_runs'])}")
    if r['invalid_runs']:
        lines.append(f"invalid eval runs (left out): {', '.join(i['run_id'] for i in r['invalid_runs'])}")
        why = {}
        for i in r['invalid_runs']:
            why.setdefault(i['reason'], []).append(i['run_id'])
        lines += [f"  {'all of them' if len(why) == 1 else ', '.join(ids)}: {reason}" for reason, ids in why.items()]
    if r['missing_runs'] or r['invalid_runs']:
        lines.append('note: the per-arm cells below include attempts that are unpaired because those runs are left out')
    for lab, a in r['arms'].items():
        for t, c in a['types'].items():
            per = c['cost_per_success_bounds'] if c['cost_incomplete_attempts'] else None
            lines.append(f"  {lab:<14}{t:<14}n={c['attempts']:<4} pass {c['pass_rate']:.2f} (95% {c['wilson95']})  "
                         f"cost/attempt {_f(c['cost_per_attempt'])} ({c['cost_unknown_attempts']} unknown"
                         + (f", {c['cost_incomplete_attempts']} not complete" if per else '') + ')  '
                         f"cost/success {span_text(per) if per else _f(c['cost_per_success'])}")
            w = c['per_attempt']
            if w['calls']:
                lines.append(f"  {'':<28}per attempt: calls {_f(w['calls'])}, failed {_f(w['failed_calls'])}, fresh {_n(w['fresh_input_tokens'])}, "
                             f"cache read {_n(w['cache_read_tokens'])}, cache write {_n(w['cache_write_tokens'])}, "
                             f"output {_n(w['output_tokens'])}, wall {_f(w['wall_s'], '.1f')} s")
            if c['models']:
                lines.append(f"  {'':<28}models {', '.join(c['models'])}; first prompt {_n(w['first_prompt_tokens'])}, largest {_n(w['peak_prompt_tokens'])}, "
                             f"compressions {'unknown' if w['compressions'] is None else _f(w['compressions'])}, check {_f(w['check_s'], '.1f')} s of the wall time")
    said = {}
    for c in r['capture']:
        for x in c['notes']:
            said.setdefault(x, set()).add(c['arm'])
    lines += [f"capture ({', '.join(sorted(arms))}): {x}" for x, arms in said.items()]
    lines += [f"pricing: {r['pricing']['note']}"] if r['pricing']['note'] else []
    lines.append('paired against baseline:')
    for c in r['comparisons']:
        q = 'n/a' if c['quality_difference'] is None else f"{c['quality_difference']:+.3f} (95% {c['interval95']})"
        cc = c['cost_change']
        cost = 'n/a' if cc is None else (f"{cc['mean_difference']:+.3f} (95% {cc['interval95']}, known cost for "
                                         f"{cc['known_pairs']}/{cc['total_pairs']} pairs, {cc['known_tasks']}/{cc['total_tasks']} tasks)")
        lines.append(f"  {c['arm']} / {c['task_type']}: {c['verdict'].upper()}  tasks {c['paired_tasks']}, discordant "
                     f"{c['arm_only_pass']} arm-only / {c['base_only_pass']} base-only; quality {q}; cost {cost}")
        cr = c.get('cost_ratio')
        if cr and cr['ratio'] is not None:
            pc = cr['price_corners']
            lines.append(f"    cost ratio {cr['ratio']:.3f} (95% {cr['interval95']}, {cr['tasks']} tasks, sign-flip p {cr['signflip_p']}): "
                         f"{cr['verdict']}; σ {cr['sd_log_ratio']}, smallest detectable saving {_pct(cr['detectable_saving'])}, "
                         f"{_pct(cr['target_saving'])} needs ~{cr['tasks_needed'] or ('?' if cr['verdict'] == 'no variation' else '>10000')} tasks"
                         + (f"; across price corners: {pc['robust']}" if pc else '')
                         + (f"; {cr['unknown_pairs']} of {c['paired_attempts']} pairs have an unknown cost" if cr['unknown_pairs'] else ''))
        if c['quality_bound'] is not None:
            short = c['paired_tasks'] < c['tasks_for_quality']
            lines.append(f"    quality on tasks like these: may be {c['quality_bound']:+.3f} or worse at 2.5%, margin -{r['margin']}"
                         + (f"; needs at least {c['tasks_for_quality']} different tasks, has {c['paired_tasks']}" if short else ''))
        if c['paired_attempts'] and c['both_fail'] == c['paired_attempts']:
            lines.append('    no attempt passed in either arm, so this says nothing about quality: not recommended. Try the check command of a task by hand')
        if c['unpaired_attempts']:
            lines.append(f"    {c['unpaired_attempts']} of {c['paired_attempts'] + c['unpaired_attempts']} scheduled pairs are missing "
                         'and may have gone the other way: no verdict, not recommended')
        if c['capture_gap_attempts']:
            lines.append(f"    {c['capture_gap_attempts']} attempts have use that their source counted and stored no call for, so their cost is not known: "
                         'no saving is shown')
        if c.get('priced_differently'):
            lines.append('    not priced alike (see pricing above): no verdict on cost, not recommended')
        if c.get('recorded_differently'):
            lines.append(f"    not recorded the same way: {c['recorded_differently']}; not recommended")
        if c.get('other_models'):
            lines.append(f"    {c['other_models']} of {c['paired_attempts']} pairs ran on different models in the two arms, so the cost difference may be "
                         'the model\'s; not recommended')
        if c.get('batched') is False:
            lines.append('    batching check: this arm did not make fewer calls than the baseline; not recommended')
        if c.get('conditions_not_met'):
            lines.append('    conditions not met: no result about the treatment (above); not recommended')
        if c.get('exposure_failed'):
            lines.append(f"    exposure check failed for {', '.join(c['exposure_failed'])}: the arm or task type did not run as declared; not recommended")

    def exposure_line(label, x):
        if x.get('missing_evidence'):
            return (f"exposure {label}: stored evidence missing or invalid for {x['missing_evidence']}/{x['attempts']} attempts; "
                    "re-run with --restart --force to capture it -> FAILED")
        return (f"exposure {label}: marker in {x['with_marker']}/{x['attempts']} attempts, tool results in {x['covered']} "
                f"(expected {x['expect']}) -> " + ('ok' if x['ok'] else 'FAILED'))

    for lab, x in r.get('exposure', {}).items():
        lines.append(exposure_line(lab, x))
        for t, check in r.get('exposure_by_task_type', {}).get(lab, {}).items():
            lines.append('  ' + exposure_line(f'{lab} / {t}', check))
    lines += [f"condition {c['state'].upper()}: {c['text']}" + (f" ({c['why']})" if c['why'] else '') for c in r.get('conditions', ())]
    for t, rec in r['recommendations'].items():
        lines.append(f"recommendation for {t}: " + (f"{rec['arm']} (non-inferior, cost down; eligible {rec['eligible']})" if rec
                                                    else f'no recommendation for {t}'))
    lines += ['caveats:', *(f'  - {c}' for c in r['caveats'])]
    return '\n'.join(lines)


# ---- CLI -------------------------------------------------------------------------------------------------------------

def _err(msg):
    print(f'tokenscope compress-experiment: {msg}', file=sys.stderr)
    return CONFIG


def list_experiments(home):
    out = []
    for p in sorted(exp_dir(home).glob('*.json')):
        try:
            m = load_manifest(home, p.stem)
        except ExpError:
            continue
        done = sum(v == 'complete' for v in m['runs'].values())
        out.append(dict(experiment=m['experiment'], status=m.get('status', 'incomplete'), runs_complete=done,
                        runs_total=len(m['runs']), started=m.get('started')))
    return out


def _guard(fn, *a):
    """fn(*a); content of a manifest that passed load but is malformed becomes ExpError (exit 3). Used only on read paths."""
    try:
        return fn(*a)
    except (KeyError, TypeError, AttributeError, StopIteration, IndexError):
        raise ExpError('malformed experiment or eval manifest') from None


def run(args):
    home = sources.hermes_home(args.home)
    try:
        if args.compress == 'list':
            rows = _guard(list_experiments, home)
            print(json.dumps(rows, indent=2) if args.json else '\n'.join(
                [f"{'experiment':<24}{'status':<12}{'runs':<9}started",
                 *(f"{r['experiment']:<24}{r['status']:<12}{r['runs_complete']}/{r['runs_total']:<7}{r['started']}" for r in rows)]
                if rows else ['no compress experiments']))
            return OK
        if args.compress == 'plan':
            e, suite, _, warns, _ = load(args.file)
            total, llm = counts(e, suite)
            if args.json:
                print(json.dumps(dict(schema=SCHEMA, experiment=e['experiment'], schedule=schedule(e), attempts=total,
                                      llm_attempts=llm, warnings=warns, conditions=conditions_text(e), spends_quota=bool(llm), cost_power=power(e, suite),
                                      min_paired_attempts=min_pairs(e.get('margin', 0.05)), min_tasks=min_tasks(e.get('margin', 0.05))), indent=2))
            else:
                print(plan_text(e, suite, warns))
            return OK
        if args.compress == 'run':
            m = run_experiment(home, args.file, args.confirm_spend, args.restart, args.force, args.show_output)
            print(f"{m['experiment']}: {sum(v == 'complete' for v in m['runs'].values())}/{len(m['runs'])} arm-blocks complete; "
                  f"manifest {_path(home, m['experiment'])}")
            return OK
        if not RESAMPLES[0] <= args.resamples <= RESAMPLES[1]:
            return _err(f'--resamples: expected {RESAMPLES[0]} to {RESAMPLES[1]}')
        r = _guard(report, home, args.experiment, args.resamples, args.seed)
        print(json.dumps(r, indent=2) if args.json else _guard(render, r))
        return NO_RESULT if r.get('no_result') else OK
    except Stopped as ex:
        _err(str(ex))
        return NO_RESULT
    except (ExpError, ev.SuiteError, ValueError, FileExistsError) as ex:
        return _err(str(ex) if not isinstance(ex, FileExistsError) else f'{ex} already exists (outcomes or manifest)')
    except OSError as ex:
        return _err(f'{type(ex).__name__}: {ex}')
