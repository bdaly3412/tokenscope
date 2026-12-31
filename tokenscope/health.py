"""Can this data be trusted? Facts and reasons over every ledger of a home, never a score.

``trust`` is the cheap check reports carry (one aggregate query per ledger); ``view`` is ``tokenscope health``.
Both only read. What TokenScope did not record is unknown here too: a recorded call is not proof that its agent is
running now, and a ledger shows only what reached it. Rules: docs/measurement.md, "Data health".
"""

import json
import os
import sqlite3
import time
from pathlib import Path

from . import capture, core, sdk, sources
from .measure import plural

SCHEMA = 'tokenscope.health.v1'
DAY = 86400
# transcript sources never show a failed call (docs/measurement.md, "Claims", rule 5)
NO_FAILURES = ('agent:claude-code', 'agent:codex')
# the states of `trust` in plain words, for pages a person reads
HEADLINES = {'no_known_gaps': 'No known gaps in this data', 'partial': 'This data is partial',
             'unreadable': 'Some of this data could not be read: totals are lower bounds',
             'no_data': 'No calls are recorded for this period'}


# the SQL form of `not measure.usage_known`
_UNUSABLE = """input_tokens IS NULL OR output_tokens IS NULL OR cached_input_tokens IS NULL OR cache_write_tokens IS NULL
    OR cached_input_tokens + cache_write_tokens > input_tokens"""


def _ledger(directory):
    return directory / 'tokenscope' / 'ledger.sqlite3'


def _stored_from(db, since, now):
    """(the time from which all calls of this ledger are stored, whether it holds some from more than a day before that), when
    ``since`` is earlier; else None. A day of grace, unless calls that began after ``since`` are known to be deleted. It is the first
    row's, later where newer calls went before it, or earlier where rows go only from before some time: a quiet week is not a gap."""
    first = db.execute(f"SELECT min(started_at) FROM requests WHERE {core.dated()}").fetchone()[0]
    if first is None:
        return None
    gone, noted = core.deleted_until(db) or (None, False)
    if gone is not None and first < gone:  # older calls outlived newer ones
        return (gone, first < gone - DAY) if gone > since + (0 if noted else DAY) else None
    if first <= since + DAY:
        return None
    known = sdk.file_meta(db).get('from')
    if known is None and gone is not None and core._has_table(db, 'request_receipts'):
        row = db.execute(f'''SELECT a.retain_until - r.started_at FROM request_receipts a JOIN requests r USING (event_id)
            WHERE {core.dated()} ORDER BY a.retain_until LIMIT 1''').fetchone()
        known = now - row[0] if row else None
    start = first if known is None else min(first, known)
    return (start, False) if start > since + DAY else None


