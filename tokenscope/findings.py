"""One finding from discovery to its end: which experiments were recorded against it, what they concluded, and whether a
verified improvement still holds (docs/recommendations.md, "Following a finding").

The log is <home>/tokenscope/findings.jsonl, append-only: a `link` line when an experiment is recorded against a finding, a
`result` line when a before/after experiment is stopped (the ledger forgets, so its result cannot be worked out later), a `date`
line when its decision date is moved while it runs.
It holds names the reports already show, times and counts: no session ids, paths or notes. Each line carries a checksum, and
one line that cannot be trusted withholds every verdict read from the log.

Nothing here decides anything. A verdict is `experiment report`'s, `eval compare`'s or `compress-experiment report`'s.
"""

import hashlib
import json
import math
import time
from pathlib import Path

from . import compressexp, evalharness as ev, experiment as ex, outcomes, projects, sources
from .core import base_model

LOG = ('tokenscope', 'findings.jsonl')
VERSION = 1
LATE_S = 60  # an experiment linked later than this after it began is marked: its numbers could already be seen
KINDS = {'period': 'before/after periods: association, not proof', 'eval': 'two runs of one task suite',
         'paired': 'paired arms on one task suite'}
# state -> words. The first three come from the finding itself, the others from the newest experiment linked to it.
STATES = {'needs_evidence': 'needs evidence before a change can be judged', 'observation': 'observation, no change recommended',
          'open': 'open, nothing tried yet', 'planned': 'experiment recorded, no result yet', 'running': 'experiment running',
          'inconclusive': 'inconclusive', 'unconfirmed': 'cheaper on one measure, improvement not verified',
          'rejected': 'hypothesis rejected', 'verified': 'verified improvement',
          'no_longer_holds': 'verified improvement NO LONGER HOLDS', 'withheld': 'verdict withheld'}
# what `--lever` says for a change that is not one Hermes setting
LEVER = {'R01': 'smaller-tool-results', 'R02': 'targeted-reads', 'R03': 'steadier-prefix', 'R04': 'stable-prompt-prefix',
         'R05': 'model-choice', 'R06': 'less-delegation', 'R07': 'fix-top-error', 'R10': 'profile-setup', 'R13': 'smaller-prompts',
         'R14': 'project-setup', 'R15': 'narrower-results', 'R16': 'revert-what-changed'}


class LogError(ValueError):
    """The log cannot be used as it is, or does not know what was asked for."""


# ---- the log -----------------------------------------------------------------------------------------------------------

def log_path(home):
    return Path(home).joinpath(*LOG)


def _sum(o):
    return hashlib.sha256(json.dumps({k: v for k, v in o.items() if k != 'sum'}, sort_keys=True).encode()).hexdigest()[:16]


_TIME = (int, float)
_LINK = dict(finding=str, rule=str, title=str, seen=dict, view=dict, at=_TIME, kind=str, name=str)
_RESULT = dict(finding=str, name=str, at=_TIME, verdict=str, stopped_at=_TIME)
_DATE = dict(finding=str, name=str, at=_TIME, decision=dict)
_OWN = {'period': 'exp', 'eval': 'head', 'paired': 'name'}  # the field a link of this kind cannot do without


def _whole(o):
    if not isinstance(o, dict) or o.get('v') != VERSION or o.get('sum') != _sum(o):
        return False
    want = {'link': _LINK, 'result': _RESULT, 'date': _DATE}.get(o.get('event'))
    return (want is not None and all(isinstance(o.get(k), t) for k, t in want.items())
            and (o['event'] != 'link' or o['kind'] in KINDS and _OWN[o['kind']] in o))


def load(home):
    """(links, damaged). Each link is its line, with its `result` line if there is one. `damaged` is None, or why no verdict
    may be read from the log: any line that cannot be trusted may be the one that says otherwise."""
    try:
        text = log_path(home).read_text(encoding='utf-8')
    except FileNotFoundError:
        return [], None
    except (OSError, UnicodeDecodeError) as e:
        return [], f'the findings log cannot be read ({type(e).__name__})'
    links, bad = {}, 0
    for line in text.split('\n'):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
            ok = _whole(o)
        except (ValueError, RecursionError):
            ok = False
        key = (o['finding'], o.get('kind', 'period'), o['name']) if ok else None
        if ok and o['event'] == 'link' and key not in links:
            links[key] = o
        elif ok and o['event'] == 'result' and key in links and 'result' not in links[key]:
            links[key]['result'] = o
        elif ok and o['event'] == 'date' and key in links and 'result' not in links[key]:
            links[key]['exp']['decision'] = o['decision']
        else:
            bad += 1
    return list(links.values()), f'the findings log is damaged ({bad} unusable line{"s" * (bad > 1)})' if bad else None


