"""Provider-independent usage recording: ``tokenscope.usage.v1`` events into per-agent ledgers (docs/sdk.md).

Invariants: an event is validated with core's own validators, so the bounds match the Hermes observer; a missing
field is NULL, never 0; free text is never stored (identifiers only, unknown keys rejected, messages never echo a
value); rows go through core's writer and ``insert`` into the unchanged ``requests`` table, and ``event_id`` is the
key, so recording an event twice counts it once. ``input_tokens`` is the TOTAL prompt, cache reads and writes included.
"""

import hashlib
import hmac
import json
import math
import os
import random
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from . import sources
from .core import measurement_health as measurement_health
from .measure import from_transcript
from .core import (DATED, HEALTH_RESERVE, NOTE_SHARE, RETENTION, SETUP_COUNTS, SETUP_FIELDS, SETUP_WORDS, SPLIT_COLUMNS, STUDY, TOKEN_FIELDS, LedgerFull, LedgerTooNew,
                   Request, _busy_error, _has_table, _integer, _ledger_version, _stored_settings, _timestamp, admit, connect_writer, digest, disk_full, end_study, identifier, insert,
                   insert_setup, ledger_setting, maintain, max_ledger_bytes, model_id, note_deleted, prune, reader, retention_window, set_meta, study_mode,
                   task_name, writer_transaction)

SCHEMA = 'tokenscope.usage.v1'
IDENTIFIERS = ('event_id', 'request_id', 'provider', 'model', 'api_mode', 'session_id', 'turn_id', 'error_type',
               'finish_reason', 'project')
FIELDS = frozenset({'schema', 'agent', 'outcome', 'kind', 'started_at', 'ended_at', 'first_chunk_at', 'retry_count',
                    'status_code', 'task_id', *IDENTIFIERS, *TOKEN_FIELDS, *SPLIT_COLUMNS, *SETUP_FIELDS})
REQUIRED = ('agent', 'event_id', 'outcome', 'started_at')
BUSY_WAIT = 1.0  # seconds an event waits for a ledger that others write to, beyond core.WRITER_TIMEOUT: then it is lost
LEDGER_OUTCOME = {'success': 'success', 'failure': 'failed'}
MAX_WORD = 64  # characters of a setup value: the daily history keeps the values for a year


def _word(value):
    return value if identifier(value) and len(value) <= MAX_WORD else None


def _get(event, name, check, what):
    """The checked value of an optional field: None when absent or null, ValueError when present but invalid."""
    value = event.get(name)
    if value is None:
        return None
    checked = check(value)
    if checked is None:
        raise ValueError(f'{name} must be {what}')
    return checked


def _unknown(keys):
    names = sorted(k[:40] if type(k) is str and identifier(k) else '<invalid>' for k in keys)
    return f'unknown field(s) not allowed: {", ".join(names)}'


def validate(event):
    """Return the normalised event (every field present, missing = None) or raise ValueError. Never echoes values."""
    if type(event) is not dict:
        raise ValueError('event must be a JSON object')
    if unknown := [k for k in event if k not in FIELDS]:
        raise ValueError(_unknown(unknown))
    if event.get('schema', SCHEMA) != SCHEMA:
        raise ValueError(f'schema must be {SCHEMA}')
    for name in REQUIRED:
        if event.get(name) is None:
            raise ValueError(f'missing required field: {name}')
    agent = event['agent']
    if not sources.valid_agent(agent):
        raise ValueError('agent must match [a-z0-9][a-z0-9_-]{0,63} and not be a reserved device name')
    if type(event['outcome']) is not str or event['outcome'] not in LEDGER_OUTCOME:
        raise ValueError('outcome must be success or failure')
    kind = 'main' if event.get('kind') is None else event['kind']  # null = absent = the default
    if type(kind) is not str or kind not in ('main', 'auxiliary'):
        raise ValueError('kind must be main or auxiliary')
    out = {'schema': SCHEMA, 'agent': agent, 'outcome': event['outcome'], 'kind': kind}
    for name in IDENTIFIERS:
        check, extra = (model_id, '; a model may end in one suffix such as [1m]') if name == 'model' else (identifier, '')
        out[name] = _get(event, name, check, f'an identifier (letters, digits, _.:/@+-, max 256, no spaces{extra})')
    for name in ('started_at', 'ended_at', 'first_chunk_at'):
        out[name] = _get(event, name, _timestamp, 'epoch seconds')
    for name in ('retry_count', 'status_code', *TOKEN_FIELDS, *SPLIT_COLUMNS, *SETUP_COUNTS):
        out[name] = _get(event, name, _integer, 'an integer between 0 and 2147483647')
    for name in SETUP_WORDS:
        out[name] = _get(event, name, _word, f'an identifier of at most {MAX_WORD} characters')
    out['task_id'] = _get(event, 'task_id', task_name, 'an identifier that does not start with hermes:, turn: or session:')
    out['request_id'] = out['request_id'] or out['event_id']
    _check_consistent(out)
    return out