def trust(home, only=None, since=None, window=None):
    """What the data behind one report lacks: calls without a usable start time (in no window, so counted apart whatever
    ``since`` is), those and the calls of the window (all dated ones without ``since``) with unusable usage, events the
    observer dropped (lifetime; None when no ledger recorded a count) and ledgers that cannot be read or are too new.
    Drops are a reason only when some may fall in the window: the last one is later than ``since``, or undated. ``stored_from``
    names the ledgers that hold only a part of the window, which starts at ``window`` where the report reads further back, and from
    when they hold all of it.
    ``capture`` says per ledger whether every call was recorded (capture.check): a known gap is a reason, not_checked is not."""
    captured, gaps, holes = {}, [], {}
    calls, undated, unknown, dropped, late, lost, newer, short, full = 0, 0, 0, None, False, [], [], {}, set()
    window = since if window is None else window
    dated = core.dated() + (' AND started_at >= ?' if since is not None else '')
    for name, directory in sources.profile_dirs(Path(home), only):
        try:
            with core.reader(_ledger(directory)) as db:
                if db is None:
                    continue
                if db.execute('PRAGMA user_version').fetchone()[0] > core.LEDGER_SCHEMA_VERSION:
                    newer.append(name)
                # the SQL form of `not measure.usage_known`
                (n, bad), (loose, loose_bad) = (db.execute(
                    f'SELECT count(*), count(CASE WHEN {_UNUSABLE} THEN 1 END) FROM requests WHERE {where}', args).fetchone()
                    for where, args in ((dated, () if since is None else (since,)), (core.undated(), ())))
                state = capture.check(db, name, since)
                captured[name] = state['state']
                if state['state'] == 'known_gap':
                    gaps.append(capture.reason(name, state))
                calls, undated, unknown = calls + n, undated + loose, unknown + bad + loose_bad
                start, older = window is not None and _stored_from(db, window, time.time()) or (None, False)
                if start is not None:
                    short[name] = start
                    holes.update({name: start} if older else {})
                    full |= {name} if sdk.file_meta(db).get('floor') else set()
                if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'observer_health'").fetchone():
                    row = db.execute("SELECT count FROM observer_health WHERE name = 'dropped'").fetchone()
                    if row:
                        dropped = (dropped or 0) + row[0]
                        last = _last_drop(db)
                        late = late or bool(row[0]) and (since is None or last is None or last >= since)
        except (OSError, sqlite3.Error):
            lost.append(name)
    reasons = []
    if lost:
        reasons.append(f"the ledger of {', '.join(lost)} could not be read")
    if newer:
        reasons.append(f"the ledger of {', '.join(newer)} was written by a newer tokenscope")
    if undated:
        reasons.append(f"{undated:,} {'call has' if undated == 1 else 'calls have'} no usable start time, so "
                       f"{'it is' if undated == 1 else 'they are'} in no period")
    day = lambda t: time.strftime('%Y-%m-%d', time.gmtime(t))  # noqa: E731
    if short.keys() - holes:
        reasons.append(f'the window starts {day(max(0, window))}, but calls are stored only from ' + ', '.join(
            f"{day(t)} ({name}{', whose ledger is full' if name in full else ''})" for name, t in short.items() if name not in holes))
    if holes:
        reasons.append('calls that began in this window were deleted: the record is whole only from ' + ', '.join(f'{day(t)} ({name})' for name, t in holes.items()))
    if unknown:
        reasons.append(f'{unknown:,} of {calls + undated:,} calls have missing or contradictory usage')
    if late:
        reasons.append(f'{dropped:,} events were dropped before they were recorded, some possibly in this window')
    reasons += gaps
    state = 'unreadable' if lost else 'partial' if reasons else 'no_known_gaps' if calls else 'no_data'
    return dict(state=state, calls=calls, undated_calls=undated, unknown_usage_calls=unknown, dropped_events=dropped,
                unreadable_ledgers=lost, stored_from=short, capture=captured, reasons=reasons)