def _append(home, o):
    o = dict(o, v=VERSION)
    o['sum'] = _sum(o)
    outcomes._append(log_path(home), json.dumps(o, separators=(',', ':'), allow_nan=False))


def _usable(home):
    links, damaged = load(home)
    if damaged:
        raise LogError(f'{damaged}; nothing was recorded. Check {log_path(home)} and remove by hand what is not whole')
    return links


# ---- recording ---------------------------------------------------------------------------------------------------------

def discover(home, want, days=7, project=None, profiles=None, claude_dir=None):
    """The finding `want` (an id, or a rule with one finding) as optimise reports it now, else as the log first recorded it:
    dict(finding, rule, title, seen, view). An id also says which view found it (--profile, --source), so each is tried."""
    from . import optimise as op
    links = _usable(home)
    views = [('all', None), ('all', profiles or None), ('hermes', None), ('hermes', profiles or None)]
    if op.profile.CLAUDE_AGENT in op.sources.recorded(home):
        views.append(('all', [op.profile.CLAUDE_AGENT]))
    for i, (source, only) in enumerate(views):
        if (source, only) in views[:i]:
            continue
        doc = op.build(home, only, days, source=source, project=project, claude_dir=claude_dir, lifecycle=False)
        f = op.explain(doc, want)
        f = next(x for x in doc['findings'] if x['id'] == f['primary']) if f and 'primary' in f else f
        if f:
            i = f['impact']
            seen = dict(status=f['status'], evidence_level=f['evidence_level'], metric=i['metric'], value=i['value'], qualifier=i['qualifier'],
                        share=i.get('share_of_window_input', i.get('share_of_window_weighted')), days=doc['window_days'])
            view = dict(profiles=only, project=project, source=None if source == 'all' else source)
            return dict(finding=f['id'], rule=f['rule'], title=op.clean(f['title'], 120), seen=seen, view={k: v for k, v in view.items() if v})
    for x in links:
        if x['finding'] == want:
            return {k: x[k] for k in ('finding', 'rule', 'title', 'seen', 'view')}
    raise LogError(f'no single finding {op.clean(want)!r} in the last {days:g} days; `tokenscope optimise --status` lists the ids '
                   '(add --days or --project if it was found with them)')


def link(home, found, kind, name, now=None, **what):
    """Record experiment `name` against the finding discover() returned. LogError when it already is."""
    o = dict(event='link', at=now or time.time(), **found, kind=kind, name=name, **what)
    path = log_path(home)
    outcomes._prepare(path)
    with outcomes._locked(path):
        for x in _usable(home):
            if x['kind'] == kind and x['name'] == name and (kind == 'period' or x['finding'] == o['finding']):
                raise LogError(f"{name} is already recorded against {x['finding']}")
        _append(home, o)
    return o


def period(exp):
    """What a link keeps of an experiment: enough to work out its report, without the note."""
    out = {k: exp[k] for k in ('name', 'lever', 'expected', 'profiles', 'started_at', 'created_at', 'config_at_start')}
    return dict(out, decision=exp['decision']) if exp.get('decision') else out  # one started by an earlier version has none


def moved(home, exp):
    """Note the decision date of a running experiment against its finding, if it has one: the reports that follow a finding read this log."""
    path, fid = log_path(home), of_experiment(home, exp['name'])
    if fid:
        with outcomes._locked(path):
            _usable(home)
            _append(home, dict(event='date', finding=fid, name=exp['name'], at=time.time(), decision=exp['decision']))
    return fid


def of_experiment(home, name):
    """The finding that experiment `name` is recorded against, or None."""
    return next((x['finding'] for x in load(home)[0] if x['kind'] == 'period' and x['name'] == name), None)