def _check_consistent(e):
    started, ended, first = e['started_at'], e['ended_at'], e['first_chunk_at']
    if ended is not None and ended < started:
        raise ValueError('ended_at must not be before started_at')
    if first is not None and (first < started or (ended is not None and first > ended)):
        raise ValueError('first_chunk_at must lie between started_at and ended_at')
    if e['kind'] == 'auxiliary' and (first is not None or e['finish_reason'] is not None):
        raise ValueError('first_chunk_at and finish_reason apply to kind main only')
    if e['outcome'] == 'success' and (e['error_type'] is not None or e['status_code'] is not None):
        raise ValueError('error_type and status_code apply to outcome failure only')
    if e['status_code'] is not None and not 100 <= e['status_code'] <= 599:
        raise ValueError('status_code must be an HTTP status between 100 and 599')
    total, out, cached, wrote, reasoning = (e[k] for k in TOKEN_FIELDS)
    if total is not None and any(v is not None and v > total for v in (cached, wrote)):
        raise ValueError('cached_input_tokens and cache_write_tokens must not exceed input_tokens')
    if total is not None and cached is not None and wrote is not None and cached + wrote > total:
        raise ValueError('cached_input_tokens + cache_write_tokens must not exceed input_tokens')
    five, hour = (e[k] for k in SPLIT_COLUMNS)
    if (five is None) != (hour is None):
        raise ValueError('cache_write_5m_tokens and cache_write_1h_tokens must be given together or not at all')
    if five is not None and (wrote is None or five + hour != wrote):
        raise ValueError('cache_write_5m_tokens + cache_write_1h_tokens must equal cache_write_tokens')
    if out is not None and reasoning is not None and reasoning > out:
        raise ValueError('reasoning_tokens must not exceed output_tokens')


def _row(e):
    """The ``requests`` row for a normalised event, in core's column order (core.project builds the same tuple)."""
    row = Request((e['event_id'], e['request_id'], e['kind'], LEDGER_OUTCOME[e['outcome']], e['session_id'],
                   e['turn_id'], e['task_id'], e['provider'], e['model'], e['api_mode'], None, e['started_at'], e['ended_at'],
                   e['retry_count'], e['error_type'], e['status_code'], *(e[k] for k in TOKEN_FIELDS)))
    if any(e[k] is not None for k in SPLIT_COLUMNS):
        row.split = tuple(e[k] for k in SPLIT_COLUMNS)
    if e['kind'] == 'main' and (e['first_chunk_at'] is not None or e['finish_reason'] is not None):
        row.timing = (e['first_chunk_at'], e['finish_reason'])
    setup = {k: e[k] for k in (*SETUP_FIELDS, 'project') if e[k] is not None}
    row.setup = json.dumps(setup, separators=(',', ':')) if setup else None
    return row


def ledger_path(home, agent):
    return sources.agent_dir(home, agent) / 'tokenscope' / 'ledger.sqlite3'