def _last_drop(db):
    """When the observer last saved a dropped event; None when that was not recorded (older ledgers)."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ledger_meta'").fetchone():
        return None
    row = db.execute("SELECT value FROM ledger_meta WHERE name = 'last_dropped_at'").fetchone()
    try:
        return float(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def short_only(found):
    """Whether the one thing to say is that the window reaches back before the first stored call, as with every new history:
    said plainly, not as a defect. The state stays `partial`, so nothing that is withheld for it comes back."""
    reasons = found['reasons']
    return (found['state'] == 'partial' and len(reasons) == 1 and reasons[0].startswith('the window starts ')
            and 'whose ledger is full' not in reasons[0])  # a full ledger refuses calls: that is a real gap


def headline(found):
    """The state of `trust` in plain words, for a page."""
    return 'Data is stored for only part of this period' if short_only(found) else HEADLINES.get(found['state'], found['state'])


def line(found, told=False, earlier='nothing earlier is counted'):
    """The one line a text report prints above itself, None when there is nothing to say. ``told``: the report already
    names the unreadable ledgers, so the line does not repeat them. ``earlier``: what the report does with the days before."""
    reasons = found['reasons'][1 if told and found['unreadable_ledgers'] else 0:]  # unreadable is the first reason
    if not reasons:
        return None
    if short_only(found):
        window, stored = reasons[0].split(', but calls are stored only from ')
        return f'Data is stored from {stored}: {window}, and {earlier}. See `tokenscope health`.'
    state = 'PARTIAL' if told else found['state'].upper()
    return f"DATA {state}: {'; '.join(reasons)}. See `tokenscope health`."


def stamp(data, text, home, only=None, since=None, told=False, window=None):
    """(data with `data_trust`, text with the warning line when there is one): what a report adds to itself."""
    found = trust(home, only, since, window)
    warn = line(found, told)
    return dict(data, data_trust=found), f'{warn}\n{text}' if warn and text is not None else text


def for_ledger(db):
    """``trust`` for a command that reads one ledger file (``--db``); None when the file is not at
    <dir>/tokenscope/ledger.sqlite3, where ``trust`` cannot read it."""
    db = Path(db).resolve()
    return trust(db.parent.parent, ['default']) if db == _ledger(db.parent.parent).resolve() else None


def ledger_line(found):
    """``line`` for ``for_ledger``: not checked is said, never passed over."""
    return 'DATA UNKNOWN: this ledger is not at <dir>/tokenscope/ledger.sqlite3, so it was not checked.' \
        if found is None else line(found)


def todo(found):
    """What can be done about the reasons of ``trust``, in plain words."""
    out = []
    if found['unreadable_ledgers']:
        out.append('Run `tokenscope doctor` for the ledger that could not be read.')
    if any('newer tokenscope' in r for r in found['reasons']):
        out.append('Update TokenScope: a newer version wrote one of the ledgers.')
    if found['unknown_usage_calls'] or found['undated_calls']:
        out.append('Run `tokenscope health` to see which ledger holds calls with missing values. Running `tokenscope ingest` '
                   'again can fill in counters that an agent\'s own files have. Until then, read the totals as lower bounds.')
    if found['stored_from']:
        out.append('Choose a shorter period: earlier calls are not stored. `tokenscope history` keeps daily totals.')
    if any('dropped' in r for r in found['reasons']):
        out.append('Dropped events cannot be recovered. `tokenscope doctor` shows the last write error.')
    if 'known_gap' in found['capture'].values():
        out.append('Calls that a source counted and did not store cannot be recovered. A comparison sets them against its claim.')
    if found['state'] == 'no_data':
        out.append('Choose a longer period, or record usage: `tokenscope ingest claude-code`, `tokenscope ingest codex`, '
                   'or check that the Hermes plugin is enabled.')
    if found['reasons'] and not out:
        out.append('Run `tokenscope health` for details.')
    return out


def limits(db):
    """How long this ledger keeps its calls and how large it may get, for a process with the variables of this one, and where
    each value comes from (core.ledger_setting). For an agent's own files the time is that of the calls read from them."""
    out = {}
    for key, name, default in (('retention_seconds', core.RETENTION, sdk.FILE_DAYS * DAY if sdk.file_meta(db) else core.DEFAULT_RETENTION),
                               ('max_bytes', core.MAX_BYTES, core.DEFAULT_LEDGER_BYTES)):
        try:
            value, source = core.ledger_setting(name, db)
        except ValueError:
            out[key], out[f'{key}_from'] = None, 'invalid'
        else:
            out[key], out[f'{key}_from'] = default if value is None else value, source
    out['study'] = core.study_mode(db)
    out['study_from'] = 'environment' if core.study_mode() else 'ledger' if out['study'] else 'default'
    return out


FROM = {'default': 'default', 'environment': '{} here', 'ledger': '{} of an earlier run, stored in the ledger',
        'ledger_size': 'from the size of the ledger, {} was not stored', 'invalid': '{} is invalid here, nothing is recorded'}


def _limits_text(x):
    if x is None:
        return 'calls kept for: unknown; size limit: unknown'
    keep, size = x['retention_seconds'], x['max_bytes']
    kept = 'unknown' if keep is None else f'{keep / DAY:g} days' if keep >= DAY else f'{keep:,} seconds'
    if x['study']:
        kept = f"all, for a study ({FROM[x['study_from']].format(core.STUDY + '=1')}); without it {kept}"
    return (f"calls kept for: {kept} ({FROM[x['retention_seconds_from']].format(core.RETENTION)}); size limit: "
            f"{'unknown' if size is None else f'{size:,} bytes'} ({FROM[x['max_bytes_from']].format(core.MAX_BYTES)})")