def conclude(home, exp, behind=()):
    """Record the result of a stopped experiment, once, if it is linked to a finding: experiment.report over its own fixed
    windows. Returns the line, or None when it is not linked. The first result stays: the ledger only loses rows from here. So
    none is recorded while a ledger cannot be read or lacks the newest usage (`behind`: refresh.behind)."""
    path = log_path(home)
    if not path.exists():
        return None
    mine = lambda links: next((x for x in links if x['kind'] == 'period' and x['name'] == exp['name']), None)
    x = mine(load(home)[0])  # a damaged log is no reason to fail for an experiment it does not know
    if x:
        x = mine(_usable(home))
    if x is None or x.get('result'):
        return x and x['result']
    same = lambda e: {k: v for k, v in json.loads(json.dumps(e)).items() if k != 'decision'}  # noqa: E731 - the store has the last date
    if same(period(exp)) != same(x['exp']):
        raise LogError(f"{exp['name']} is not as it was recorded against {x['finding']} (start, lever or profiles differ); no result was recorded")
    projects.make_key(home)  # a result kept under a key that is not stored could be compared with nothing
    data = Data(home, exp['stopped_at'], behind)
    if data.blind:
        raise LogError(f"{data.blind}; no result was recorded. {data.again(exp['name'])}")
    r = data.report(exp)
    o = dict(event='result', finding=x['finding'], name=exp['name'], at=time.time(), stopped_at=exp['stopped_at'], judged_to=ex.judged_to(exp, exp['stopped_at']), **ex.summary(r),
             warnings=r['config_warnings'])
    if _period_state(r['verdict']) == 'verified':
        o['kept'] = ex.kept(exp, data.rows, data.meta, data.mult, home, r)
    with outcomes._locked(path):
        if mine(_usable(home)).get('result'):
            raise LogError('its result was recorded by another process')
        _append(home, o)
    return o


# ---- what an experiment says -------------------------------------------------------------------------------------------

class Data:
    """The ledger and outcomes, read once and only when an experiment needs them."""

    def __init__(self, home, now, behind=()):
        from . import refresh

        self.home, self.now, self._read = home, now, None
        gone = sources.unreadable(home)
        self.blind = f"the ledger of {', '.join(gone)} cannot be read" if gone else refresh.missing(behind)
        self.stored = not gone and bool(behind)  # what is there can be read

    def again(self, name):
        """What to do for a result that was not kept."""
        return f'Run `tokenscope experiment stop {name}` again once it can be read' + (', or with `--no-ingest` to judge what is stored' if self.stored else '')

    def _get(self, i):
        if self._read is None:
            self._read = (sources.load_attempts(self.home), sources.load_sessions(self.home), sources.load_config(self.home).get('multipliers') or {})
        return self._read[i]

    rows = property(lambda self: self._get(0))
    meta = property(lambda self: self._get(1))
    mult = property(lambda self: self._get(2))

    def report(self, exp):
        tasks, why = ex.load_outcomes(self.home, window_start=ex.window_start(exp, self.now))
        return ex.report(exp, self.rows, self.meta, self.mult, self.home, now=self.now, tasks=tasks, outcomes_reason=why)

    def monitor(self, exp, kept, others):
        tasks, why = ex.load_outcomes(self.home, window_start=exp['started_at'])
        until, name = min([(t, n) for t, n in others if t < self.now], default=(None, None))
        m = ex.monitor(exp, kept, self.rows, self.meta, self.mult, self.home, self.now if until is None else max(until, exp['stopped_at']), tasks, why,
                       [n for t, n in others if t < exp['stopped_at']])
        if until is not None:
            m['notes'].insert(0, f'only calls made before {name} began are compared: it is another change on these profiles')
        return m


def _period_state(v):
    """experiment report's verdict as a state. Only a plain 'improved' is a verified improvement: it needs the pass rate held
    and less spent per accepted task. A limit ('control not checked') or a cost per call alone stays unconfirmed."""
    if v == 'improved':
        return 'verified'
    if v.startswith('rejected') or v == 'worse' or v.endswith('(quality regressed)'):
        return 'rejected'
    return 'unconfirmed' if v.startswith('improved') else 'inconclusive'