# The setup that agents' own files record. Words of the agent itself are kept as they are. One a person may have chosen (an agent or
# a variant they defined) is kept as a keyed hash: that it changed matters, what it says does not. Anything else is dropped.
_WORDS = {
    'effort': {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'},
    'permission_mode': {'default', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'bypassPermissions',  # Claude Code
                        'never', 'on-request', 'on-failure', 'untrusted'},  # Codex approval_policy
    'sandbox': {'read-only', 'workspace-write', 'danger-full-access', 'external-sandbox'},
    'mode': {'default', 'plan', 'build', 'general', 'explore'},
    'cache_ttl': {'5m', '1h'}}
_VERSION = re.compile(r'\d+(\.\d+){1,3}([-+][A-Za-z0-9.+-]{1,32})?', re.ASCII)
SETUP_KEY = 'setup.key'


def setup_key(home, agent, dry_run=False):
    """A function that gives the key of `setup_word`, made beside the agent's ledger when it is first needed (a dry run makes none)."""
    found = []

    def key():
        if not found:
            from .cachebust import load_key  # local: only an ingest needs it
            found.append(os.urandom(32) if dry_run else None)
            with suppress(OSError):  # without a key such words are unknown; the write of the calls says what is wrong
                found[0] = found[0] or load_key(ledger_path(sources.hermes_home(home), agent).parent, name=SETUP_KEY)
        return found[0]
    return key


def setup_hash(name, text, key):
    """'other-' and a keyed hash of ``text``, or None without a key."""
    secret = key()
    return secret and 'other-' + hmac.new(secret, f'{name}\n{text}'.encode('utf-8', 'surrogatepass'), 'sha256').hexdigest()[:8]


def setup_word(name, value, key):
    """What an event may say of the word an agent's file holds for the setup field ``name``; None when it holds none."""
    if type(value) is not str or not value:
        return None
    if name == 'agent_version':
        return value if len(value) <= MAX_WORD and _VERSION.fullmatch(value) else None
    return value if value in _WORDS[name] else setup_hash(name, value, key)


# Sources that may describe the same request, by event id prefix: Claude Code's transcripts, its OTLP export. Everything else
# (an SDK event that carries the provider's request id) is a third one, ''.
SOURCES = ('cc-', 'otlp-')


def request_hash(request_id):
    """What a transcript row stores for its provider request id: enough to recognise the request, not the id itself."""
    return 'rq-' + hashlib.sha256(request_id.encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def _source(event_id):
    return next((prefix for prefix in SOURCES if event_id.startswith(prefix)), '')


def _drop_twins(db, rows, twins=None):
    """``rows`` without the answered requests that another source already recorded for this agent, in the ledger or earlier in
    the same batch: the first record stays. Within one source only ``event_id`` decides. A row whose request id is just its
    event id names no request. ``twins`` receives (row left out, event id of the record that stays)."""
    def key(event_id, request_id):  # a transcript row holds the hash, the others the id itself
        return request_id if event_id.startswith('cc-') else request_hash(request_id)
    requests = [row[:2] for row in rows if row[3] == 'success' and row[1] != row[0]]
    if not requests:
        return rows
    named, seen = {_source(event_id) for event_id, _ in requests}, {}
    for prefix in ('', *SOURCES):
        if named == {prefix}:
            continue  # nothing in this batch could be a twin of these
        inside = 'event_id >= ? AND event_id < ?'  # '.' follows '-': a range on the primary key
        where, args = (inside, [prefix, prefix[:-1] + '.']) if prefix else (
            ' AND '.join(f'NOT ({inside})' for _ in SOURCES), [x for p in SOURCES for x in (p, p[:-1] + '.')])
        if 'cc-' not in named and len(requests) <= 100:  # a live call: look for its own id only (a hash does not tell the id)
            where += f" AND request_id IN ({','.join('?' for _ in requests)})"
            args += [request_hash(rid) if prefix == 'cc-' else rid for _, rid in requests]
        seen[prefix] = {key(*r): r[0] for r in db.execute(
            f"SELECT event_id, request_id FROM requests WHERE {where} AND outcome = 'success' AND request_id <> event_id", args)}
    kept = []
    for row in rows:
        if row[3] == 'success' and row[1] != row[0]:
            source, k = _source(row[0]), key(*row[:2])
            twin = next((keys[k] for other, keys in seen.items() if other != source and k in keys), None)
            if twin is not None:
                if twins is not None:
                    twins.append((row, twin))
                continue
            seen.setdefault(source, {})[k] = row[0]
        kept.append(row)
    return kept


def _patiently(write, *args):
    """``write(*args)``, again while another process or thread holds the ledger, for at most BUSY_WAIT seconds. A write that found it
    busy stored nothing, and storing an event twice counts it once."""
    deadline = time.monotonic() + BUSY_WAIT
    while True:
        try:
            return write(*args)
        except sqlite3.OperationalError as error:
            if not _busy_error(error) or time.monotonic() >= deadline:
                raise
        time.sleep(random.uniform(0.001, 0.01))


def _store(path, agent, rows):
    """Write one agent's rows in one transaction; how many were new."""
    with closing(connect_writer(path)) as db:
        retention, max_bytes = retention_window(db), max_ledger_bytes(db)
        with writer_transaction(db):
            saved = described = 0
            for row in _drop_twins(db, rows):
                if insert(db, row, retention):
                    saved += 1
                    if row[6] is not None:  # the caller named the task: an explicit binding (core.ATTRIBUTED), not an inferred id
                        db.execute('INSERT INTO task_bindings VALUES (?, ?) ON CONFLICT DO NOTHING', (row[6], row[6]))
                described += insert_setup(db, row)
            set_meta(db, {'last_ingest_at': repr(time.time())})  # the batch was accepted, new or already recorded
            if saved and agent in FILE_IDS:  # beside calls read from its files, these are deleted sooner
                set_meta(db, {LIVE_AT: repr(time.time())})
            if saved or described:
                admit(db, path.resolve(), max_bytes, reserve=HEALTH_RESERVE)
        with suppress(OSError, sqlite3.Error):  # housekeeping only: never fails a write that committed
            maintain(db, path.resolve(), max_bytes)
    return saved


def record_many(events, home=None):
    """Write events; return ``(written, rejected)``. ``rejected`` is ``[(index into events, reason)]``; ``written``
    counts new rows only (a repeated event_id, or a request another source of the agent recorded, is a no-op). One connection and transaction per agent, committed agent
    by agent: if a later agent's write fails, earlier agents keep their rows (a rerun is idempotent). After each write
    one bounded batch of expired rows is pruned (core.maintain), so agent ledgers honour the retention window too."""
    home, rejected, by_agent = sources.hermes_home(home), [], {}
    for i, event in enumerate(events):
        try:
            e = validate(event)
        except ValueError as error:
            rejected.append((i, str(error)))
        else:
            by_agent.setdefault(e['agent'], []).append(_row(e))
    written = 0
    max_ledger_bytes(), retention_window()  # an invalid one fails even when there is nothing to write
    for agent, rows in by_agent.items():
        written += _patiently(_store, ledger_path(home, agent), agent, rows)
    return written, rejected


# --- calls read from an agent's own files (Claude Code, Codex, OpenCode) --------------------------------------------
#
# These files are read again and again, so what is stored must follow from the files and the clock, not from how often an
# ingest ran. A call is kept for a time counted from the call itself, never from its receipt. One that is older is not stored
# at any run. docs/sdk.md, "Storage".

DAY = 86400
FILE_DAYS = 90       # the longest range the dashboard offers
FILE_IDS = {'claude-code': 'cc-', 'codex': 'cx-', 'opencode': 'oc-'}  # how the event ids of these calls begin
CLOCK_SLACK = 3600   # seconds a noted time may be ahead of the clock before the clock of then is called wrong
FILE_BATCH = 5000    # rows per transaction
FILE_META = 'files'  # the ledger_meta entry, JSON: see file_meta
FILE_SCHEMA = 5      # an earlier version, which gives these calls 7 days from the ingest, refuses a ledger of this schema
LIVE_AT = 'live_at'  # the ledger_meta entry for when a call from another source was last recorded beside them


def file_meta(db):
    """What the last ingests of an agent's files noted in its ledger. ``schema``: that of the ledger then. Below FILE_SCHEMA an
    earlier version may have added and deleted calls since, so ``full`` and ``keep`` are left out.
    ``full``: the settings under which every file was read;
    ``keep``: the seconds its rows are kept; ``from``: older calls existed and are not stored; ``floor``: [the same, because the
    ledger was full; the byte limit then]; ``filled``: calls older than that were given to the daily history; ``gone``: the time
    before which calls were, or may have been, deleted under other settings, by an earlier version or for a full ledger;
    ``since``: the files were never all read, and the first shorter read began there;
    ``promised``: receipts that say more than ``keep`` were left so, as nobody had set a time;
    ``read``: {folder_id of each folder the calls came from: when an ingest last took in all it held, None when none has}."""
    if not _has_table(db, 'ledger_meta'):
        return {}
    row = db.execute('SELECT value FROM ledger_meta WHERE name = ?', (FILE_META,)).fetchone()
    try:
        data = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        return {}
    if type(data) is not dict:
        return {}
    return data if data.get('schema', 0) >= FILE_SCHEMA else {k: v for k, v in data.items() if k not in ('full', 'keep')}


def _file_window(now, db=None, study=None):
    """(seconds a call is kept, the time before which calls are not stored). By default whole UTC days, so that calls expire
    once a day; TOKENSCOPE_RETENTION_SECONDS, or what the ledger ``db`` has of it, is taken as it is. A study keeps everything."""
    given = ledger_setting(RETENTION, db)[0]
    keep = FILE_DAYS * DAY if given is None else given
    low = now - keep
    return keep, 0.0 if (study_mode(db) if study is None else study) else low if given is not None else low - low % DAY


def _file_settings(keep, db):
    return [0 if study_mode(db) else keep, max_ledger_bytes(db)]


def _raised(meta, low, db):
    """``low``, or the later time a full ledger was cut to. A higher byte limit lifts that cut."""
    floor = meta.get('floor')
    return max(low, floor[0]) if floor and max_ledger_bytes(db) <= floor[1] else low


def read_then(t, now):
    """The noted time of a read; None when it is unknown, or later than now because the clock was wrong then."""
    return t if type(t) in (int, float) and t <= now + CLOCK_SLACK else None


def _clock_was_ahead(meta, now):
    """Whether an ingest ran with a clock ahead of now. It took calls for expired that are not, so not every file is in the ledger."""
    return any(t is not None and read_then(t, now) is None for t in (meta.get('read') or {}).values())


def file_state(home, agent, now=None):
    """(the time before which calls are not stored, whether an ingest has read every file of the agent under these settings)."""
    now = time.time() if now is None else now
    with suppress(OSError, sqlite3.Error), reader(ledger_path(sources.hermes_home(home), agent)) as db:
        if db is not None:
            (keep, low), meta = _file_window(now, db), file_meta(db)
            return _raised(meta, low, db), meta.get('full') == _file_settings(keep, db) and not _clock_was_ahead(meta, now)
    return _file_window(now)[1], False


def folder_id(home, agent, folder, create=False):
    """Names a folder of agent files inside one ledger, so that a later ingest can tell whether it is the same: a hash of both
    paths, never a path. A home that was copied or moved, or came from somebody else, does not match. It is made with the
    home's project.key, so the ledger alone does not confirm a guessed path. None without a key; ``create`` makes one."""
    from . import projects  # local: only an ingest from files and what looks at one need it

    home = sources.hermes_home(home)
    if create:
        projects.make_key(home)
    folders = projects.Folders(home)
    names = [os.path.normcase(os.path.realpath(p)) for p in (ledger_path(home, agent), folder)]
    return folders.stamp(folders.named('\0'.join(['files', *names]))) if folders.stable else None


def last_read(home, agent, folder, now=None):
    """When an ingest last took in all that ``folder`` held; None when that is not known, or was for calls kept for another time."""
    if not file_state(home, agent, now)[1]:
        return None
    with suppress(OSError, sqlite3.Error), reader(ledger_path(sources.hermes_home(home), agent)) as db:
        return (file_meta(db).get('read') or {}).get(folder_id(home, agent, folder))
    return None


# The checkpoint beside an agent's ledger: {hash of a file's path: its size and mtime when all of it was last stored}. A file
# that still matches holds nothing new. It counts only while file_state says that every file was read.

def checkpoint_path(home, agent):
    return ledger_path(sources.hermes_home(home), agent).parent / f'{agent}-checkpoint.json'


def file_key(path, root):
    """Hash of the path relative to the agent's folder (posix form), so no absolute path or user name is derivable."""
    base = os.path.join(root, '')
    if str(path).startswith(base):  # the usual case, without pathlib: a report does this for every file
        rel = str(path)[len(base):].replace(os.sep, '/')
    else:
        try:
            rel = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        except (OSError, ValueError):
            rel = Path(path).name  # never the absolute path: the name holds only the thread id and a timestamp
    return hashlib.sha256(rel.encode('utf-8', 'replace')).hexdigest()


def file_mark(path):
    st = os.stat(path)
    return {'size': st.st_size, 'mtime_ns': st.st_mtime_ns}


def load_checkpoint(home, agent, now=None):
    """The checkpoint, {} while the ledger does not hold what it stands for: one that was deleted, or that keeps calls for
    another time than it did."""
    if not file_state(home, agent, now)[1]:
        return {}
    try:
        data = json.loads(checkpoint_path(home, agent).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if type(v) is dict} if type(data) is dict else {}  # an old/foreign one: read all again


REPLACE_WAIT = 1.0  # seconds


def save_checkpoint(home, agent, data):
    """Windows refuses to replace a file that another process has open, as a report has that looks for new files. That is over in
    a moment. If not, the old checkpoint stays: the files that changed since are then read once more, and no call is lost."""
    path, until = checkpoint_path(home, agent), time.monotonic() + REPLACE_WAIT
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, sort_keys=True)
        while True:
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if time.monotonic() >= until:
                    break
            time.sleep(0.02)
        os.unlink(tmp)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def _to_history(path, now):
    """Add the ledger to the daily history, before calls that may not be in it yet are deleted. False: not now, try later."""
    if os.environ.get('TOKENSCOPE_HISTORY') == '0':
        return True
    from . import history  # local: only an ingest that deletes calls needs it

    try:
        history.roll(path, now=now)
    except history.HistoryError:
        pass  # the store cannot be used as it is, and `history` says so: that must not keep calls for ever
    except (OSError, sqlite3.Error):
        return False
    return True


class _Files:
    """One run of record_files on an open ledger."""
    OURS = '((+event_id >= ? AND +event_id < ?) OR started_at < ?)'  # +: by the index on started_at

    def __init__(self, db, path, prefix, now):
        self.db, self.path, self.now, self.max_bytes = db, path.resolve(), now, max_ledger_bytes(db)
        self.range, self.deleted = (prefix, prefix[:-1] + '.'), 0  # '.' follows '-'
        self.keep, self.low = _file_window(now, db)
        self.retain = self.keep + DAY  # an ingest deletes these rows, after adding them to the history; core.maintain only if none runs
        self.meta = {**file_meta(db), 'schema': _ledger_version(db)}
        if self.meta.get('floor') and _raised(self.meta, self.low, db) == self.low:
            del self.meta['floor']  # the clock has overtaken the cut, or a higher limit lifts it
        self.low = _raised(self.meta, self.low, db)
        settings = _file_settings(self.keep, db)
        if self.meta.get('full') != settings or _clock_was_ahead(self.meta, now):
            self.meta.pop('full', None)
        given = ledger_setting(RETENTION, db)[1] != 'default'
        if self.meta.get('keep') != self.keep or given and self.meta.get('promised'):  # another setting, or rows of an earlier version, which counted from the receipt
            before, others = self.meta.get('keep'), False
            if before is None:  # nothing says how the calls got here
                others = db.execute('SELECT 1 FROM requests WHERE event_id < ? OR event_id >= ? LIMIT 1', self.range).fetchone()
                used = db.execute("SELECT 1 FROM requests UNION ALL SELECT 1 FROM observer_health WHERE name = 'pruned' LIMIT 1").fetchone()
                before = retention_window(db) if used else None
            # Only a time that somebody set shortens what the receipts say: they may be of a longer one that was not stored.
            said = '0' if given else 'coalesce((SELECT a.retain_until FROM request_receipts a WHERE a.event_id = r.event_id), 0)'
            with writer_transaction(db):
                db.execute(f'INSERT OR REPLACE INTO request_receipts SELECT event_id, max(started_at + ?, {said}) FROM requests r '
                           f'WHERE event_id >= ? AND event_id < ? AND {DATED}', (self.retain, *self.range))
                if others:
                    set_meta(db, {LIVE_AT: repr(time.time())})
            self.meta.update(keep=self.keep, promised=not given, gone=max(self.meta.get('gone', 0), 0 if before is None else now - before))

    def checkpoint(self):
        """Empty the write-ahead log, which counts against the byte limit. False while a reader holds it."""
        return not self.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]

    def forget(self, before, live=None):
        """Delete the files' calls from before that time, but not one whose receipt promises more than the settings do and is still
        good. ``live``, for a full ledger: whatever the receipts say, and those of other sources from before ``live`` as well.
        Returns how many, None when the history could not take them in now."""
        due = '' if live is not None else (' AND NOT EXISTS (SELECT 1 FROM request_receipts a WHERE a.event_id = requests.event_id '
                                           'AND a.retain_until > max(started_at + ?, ?))')
        ids = self.db.execute(f'SELECT event_id FROM requests WHERE started_at < ? AND {self.OURS}{due}',
                              (before, *self.range, live or 0.0, *((self.retain, self.now) if due else ()))).fetchall()
        if not ids:
            return 0
        self.checkpoint()
        if not _to_history(self.path, self.now):
            return None
        with writer_transaction(self.db):
            if study_mode(self.db):  # one that began in another process since the window was read
                return 0
            prune(self.db, ids, self.max_bytes, NOTE_SHARE // 2)  # twice the notes: this can make room, and files give calls back
        self.checkpoint()
        self.deleted += len(ids)
        return len(ids)

    def make_room(self):
        """The ledger is full: delete its oldest calls, an eighth of them, and store nothing older from now on. False when there
        is nothing to delete. Raises LedgerFull while a reader pins the log, or for a study, which must keep its rows."""
        if study_mode(self.db) or not self.checkpoint():
            raise disk_full(self.db)
        gone = self.forget(self.low)  # only here to reach the history
        if gone is None:
            return False
        if not gone:
            live = self.now - retention_window(self.db)  # older calls of other sources are there only as twins (see add)
            mine = (*self.range, live)
            count = self.db.execute(f'SELECT count(*) FROM requests WHERE {self.OURS}', mine).fetchone()[0]
            row = self.db.execute(f'SELECT started_at FROM requests WHERE {self.OURS} ORDER BY started_at LIMIT 1 OFFSET ?',
                                  (*mine, max(1, count // 8))).fetchone()
            if row is None or not self.forget(row[0], live):
                return False
            self.low = row[0]
            self.meta.update(floor=[self.low, self.max_bytes], gone=max(self.meta.get('gone', 0), self.low))
            self.save()
        try:
            with writer_transaction(self.db):
                admit(self.db, self.path, self.max_bytes, reserve=HEALTH_RESERVE)
        except LedgerFull:  # freed pages stay in the file, which is what counts
            self.db.execute('VACUUM')
            self.checkpoint()
        return True

    def add(self, rows):
        """Insert ``rows`` in one transaction; the start times of the new ones."""
        new, twins, described = [], [], 0
        with writer_transaction(self.db):
            for row in _drop_twins(self.db, rows, twins):
                if insert(self.db, row, self.keep, row[11] + self.retain):
                    new.append(row[11])
                described += insert_setup(self.db, row)
            # another source's record stands for this call, so it stays as long as the call would
            self.db.executemany('UPDATE request_receipts SET retain_until = ?1 WHERE event_id = ?2 AND retain_until < ?1',
                                [(row[11] + self.retain, twin) for row, twin in twins])
            if new or described:
                admit(self.db, self.path, self.max_bytes, reserve=HEALTH_RESERVE)
        if new or described:
            self.checkpoint()
        return new

    def note(self, events, early):
        """Remember which sessions have calls in the files that are not stored, as `prune` does for those it deletes: those from before
        the time calls are kept, and of ``early`` (left out by a shorter read) all that no source recorded. Only sessions that have others
        in the ledger: of the rest nothing looks whole. One of which this read had all that was deleted, and stored it, is no longer named."""
        how, read, rows = 2 if from_transcript(self.range[0]) else 1, [*events, *early], []
        with writer_transaction(self.db):
            until = max([self.low, *(math.nextafter(e['started_at'], math.inf) for e in early)])
            there = {r[0] for r in self.db.execute('SELECT event_id FROM requests WHERE started_at < ?', (until,))}
            gone = [e for e in events if e['started_at'] < self.low and e.get('event_id') not in there]
            early = [e for e in early if e.get('event_id') not in there]
            back = self.db.execute('SELECT session, first_at FROM deleted_sessions WHERE how = ? AND first_at >= ?',  # none of another source
                                   (how, self.low)).fetchall() if _has_table(self.db, 'deleted_sessions') else []
            if gone or early or back:
                stored = {None, *(r[0] for r in self.db.execute('SELECT DISTINCT session_id FROM requests'))}
                gone, early = ([e for e in es if e.get('session_id') in stored] for es in (gone, early))
                first = {}
                for e in read if back else ():
                    sid = e.get('session_id')
                    first[sid] = min(e['started_at'], first.get(sid, math.inf))
                first = {digest(s) if s else '': at for s, at in first.items() if s in stored}
                # a file is read whole, so with the first of its calls the later ones were read too; any that is still missing is in `gone`
                for session in [s for s, at in back if first.get(s, math.inf) <= at]:
                    self.db.execute('DELETE FROM deleted_sessions WHERE session = ?', (session,))
            for e in early:  # one that is not valid would not be stored by a full read either
                with suppress(ValueError):
                    rows.append(_row(validate(e)))
            gone = [(e.get('session_id'), e['started_at']) for e in gone] + [(row[4], row[11]) for row in _drop_twins(self.db, rows)]
            note_deleted(self.db, [(*g, how == 2) for g in gone])

    def save(self, **more):
        with writer_transaction(self.db):
            set_meta(self.db, {FILE_META: json.dumps(self.meta), **more})


def _past(db, agent, now):
    """How many calls the ledger keeps only for its study: those past their time, which are deleted once it ends."""
    prefix = FILE_IDS.get(agent, '')
    ours = (prefix, prefix[:-1] + '.' if prefix else '')
    keep, low = _file_window(now, db, study=False)
    # as _Files.forget: a receipt that promises more counts, unless somebody set a time
    promised = '' if ledger_setting(RETENTION, db)[1] != 'default' else (
        'AND NOT EXISTS (SELECT 1 FROM request_receipts a WHERE a.event_id = r.event_id AND a.retain_until > max(r.started_at + ?3, ?5))')
    return db.execute(f"""SELECT count(*) FROM requests r LEFT JOIN request_receipts t ON t.event_id = r.event_id
        WHERE CASE WHEN r.event_id >= ?1 AND r.event_id < ?2 THEN r.started_at < ?4 {promised}
        ELSE coalesce(t.retain_until, (SELECT legacy_retain_until FROM ledger_retention)) < ?5 END""",
                      (*ours, keep + DAY, _raised(file_meta(db), low, db), now)).fetchone()[0]


def settle_study(name, path, agent=None, dry_run=False, now=None, begin=False):
    """What a person's own ``ingest`` or ``init`` says about a ledger that notes a study; None for any other. With
    TOKENSCOPE_STUDY=0 it ends the study first. Nothing else does, whatever its environment says: no hook, automatic update,
    SDK program or observer calls this. ``begin``: TOKENSCOPE_STUDY=1 starts one, for `init`, which writes to no ledger of Hermes or the SDK."""
    given = os.environ.get(STUDY)
    if given == '1':
        with reader(path) as db:
            if not begin or dry_run or db is None or STUDY in _stored_settings(db):
                return None
        connect_writer(path).close()  # it notes the study
        return f'{name} now keeps all its calls for a study. To end that, run `tokenscope init` once with {STUDY}=0'
    with reader(path) as db:
        if db is None or not study_mode(db):
            return None
        past = _past(db, agent, time.time() if now is None else now)
    calls = f"{past:,} call{'' if past == 1 else 's'}"
    if given != '0' or dry_run:
        return (f'{name} keeps all its calls for a study ({STUDY}=1 of an earlier run). To end that, set {STUDY}=0 for one ingest or init: '
                f'{calls} past the retention time will then be deleted')
    end_study(path)
    longer = f'set a longer {RETENTION} together with {STUDY}=0' if agent in FILE_IDS else 'export them first'
    return (f'the study in {name} has ended ({STUDY}=0). {calls} past the retention time {"is" if past == 1 else "are"} deleted from now on. '
            f'To keep such calls next time, leave {STUDY} unset, or {longer}')


UNREAD = ('unreadable_file', 'unreadable_dir', 'unreadable_db')  # what an adapter counts when it could not read everything


def record_files(agent, events, home=None, *, old=(), full=False, now=None, folder=None, since=None, unread=False, early=()):
    """Write the calls read from an agent's own files. ``events`` are those since ``file_state``'s time, ``old`` the earlier
    ones, ``full`` whether every file was read, ``folder`` where they are, ``since`` the
    time a shorter read began at, ``early`` the calls it left out (only noted, see _Files.note) and ``unread`` whether some
    could not be read. Returns {written, rejected: as record_many, unstored: events left out because
    the ledger is full, full_from: the time a full ledger was cut to, or None}. Reading the same files again changes nothing.

    ``old`` calls are stored in no ledger. The first full read of a new ledger passes them through it to the daily history,
    which keeps their sums for longer."""
    now, home, prefix = time.time() if now is None else now, sources.hermes_home(home), FILE_IDS[agent]
    path, known, plain = ledger_path(home, agent), set(), set()  # plain: recorded without a setup, as before schema 5
    with suppress(OSError, sqlite3.Error), reader(path) as db:
        if db is not None:
            rows = db.execute(f"SELECT event_id, {'setup_id' if _has_table(db, 'setups') else 'NULL'} FROM requests "
                              'WHERE event_id >= ? AND event_id < ?', (prefix, prefix[:-1] + '.')).fetchall()
            known, plain = {r[0] for r in rows}, {r[0] for r in rows if r[1] is None}
    rows, rejected = [], []
    for i, event in enumerate(events):
        eid = event.get('event_id')
        if eid in known and not (eid in plain and any(event.get(k) is not None for k in SETUP_FIELDS)):
            continue
        try:
            rows.append(_row(validate(event)))
        except ValueError as error:
            rejected.append((i, str(error)))
    out = dict(written=0, rejected=rejected, unstored=0, full_from=None, max_bytes=None)
    if not rows and not old and not path.is_file():
        return out  # an agent that was never used gets no ledger
    with closing(connect_writer(path)) as db:
        run = _Files(db, path, prefix, now)
        run.forget(run.low)
        if full and not run.meta.get('filled') and os.environ.get('TOKENSCOPE_HISTORY') != '0':
            from . import history

            if not (known and history.path_of(path).is_file()):  # else an earlier version has done it
                since = now - history.MAX_DAYS * DAY
                rows += [_row(validate(e)) for e in old if e['started_at'] >= since]
            run.meta['filled'] = True
        rows.sort(key=lambda row: row[11])  # oldest first, so a full ledger ends with the newest calls
        new, i, size, tries = [], 0, FILE_BATCH, 0
        while i < len(rows):
            try:
                new += run.add([row for row in rows[i:i + size] if row[11] >= run.low or 'floor' not in run.meta])
            except LedgerFull:
                tries += 1
                if tries > 4 or not run.make_room():
                    if size == 1:
                        raise
                    size, tries = max(1, size // 8), 0
                continue
            i, tries = i + size, 0
        run.forget(run.low)
        run.note([*old, *events], early)
        if old or run.deleted or run.meta.get('from'):
            run.meta['from'] = run.low
        if full:
            run.meta['full'] = _file_settings(run.keep, db)
            run.meta.pop('since', None)
        elif since is not None and not known:
            run.meta['since'] = since
        if folder is not None:
            name = folder_id(home, agent, folder, create=True)
            key = name and name.split(':')[0]  # what another key named can never be matched again
            read = {k: read_then(t, now) for k, t in (run.meta.get('read') or {}).items() if k.split(':')[0] == key}
            last = read.get(name)  # a shorter read brings the ledger up to date only when it leaves no gap after the last one
            whole = not unread and (full or since is not None and last is not None and since <= last)
            run.meta['read'] = {**read, name: now if whole else last} if name else {}
        run.save(last_ingest_at=repr(time.time()))
        with suppress(OSError, sqlite3.Error):  # housekeeping only, as in record_many
            maintain(db, run.path, run.max_bytes)
    out.update(written=sum(t >= run.low for t in new), unstored=sum(e['started_at'] < run.low for e in events),
               full_from=run.low if 'floor' in run.meta else None, max_bytes=run.max_bytes)
    return out


def ingest_files(agent, events, home, out, skipped, *, folder, since, dry_run, now, early=()):
    """Record what an adapter read: ``events`` are valid. Puts calls, written, duplicates and what was left out into ``out`` and
    ``skipped``. ``since`` is None when every file of ``folder`` was read, else ``early`` has the calls
    from before it. Returns the events that were already stored or are now, for the adapter to complete."""
    low, _ = file_state(home, agent, now)
    old, events = [e for e in events if e['started_at'] < low], [e for e in events if e['started_at'] >= low]
    skipped['older_than_kept'] = len(old)
    out.update(calls=len(events), written=0, duplicates=0)
    if dry_run:
        return []
    done = record_files(agent, events, home, old=old, full=since is None, now=now, folder=folder, since=since,
                        unread=any(skipped.get(k) for k in UNREAD), early=early)
    bad = {i for i, _ in done['rejected']}
    skipped['rejected_invalid'] += len(bad)
    skipped['ledger_full'] = done['unstored']
    out.update(calls=len(events) - done['unstored'], written=done['written'],
               duplicates=len(events) - done['unstored'] - done['written'] - len(bad))
    if done['full_from'] is not None:
        out['ledger_full'] = dict(stored_from=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(done['full_from'])),
                                  max_bytes=done['max_bytes'])
    return [e for i, e in enumerate(events) if i not in bad] if out['duplicates'] else []


def full_text(out):
    """What an ingest says when the ledger is at its byte limit; nothing otherwise."""
    cut = out.get('ledger_full')
    return '' if not cut else (f"\nledger full: calls from before {cut['stored_from']} are not stored. They fit in a higher "
                               f"TOKENSCOPE_MAX_BYTES (now {cut['max_bytes']:,})")


def record(event, home=None):
    """Write one event; True when new, False when its event_id was already recorded. Raises ValueError if invalid."""
    written, rejected = record_many([event], home)
    if rejected:
        raise ValueError(rejected[0][1])
    return bool(written)


def home_health(home=None, *, days=7):
    """``tokenscope health`` as data (``tokenscope.health.v1``): facts and reasons over every ledger under ``home``."""
    from . import health  # local: it loads the report modules, which a recorder does not need

    return health.view(home, days=days)


def history(home=None, *, profile=None, days=28, store=None):
    """``tokenscope history --json`` as data (``tokenscope.history.v1``, docs/history.md). Reads only. ``profile``: a name such as
    ``agent:my-bot`` or several; ``store``: the experiments file, as ``--store``."""
    from . import history as report  # local: it loads the report modules, which a recorder does not need

    if type(days) is not int or not report.MIN_PERIOD <= days <= report.MAX_PERIOD:
        raise ValueError(f'days must be an integer {report.MIN_PERIOD}-{report.MAX_PERIOD}')
    return report.stamped(sources.hermes_home(home), [profile] if type(profile) is str else profile, days, store)[0]


def update_history(home=None, *, profile=None):
    """``tokenscope history update``: add the ledgers' calls to the daily history before they expire. {profile: 'updated', or why it
    was not}. It reads whole ledgers, so call it from a job, not beside a measured call."""
    from . import history as report

    return dict(report.update(sources.hermes_home(home), [profile] if type(profile) is str else profile, timeout=10))


def define_task(task_id, *, parent=None, project=None, home=None, replace=False):
    """Record a task that may span agents, with its parent task and project (docs/v2-attribution.md). True when new."""
    from . import tasks  # local: only callers that use tasks load the reports it builds on

    return tasks.define(task_id, parent, project, home, replace)


def bind_task(task_id, profile, *, session=None, start=None, end=None, events=None, attempt=None, agent_version=None,
              config_version=None, home=None):
    """Tie calls of ``profile`` (``agent:<name>`` or a Hermes profile) to a task: a session, the part of one between ``start``
    and ``end``, named event ids, or a period (inferred). Returns the binding id. An event's own ``task_id`` needs no binding."""
    from . import tasks

    return tasks.bind(task_id, profile, session, start, end, events, attempt, agent_version, config_version, home)


def record_outcome(id, passed, *, session=None, profile=None, start=None, end=None, score=None, kind=None, labels=None, home=None,
                   replace=False):
    """Record whether a task passed (docs/outcomes.md), with the ``session`` that worked on it, or its ``start`` and ``end`` (inferred).
    ``profile``: whose session it is (``agent:<name>`` or a Hermes profile), needed when several use the id. Raises ValueError for
    invalid input and FileExistsError for an id that is recorded, unless ``replace``. Returns what was stored."""
    from . import outcomes

    if type(passed) is not bool:
        raise ValueError('passed must be True or False')
    return outcomes.record_outcome(sources.hermes_home(home), id, passed, score, kind, labels, session, start, end, replace, profile)


def set_outcome_profile(id, profile, *, home=None):
    """Say whose session a stored outcome means, when several profiles use its id. ``id``: one, or several; all else about them stays."""
    from . import outcomes

    outcomes.set_profile(sources.hermes_home(home), [id] if type(id) is str else list(id), profile)


@contextmanager
def track(agent, *, home=None, **fields):
    """Time a call and record it. Yields a dict: the caller sets ``input_tokens`` etc. on it. An exception becomes
    outcome failure (type name only) and is re-raised. Recording problems are logged, never raised: telemetry must
    not break the call it measures."""
    began, own_start = time.monotonic(), 'started_at' not in fields
    event = {'agent': agent, 'event_id': uuid.uuid4().hex, 'started_at': time.time(), **fields}
    try:
        yield event
    except BaseException as error:
        try:
            status = getattr(error, 'status_code', None)
        except Exception:  # noqa: BLE001 - a property of the caller's class
            status = None
        event.update(outcome='failure', error_type=identifier(type(error).__name__),  # a name outside ASCII is unknown
                     status_code=status if type(status) is int and 100 <= status <= 599 else None)
        raise
    else:
        event['outcome'] = 'success'
    finally:
        try:  # the caller holds the event and may have left anything in it
            # Timing our own start: ended_at = started_at + monotonic elapsed, so a wall-clock step cannot invert it.
            event['ended_at'] = (event['started_at'] + (time.monotonic() - began)
                                 if own_start and type(event.get('started_at')) is float else time.time())
            record(event, home)
        except LedgerTooNew:
            pass  # connect_writer already warned once for the process; a warning per call would flood the log
        except Exception as error:  # noqa: BLE001 - never mask the caller's exception or break its call
            import logging
            logging.getLogger('tokenscope').warning('usage not recorded: %s', type(error).__name__)