def _entry(name, directory, now):
    """One ledger: core's retained-row evidence plus its record span."""
    path = _ledger(directory)
    out = core.measurement_health(path)
    for key in ('scope', 'active_agents', 'efficiency_conclusion'):
        del out[key]
    counters = out.pop('observer_counters')
    out = dict(name=name, **out, first_call_at=None, last_call_at=None, calls_last_24h=None, undated_calls=None,
               unknown_usage_calls=None,
               dropped_events=counters['dropped'], duplicate_events=counters['duplicates'], pruned_rows=None, capture=None, limits=None)
    if out['ledger'] != 'readable':
        return out
    try:
        with core.reader(path) as db:
            first, last, recent, loose, bad = db.execute(f"""SELECT
                min(CASE WHEN {core.dated()} THEN started_at END), max(CASE WHEN {core.dated()} THEN started_at END),
                count(CASE WHEN {core.dated()} AND started_at >= ? THEN 1 END), count(CASE WHEN {core.undated()} THEN 1 END),
                count(CASE WHEN {_UNUSABLE} THEN 1 END) FROM requests""", (now - DAY,)).fetchone()
            out.update(first_call_at=first, last_call_at=last, calls_last_24h=recent, undated_calls=loose,
                       unknown_usage_calls=bad)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'observer_health'").fetchone():
                row = db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone()
                out['pruned_rows'] = row[0] if row else None
            out['capture'], out['limits'] = capture.check(db, name), limits(db)
    except (OSError, sqlite3.Error):
        out['ledger'] = 'unavailable'
    return out


def _ledgers(home, only, now):
    from . import refresh  # local: it loads the readers of the agents' files. on=False: it only looks, and says what reports say

    out, read = [], {e['agent']: e['updated_at'] for e in refresh.update(home, only, on=False)}
    for name, directory in sources.profile_dirs(home, only):
        entry = dict(_entry(name, directory, now), brought_up_to_date_at=read.get(name))
        # the home itself needs no ledger when only other profiles or agents record
        if not (name == 'default' and entry['ledger'] == 'not_initialized' and not (directory / 'state.db').exists()):
            out.append(entry)
    return out


def _overlap(home, ledgers, cross=True):
    """Rows that match at least one other row, as `doctor`'s checks find them, each counted once: in its ledger, across
    ledgers or both. None when that could not be checked. Without ``cross``, only within each ledger: no other is
    opened."""
    from .source_overlap import cross_ledger_overlap, possible_overlap

    dirs, states, matched = dict(sources.profile_dirs(home)), [], set()
    present = [_ledger(dirs[e['name']]) for e in ledgers if e['ledger'] == 'readable' and e['name'] in dirs]
    if not present:
        return dict(state='not_checked', rows=None)
    checks = [(possible_overlap, p) for p in present] + ([(None, present[0])] if cross else [])
    for check, path in checks:
        try:
            if check:
                ids = set()
                with core.reader(path) as db:
                    result = check(db, ids)
                matched.update((os.path.abspath(path), i) for i in ids)
            else:
                result = cross_ledger_overlap(path, matched)
        except (OSError, sqlite3.Error):
            result = dict(state='unavailable')
        # A matched pair says nothing about whether the rest was compared, so keep a cut check as incomplete.
        cut = result.get('truncated') or result.get('unreadable_ledgers')
        states.append('incomplete' if cut else result['state'])
    # The cross check reads every ledger. The number is only about the rows of the ledgers asked for.
    mine = {os.path.abspath(p) for p in present}
    matched = {m for m in matched if m[0] in mine}
    state = ('possible_overlap' if matched else
             'incomplete' if set(states) - {'none_detected', 'possible_overlap'} else 'none_detected')
    return dict(state=state, rows=len(matched))


def _capabilities(home, only, days, now, source, claude_dir, shared=True):
    """What `optimise` can read in the window, asked of `optimise` itself; None when it could not be established."""
    from . import optimise

    try:
        return optimise.capabilities(optimise.Reach(home, only, days, now, source, claude_dir, not shared, shared))
    except Exception:  # noqa: BLE001 - a broken ledger or history must not hide the rest of the view
        return None


def _outcome_store(home, now):
    """'recorded' | 'none' | the reason the store supports no claim, by the rules `outcomes` applies."""
    from . import outcomes

    try:
        _, stats = outcomes.load_store(home, now=now)
    except outcomes.NoOutcomes as e:
        return e.damaged or 'none'
    except (outcomes.InputError, OSError, ValueError, RecursionError) as e:
        return f'the outcome store cannot be read ({type(e).__name__})'
    return stats.get('damaged') or 'recorded'