def _period(x, links, data):
    e, r = x['exp'], x.get('result')
    out = dict(started_at=e['started_at'], stopped_at=r and r['stopped_at'], linked_after_start=x['at'] - e['started_at'] > LATE_S)
    if r is None:
        if data.blind:
            return dict(out, state='running', verdict=None, reason=data.blind)
        live = data.report(dict(e, stopped_at=None))
        out['decision_at'], waits = live['decision']['at'], live['decision']['state'] == 'waiting'
        return dict(out, state='running', verdict=live['verdict'], reason=f"the verdict comes on {ex._date(out['decision_at'])}" if waits else
                    'the result is recorded when it is stopped' if out['decision_at'] else 'so far; the result is recorded when it is stopped',
                    warnings=live['config_warnings'], _next=live['next'])
    out.update(state=_period_state(r['verdict']), verdict=r['verdict'], reason=r['note'] or None, rel=r['rel'], interval_rel=r['interval_rel'],
               sessions=r['sessions'], quality=r['quality'], outcomes=r['outcomes'], warnings=r['warnings'])
    if out['state'] != 'verified':
        return out
    # another recorded change on these profiles: what came before it can still be judged, what came after it cannot
    others = sorted((y['exp']['started_at'], y['name']) for y in links if y['kind'] == 'period' and y is not x
                    and y['exp']['started_at'] > e['started_at'] and set(y['exp']['profiles']) & set(e['profiles']))
    if data.blind:
        m = dict(result='cannot_tell', reason=data.blind)
    else:
        try:
            m = data.monitor(dict(e, stopped_at=r.get('judged_to', r['stopped_at']), decision=None), r['kept'], others)
            m['notes'] = [w for w in m['notes'] if w not in r['warnings']]
        except (KeyError, TypeError, ValueError):  # written by something else, or not whole although its checksum is
            return dict(out, state='withheld', verdict=None, reason='what its result was measured against cannot be read')
    return dict(out, state='no_longer_holds' if m['result'] == 'no_longer_holds' else 'verified', monitoring=m)


def _manifest(home, run_id):
    """(manifest or None, damaged). A run that was not made yet is not a damaged one."""
    try:
        return ev.load_manifest(home, run_id), False
    except ev.SuiteError:
        return None, ev._manifest_path(home, run_id).exists()


def _eval(x, home):
    """(entry, base run, head run). eval compare's own verdicts. 'verified' also needs its pass-rate interval to rule out the
    drop it calls material: "no detectable change" in a few attempts does not show that quality held."""
    (base, bad_b), (head, bad_h) = _manifest(home, x['base']), _manifest(home, x['head'])
    out = dict(started_at=head and head['started_at'], linked_after_start=bool(head and head['started_at'] < x['at']), base=x['base'], head=x['head'])
    if bad_b or bad_h:
        return dict(out, state='withheld', verdict=None, reason='an eval manifest cannot be read'), None, None
    if not (base and head):
        gone = ' or '.join(n for n, m in ((x['base'], base), (x['head'], head)) if not m)
        return dict(out, state='planned', verdict=None, reason=f'no manifest of {gone}'), None, None
    if base['suite_sha256'] != head['suite_sha256']:
        return dict(out, state='inconclusive', verdict='inconclusive', reason='the two runs used different suites'), None, None
    r, _ = ev.compare_runs(base, head)
    p, c = r['metrics']['pass_rate'], r['metrics']['cost_per_accepted']
    held = p['interval95'][0] >= -ev.PASS_THRESHOLD
    state = ('rejected' if 'regression' in (p['verdict'], c['verdict']) or r['regressed_tasks'] else 'inconclusive' if c['verdict'] != 'improvement'
             else 'verified' if r['overall'] == 'improvement' and held else 'unconfirmed')
    why = (f"cost per accepted attempt: {c['verdict']}" + (f" ({c['reason']})" if c.get('reason') else '') + f"; pass rate: {p['verdict']}"
           + ('' if held else f', and a drop of over {100 * ev.PASS_THRESHOLD:.0f} points is not ruled out'))
    return dict(out, state=state, verdict=r['overall'], reason=why, rel=c['relative_change'], interval_rel=c['interval90'],
                outcomes=[p['base_n'], p['head_n']]), base, head