def _conclusion(ledgers, found, store, overlap):
    """Whether an efficiency conclusion can be drawn. This view can only say no ('blocked', by rules the reports apply
    themselves) or 'not_established': a claim is decided per comparison (claims.py)."""
    blockers, limits = [], []
    lost = [e['name'] for e in ledgers if e['ledger'] == 'unavailable']
    if lost:
        blockers.append(f"the ledger of {', '.join(lost)} could not be read: `outcomes`, `experiment report`, "
                        '`counterfactual` and `route` refuse to conclude')
    if not found['calls'] and not lost:
        blockers.append(('no call has a usable start time' if found['undated_calls'] else 'no call is recorded')
                        + ', so there is nothing to compare')
    if store not in ('recorded', 'none', None):
        blockers.append(f'{store}: a damaged outcome store supports no claim')
    if found['unknown_usage_calls']:
        limits.append(f"calls with missing or contradictory usage: {found['unknown_usage_calls']:,}. Totals with them are "
                      'lower bounds, and a comparison counts them against its claim')
    if found['undated_calls']:
        limits.append(f"calls without a usable start time, in no report total: {found['undated_calls']:,}")
    if found['dropped_events']:
        limits.append(f"dropped events, in no report: {found['dropped_events']:,}")
    if gaps := [e['name'] for e in ledgers if (e['capture'] or {}).get('state') == 'known_gap']:
        limits.append(f"calls that {', '.join(gaps)} counted and did not store: a comparison takes them at the most they can have "
                      'used, against its claim')
    if open_ := [e['name'] for e in ledgers if e['first_call_at'] is not None and (e['capture'] or {}).get('state') == 'not_checked']:
        limits.append(f"whether every call was recorded is not checked for {', '.join(open_)}")
    if overlap['state'] == 'possible_overlap':
        limits.append('some calls may be recorded twice')
    names = {e['name'] for e in ledgers if e['first_call_at'] is not None}
    if names & set(NO_FAILURES) and names - set(NO_FAILURES):
        limits.append(f"{', '.join(sorted(names & set(NO_FAILURES)))} never shows failed calls: a comparison with a "
                      'source that does is inconclusive')
    if store is None:
        limits.append('task outcomes are shared between profiles and were not read here')
    if store == 'none':
        limits.append('no task outcomes are recorded: quality is not checked, so a cheaper call is not a cheaper task')
    return dict(state='blocked' if blockers else 'not_established', blockers=blockers, limits=limits)


def view(home=None, only=None, *, days=7, source='all', claude_dir=None, now=None, shared=True):
    """The health of every ledger under ``home``. Only counts, times and ledger names leave here. ``shared=False``, for a
    host that shows one profile: open no ledger outside ``only`` and no store that several profiles write."""
    home, now = sources.hermes_home(home), now or time.time()
    ledgers = _ledgers(home, only, now)
    found = trust(home, only)
    overlap = _overlap(home, ledgers, shared)
    store = _outcome_store(home, now) if shared else None
    return dict(schema=SCHEMA, generated_at=now, ledgers=ledgers, agent_liveness='unknown',
                recorded_calls_last_24h=[e['name'] for e in ledgers if e['calls_last_24h']], data_trust=found,
                possible_duplicates=overlap, capability_window_days=days,
                capabilities=_capabilities(home, only, days, now, source, claude_dir, shared),
                outcomes=store if store in ('recorded', 'none', None) else 'damaged',
                efficiency_conclusion=_conclusion(ledgers, found, store, overlap))


def _when(ts):
    if ts is None:
        return 'unknown'
    try:
        return time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(ts))
    except (OSError, OverflowError, ValueError, TypeError):
        return 'unknown'


def _count(n, none='unknown'):
    return none if n is None else f'{n:,}'


def _captured(c):
    if c is None:
        return 'unknown'
    if c['sessions'] is None:
        return 'not checked, it has no total of tokens to compare with'
    lost, n = c['missing_tokens'], c['sessions_not_checked']
    whole = f"yes{', when they were read' if c['sessions_partly_stored'] else ''}, by its own totals ({plural(c['sessions'], 'session')})"
    return {'reconciled': whole, 'partly_stored': whole, 'not_checked': 'not checked', 'known_gap': (
        f"no, {c['sessions_with_gap']:,} of {plural(c['sessions'], 'session')} used more by its own totals: " + (
            'how much is not known' if lost is None else f"{lost['input_tokens']:,} input and {lost['output_tokens']:,} output tokens"))
            }[c['state']] + (f"; {plural(n, 'session')} not compared" if n else '') + (f'; {said}' if (said := capture.not_stored(c)) else '')


def _ledger_text(e):
    """(heading, lines) of one ledger."""
    if e['ledger'] != 'readable':
        return f"{e['name']}: {e['ledger'].replace('_', ' ')}", []
    missing = ', '.join(f"{k.removesuffix('_tokens')} {v['missing']:,}" for k, v in e['counter_coverage'].items()
                        if v['missing'])
    undated = f", {e['undated_calls']:,} without a usable start time" if e['undated_calls'] else ''
    return (f"{e['name']}: {plural(e['observed_rows'], 'call')}, {_count(e['calls_last_24h'])} in the last 24h{undated}",
            [f"recorded calls: first {_when(e['first_call_at'])}, last {_when(e['last_call_at'])}",
             f"last successful ingestion: {_when(e['last_successful_ingestion_at'])}"
             + (f"; last brought up to date: {_when(e['brought_up_to_date_at'])}" if e['brought_up_to_date_at'] else ''),
             f"missing counters: {missing or 'none'}; contradictory cache rows: {e['contradictory_cache_rows']:,}",
             f"every call recorded: {_captured(e['capture'])}",
             f"dropped: {_count(e['dropped_events'], 'no count recorded')}; duplicates refused: "
             f"{_count(e['duplicate_events'], 'no count recorded')}; pruned by retention: "
             f"{_count(e['pruned_rows'], 'no count recorded')}", _limits_text(e['limits'])])


def _recent_text(d):
    recent = ', '.join(d['recorded_calls_last_24h']) or 'none'
    return f'Calls recorded in the last 24h: {recent}. Whether an agent is recording now is not known.'


def _duplicates_text(dup):
    return (f"Possible double counting: {dup['state'].replace('_', ' ')}"
            + (' (1 row matches at least one other row)' if dup['rows'] == 1 else
               f" ({dup['rows']:,} rows each match at least one other row)" if dup['rows'] else ''))


def _capability_lines(capabilities):
    if capabilities is None:
        return ['unknown: they could not be read']
    return [f'{kind}: ' + ', '.join(f'{k} {v}' for k, v in caps.items() if k not in ('calls', 'reasons'))
            for kind, caps in capabilities.items()] or ['none: no answered call in this window']


def _conclusion_text(end):
    """(the answer, its blockers and limits)."""
    return ('blocked' if end['blockers'] else 'not established here; `experiment report` or `eval compare` decides each comparison',
            [*(f'blocker: {b}' for b in end['blockers']), *(f'limit: {x}' for x in end['limits'])])


def sections(d):
    """``view`` as [(heading, lines)], for the dashboards. The data state itself is theirs: it is per period."""
    answer, notes = _conclusion_text(d['efficiency_conclusion'])
    other = [] if d['outcomes'] is not None else ['Other ledgers were not compared.']
    return [('Which agents recorded calls lately', [_recent_text(d)]),
            *(_ledger_text(e) for e in d['ledgers']),
            ('Possible double counting', [_duplicates_text(d['possible_duplicates']), *other]),
            (f"What can be analysed, last {d['capability_window_days']:g} days", _capability_lines(d['capabilities'])),
            ('Can an efficiency conclusion be drawn?', [answer, *notes])]


def render(d):
    lines = ['TOKENSCOPE / HEALTH: what was recorded, not proof that anything is running now', '']
    if not d['ledgers']:
        lines.append('No ledger: nothing is recorded in this home.')
    for head, rest in map(_ledger_text, d['ledgers']):
        lines += [head, *(f'  {x}' for x in rest)]
    lines += ['', _recent_text(d), _duplicates_text(d['possible_duplicates']), '',
              f"Capabilities, last {d['capability_window_days']:g} days:",
              *(f'  {x}' for x in _capability_lines(d['capabilities']))]
    found, (answer, notes) = d['data_trust'], _conclusion_text(d['efficiency_conclusion'])
    lines += ['', f"Data: {'stored for part of the period' if short_only(found) else found['state'].replace('_', ' ')}", *(f'  {r}' for r in found['reasons']), '',
              f'Efficiency conclusion: {answer}', *(f'  {x}' for x in notes)]
    return '\n'.join(lines)


def run(args):
    """CLI handler for ``tokenscope health``."""
    data = view(args.home, args.profile, days=args.days, source=args.source, claude_dir=args.claude_dir)
    print(json.dumps(data, indent=2) if args.json else core.plain(render(data)))
    return 0