def _paired(x, home):
    """(entry, manifest). compress-experiment report: verified for the task types it recommends an arm for, rejected when
    every comparison speaks against its arm."""
    out = dict(started_at=None, linked_after_start=False)
    try:
        m = compressexp.load_manifest(home, x['name'])
    except compressexp.ExpError:
        there = compressexp._path(home, x['name']).exists()
        return dict(out, state='withheld' if there else 'planned', verdict=None, reason='its manifest cannot be read' if there else 'not run yet'), None
    began = [r['started_at'] for r in (_manifest(home, s['run_id'])[0] for s in m['schedule']) if r]
    out.update(started_at=min(began, default=None), linked_after_start=bool(began) and min(began) < x['at'])
    if m.get('generation'):
        out['warnings'] = [f"restarted: this is set {m['generation'] + 1} of its runs, the earlier ones are still under eval"]
    if m.get('status') not in ('complete', 'stopped'):  # stopped: its declared conditions failed, so no more runs are due
        return dict(out, state='running', verdict=None, reason='not every scheduled run is there'), m
    r = compressexp.report(home, x['name'])
    name = lambda cs: ', '.join(f"{c['arm']} on {c['task_type']}" for c in cs)
    good = [c for c in r['comparisons'] if c['recommended']]
    against = [c for c in r['comparisons'] if not c.get('conditions_not_met')  # without its conditions nothing speaks against an arm either
               and (c['verdict'] == 'quality cost detected' or (c['cost_ratio'] or {}).get('verdict') == 'costs more')]
    lost = f'; quality or cost spoke against {name(against)}' if against else ''
    if good:
        return dict(out, state='verified', verdict='recommended', reason=f'within its margin and cheaper: {name(good)}{lost}'), m
    if against and len(against) == len(r['comparisons']):
        return dict(out, state='rejected', verdict='not recommended', reason=lost[2:]), m
    if all(c.get('conditions_not_met') for c in r['comparisons']):
        return dict(out, state='inconclusive', verdict='not recommended', reason='no result about the treatment: a declared condition is not met'), m
    return dict(out, state='inconclusive', verdict='not recommended', reason=f'no arm was both within its margin and cheaper{lost}'), m


def _again(kind, a, b):
    """Is run or experiment `b` the same trial as `a`, made again later?"""
    if kind == 'eval':
        return b['started_at'] > a['started_at'] and all(a.get(k) == b.get(k) for k in ('suite_sha256', 'label', 'env'))
    same = lambda m: (m.get('suite_sha256'), m.get('baseline'), m['margin'], [(y.get('label'), y.get('env')) for y in m['arms']])
    return b.get('started', '') > a.get('started', '') and same(a) == same(b)


def _models(m, home):
    """The models a run, or every run of a paired experiment, says its calls used. Empty when an older manifest does not say."""
    runs = [m] if 'attempts' in m else [r for r in (_manifest(home, s['run_id'])[0] for s in m['schedule']) if r]
    return {base_model(x) for r in runs for a in r['attempts'] for x in a['cost'].get('models') or () if x != 'unknown'}


def _suite_lapsed(base, head):
    """experiment.lapsed for attempts: `head` surely costs more than 90% of `base` per accepted attempt, at one set of prices."""
    status, _, runs = ev.priced_alike(base, head)
    b, h = ([(*ev.cost_bounds(a['cost']), a['passed']) for a in attempts] for attempts in runs)
    return (min(len(b), len(h)) >= ev.MIN_N and status not in ev.pricing.UNLIKE and not ev.recorded_differently(base['attempts'], head['attempts'])
            and ex._cheaper(h, ex._less(b, ex.THRESHOLD)))


def _suites(links, home):
    """{position in `links`: entry} of the suite experiments. A suite says nothing about later use, so a verified one is
    monitored by running it again: the same suite and change, linked to the same finding."""
    out, made = {}, {}  # made: position -> (base run id, manifest of the change, base manifest)
    for i, x in enumerate(links):
        if x['kind'] == 'eval':
            out[i], base, head = _eval(x, home)
            made[i] = (x['base'], head, base)
        elif x['kind'] == 'paired':
            out[i], m = _paired(x, home)
            made[i] = (None, m, None)
    for i, a in out.items():
        if a['state'] != 'verified' or a.get('recheck_of'):
            continue
        a['monitoring'] = dict(result='cannot_tell', reason='a suite says nothing about later use, and it has not been run again with this change')
        for j, b in out.items():
            x, y, (ran, first, _), (ran_, later, base) = links[i], links[j], made[i], made[j]
            if j <= i or (x['finding'], x['kind'], ran) != (y['finding'], y['kind'], ran_) or not later or not _again(x['kind'], first, later):
                continue
            b['recheck_of'] = x['name']
            old, new = _models(first, home), _models(later, home)
            if old and new and not old & new:  # what differs may be the model, whichever way it went
                a['monitoring'] = dict(result='cannot_tell', reason=f"the same suite and change, run again ({y['name']}), but on other models: "
                                                                     f"{', '.join(sorted(old))}, then {', '.join(sorted(new))}")
                a['state'] = 'verified'
                continue
            worn = b['state'] == 'rejected' or x['kind'] == 'eval' and _suite_lapsed(base, later)
            a['monitoring'] = dict(result='no_longer_holds' if worn else 'holds' if b['state'] == 'verified' else 'cannot_tell',
                                   reason=f"the same suite and change, run again ({y['name']}): "
                                          + ('no longer 10% cheaper' if worn and b['state'] != 'rejected' else STATES[b['state']]))
            a['state'] = 'no_longer_holds' if worn else 'verified'
    return out


# ---- the life of a finding ---------------------------------------------------------------------------------------------

_STATUS = {'collect_evidence': 'needs_evidence', 'observation': 'observation', 'verified': 'verified'}
_FACTS = ('started_at', 'linked_after_start', 'base', 'head', 'recheck_of')  # what stays when the verdict is withheld


def _entry(x, e, damaged):
    out = dict(name=x['name'], kind=x['kind'], basis=KINDS[x['kind']], linked_at=x['at'])
    if x['kind'] == 'period':
        out.update(lever=x['exp']['lever'], profiles=x['exp']['profiles'])
    if damaged:
        e = dict({k: e[k] for k in _FACTS if k in e}, state='withheld', verdict=None, reason=damaged)
    return dict(out, **e)


def _safe(name, else_):
    """A recorded name inside a printed command, or a placeholder when it could not be pasted into every shell."""
    from .optimise import SAFE_NAME
    return name if SAFE_NAME.fullmatch(name.replace(':', '').replace('~', '')) and name[0] not in '-~' else else_


def _start(fid, rule, n, profiles, lever, view):
    """The command that records the next experiment."""
    project = (view or {}).get('project')
    return (f'tokenscope experiment start {fid.lower()}-{n} --lever {lever or LEVER.get(rule, "<what-you-change>")} --from now'
            + ''.join(f' --profile {_safe(p, "<profile>")}' for p in profiles)
            + (f' --project {_safe(project, "<project>")}' if project else '') + f' --finding {fid}')


def _next(fid, rule, state, tried, f, view):
    """dict(text, command or None): the one next step. `tried`: its experiments, without the repeats of a suite."""
    f, last = f or {}, tried[-1] if tried else None
    name, lever = last and _safe(last['name'], '<name>'), last and last.get('lever') and _safe(last['lever'], '<what-you-change>')
    test = _start(fid, rule, len(tried) + 1, (last or {}).get('profiles') or f.get('_profiles') or [],
                  '<another-change>' if state == 'rejected' else lever or f.get('_lever'), view)
    step = lambda text, command=None: dict(text=text, command=command)  # noqa: E731
    if state == 'withheld':
        return step('Repair or move the record that cannot be read. No verdict is given until then.')
    if last is None:
        if state == 'needs_evidence':
            return step('Record outcomes first: without them a cheaper result cannot be told from worse work.',
                        'tokenscope outcome run --id <task-id> --session <session-id> -- <test-command>')
        if state == 'observation':
            return step('Look closer. No change is recommended on this alone.', f['inspect'][0])
        if state == 'verified':
            return step('Read the experiment before you adopt it.', (f['verification'].get('commands') or f['inspect'])[0])
        return step('Make the change yourself and record it against this finding at once. Record outcomes before and after it.', test)
    if state == 'planned':
        return step('Run it.', f"tokenscope eval run <suite-file> --run-id {last['head']}" if last['kind'] == 'eval'
                    else 'tokenscope compress-experiment plan <experiment-file>')
    if state == 'running' and last['kind'] == 'paired':
        return step('Finish the scheduled runs.', f'tokenscope compress-experiment report {name}')
    if state == 'running':
        clear = _period_state(last['verdict'] or '') in ('verified', 'rejected')
        return step('The result is clear. Stop the experiment to record it.' if clear else (last.get('_next') or ['Keep it running.'])[0],
                    f'tokenscope experiment {"stop" if clear else "report"} {name}')
    if state == 'verified':
        if last['kind'] == 'period':
            return step('Keep the change, and keep recording outcomes. Look again after some more days of work.', f'tokenscope optimise --explain {fid}')
        return step('Keep the change. To see whether it still holds, run the same suite again and link it.',
                    f"tokenscope experiment link {fid} --eval {last['base']} <new-run-id>" if last['kind'] == 'eval'
                    else f'tokenscope experiment link {fid} --compress <new-experiment-id>')
    if state == 'no_longer_holds':
        return step('Check that the change is still applied, and what else changed. Then test it again.', test)
    if state == 'rejected':
        return step('Revert the change yourself. This hypothesis is closed; another change can be tested against the same finding.', test)
    return step('Not established either way. Revert, or test again with more sessions and outcomes on both sides.', test)


def _life(fid, rule, f, links, entries, damaged, view):
    mine = [e for x, e in zip(links, entries) if x['finding'] == fid]
    tried = [e for e in mine if not e.get('recheck_of')]
    state = 'withheld' if damaged else tried[-1]['state'] if tried else _STATUS.get(f['status'], 'open')
    out = dict(state=state, meaning=STATES[state], next=_next(fid, rule, state, tried, f, view),
               experiments=[{k: v for k, v in e.items() if k[0] != '_'} for e in mine])
    first = next((x for x in links if x['finding'] == fid), None)
    if first:
        out['discovered'] = dict(first['seen'], recorded_at=first['at'])
    return out


def attach(home, fs, now, view=None, behind=()):
    """Put `lifecycle` on each finding of a report. Returns the report's own block: the state of the log, and the findings it
    knows that are not in this report (below the thresholds now, or found in another view)."""
    links, damaged = load(home)
    entries = []
    if links:
        data, suites = Data(home, now, behind), _suites(links, home)
        entries = [_entry(x, suites[i] if i in suites else _period(x, links, data), damaged) for i, x in enumerate(links)]
    for f in fs:
        f['lifecycle'] = _life(f['id'], f['rule'], f, links, entries, damaged, view)
    here, absent = {f['id'] for f in fs}, []
    for x in links:
        if x['finding'] not in here:
            here.add(x['finding'])
            absent.append(dict(id=x['finding'], rule=x['rule'], title=x['title'], view=x['view'],
                               lifecycle=_life(x['finding'], x['rule'], None, links, entries, damaged, x['view'])))
    return dict(log='damaged' if damaged else 'ok' if links else 'none', damaged=damaged, not_in_report=absent)


# ---- rendering ---------------------------------------------------------------------------------------------------------

def _when(t):
    return 'unknown' if t is None else time.strftime('%Y-%m-%d %H:%M', time.localtime(t))


def _pc(v):
    return '?' if v is None or not math.isfinite(v) else f'{100 * v:+.1f}%'


def _entry_lines(i, e):
    late = ' AFTER IT BEGAN, when its numbers could already be seen' if e.get('linked_after_start') else ''
    L = [f"{i}. Experiment {e['name']}" + (f" ({e['lever']} on {', '.join(e['profiles'])})" if 'lever' in e else '')
         + (f", {e['recheck_of']} run again" if e.get('recheck_of') else '') + f": {STATES[e['state']]}",
         f"   recorded {_when(e['linked_at'])}{late}; {e['basis']}"]
    if e.get('started_at'):
        L.append(f"   ran from {_when(e['started_at'])}" + (f" to {_when(e['stopped_at'])}" if e.get('stopped_at') else ''))
    iv = e.get('interval_rel')
    L.append('; '.join([f"   verdict: {e.get('verdict') or 'none'}",
                        *([f"cost {_pc(e['rel'])}" + (f' (90% {_pc(iv[0])}..{_pc(iv[1])})' if iv else '')] if e.get('rel') is not None else []),
                        *([f"quality {e['quality']}"] if e.get('quality') else []),
                        *([f"outcomes {e['outcomes'][0]} before, {e['outcomes'][1]} after"] if e.get('outcomes') else []),
                        *([e['reason']] if e.get('reason') else [])]))
    L += [f'   WARNING: {w}' for w in e.get('warnings') or ()]
    m = e.get('monitoring')
    if m:
        L.append(f"   still holds? {dict(holds='yes', no_longer_holds='NO', cannot_tell='cannot tell')[m['result']]}: {m['reason']}")
        L += [f"   compared: {m['comparison']}"] if m.get('comparison') else []
        L += [f'   note: {w}' for w in m.get('notes') or ()]
    return L


def life_lines(life):
    """The finding's path so far, for --explain."""
    L, d = [f"State: {life['meaning']}"], life.get('discovered')
    if d:
        share = '' if d['share'] is None else f", {100 * d['share']:.1f}% of the window"
        L.append(f"1. Found, as recorded {_when(d['recorded_at'])}: {d['metric'].replace('_', ' ')} {'unknown' if d['value'] is None else format(d['value'], ',')} "
                 f"({d['qualifier'].replace('_', ' ')}{share}, {d['days']:g} days); evidence: {d['evidence_level'].replace('_', ' ')}")
    for i, e in enumerate(life['experiments'], 2):
        L += _entry_lines(i, e)
    L.append('Next: ' + life['next']['text'])
    return ['  ' + x for x in L + ([f"  {life['next']['command']}"] if life['next']['command'] else [])]


def view_text(view):
    return ' '.join([*(f'--profile {p}' for p in view.get('profiles') or ()), *(f'--{k} {view[k]}' for k in ('project', 'source') if view.get(k))])


def render_absent(f):
    return '\n'.join([f"{f['id']}  {f['title']}", '  Not in this report: ' + (f"found with {view_text(f['view'])}, or " if f['view'] else '')
                      + 'below its thresholds now. That alone is no evidence of a fix'] + life_lines(f['lifecycle']))


def alerts(doc):
    """One line for each verified improvement that no longer holds and that no later one replaced, whether or not its finding is
    in this report."""
    b, out = doc.get('lifecycle'), []
    for f in [*doc['findings'], *(b['not_in_report'] if b else ())]:
        es = (f.get('lifecycle') or {}).get('experiments', ())
        out += [f"NO LONGER HOLDS: {f['id']} ({e['name']}): {e['monitoring']['reason']}" for i, e in enumerate(es)
                if e['state'] == 'no_longer_holds' and not any(later['state'] == 'verified' and not later.get('recheck_of') for later in es[i + 1:])]
    return ([f"WARNING: {b['damaged']}: every verdict in it is withheld"] if b and b['damaged'] else []) + out


def render_status(doc):
    """`optimise --status`: every finding with its state and next step, those with experiments first."""
    absent = doc['lifecycle']['not_in_report']
    items = sorted(doc['findings'] + absent, key=lambda f: not f['lifecycle']['experiments'])
    L = ['TOKENSCOPE / FINDINGS', f"Last {doc['window_days']:g} days, and every finding with a recorded experiment", *alerts(doc)]
    for f in items:
        s, n = f['lifecycle'], len(f['lifecycle']['experiments'])
        L += ['', f"{f['id']}  {s['meaning']}", f"  {f['title']}" + (f"; {n} experiment{'s' * (n > 1)}" if n else '')]
        L += ['  Not in this report' + (f" (found with {view_text(f['view'])})" if f['view'] else '')] if f in absent else []
        L.append(f"  Next: {s['next']['command'] or s['next']['text']}")
    return '\n'.join(L + ([] if items else ['', 'No findings and no recorded experiments.'])
                     + ['', '`tokenscope optimise --explain ID` follows one finding. Nothing was changed.'])
