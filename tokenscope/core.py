"""SQLite ledger and read-only reporting for the Hermes observer contract."""

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from .measure import from_transcript

HOOKS = ('post_api_request', 'api_request_error', 'post_auxiliary_call')
# Ledger schema version, stored as PRAGMA user_version. Every schema change adds a numbered step to UPGRADE_STEPS below
# and bumps this constant (docs/core.md, "Versioning policy"). The numbers follow the shipped history:
#   1  baseline: requests, task_bindings, observer_health
#   2  receipt-time retention: request_receipts, its index, ledger_retention
#   3  cache_fingerprints (with its later columns and expiry index) and request_timing
#   4  requests.cache_write_5m_tokens / cache_write_1h_tokens (NULL = TTL split unknown) and ledger_meta
#   5  setups, and requests.setup_id: how the agent was set up when it made a call
# A ledger from before versioning reads 0; its real tables decide where it stands (_inferred_version).
LEDGER_SCHEMA_VERSION = 5
# Per-step DDL, frozen once released (see UPGRADE_STEPS); SCHEMA is composed from it, so SCHEMA cannot be edited
# without editing a released step.
SCHEMA_V1 = '''
CREATE TABLE IF NOT EXISTS requests (
    event_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, kind TEXT NOT NULL,
    outcome TEXT NOT NULL, session_id TEXT, turn_id TEXT, hermes_task_id TEXT,
    provider TEXT, model TEXT, api_mode TEXT, aux_task TEXT, started_at REAL,
    ended_at REAL, retry_count INTEGER, error_type TEXT, status_code INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
    cache_write_tokens INTEGER, reasoning_tokens INTEGER
);
CREATE TABLE IF NOT EXISTS task_bindings (hermes_task_id TEXT PRIMARY KEY, task_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observer_health (name TEXT PRIMARY KEY, count INTEGER NOT NULL);
'''
SCHEMA_V2 = '''CREATE TABLE IF NOT EXISTS request_receipts (event_id TEXT PRIMARY KEY, retain_until REAL NOT NULL);
CREATE INDEX IF NOT EXISTS request_receipts_expiry ON request_receipts(retain_until);
CREATE TABLE IF NOT EXISTS ledger_retention (legacy_retain_until REAL);
'''
SCHEMA = SCHEMA_V1 + SCHEMA_V2
# Keyed hashes of request segments for cache-bust diagnosis (docs/cache-bust.md). Added after 0.2.x; no text.
CACHE_FINGERPRINTS = '''CREATE TABLE IF NOT EXISTS cache_fingerprints (
    session_id TEXT NOT NULL, api_request_id TEXT NOT NULL, started_at REAL, key_id TEXT,
    system_hash TEXT, tools_hash TEXT, history_hash TEXT, history_prefix_hash TEXT,
    message_count INTEGER, prev_message_count INTEGER, tool_count INTEGER, tools_diff TEXT,
    retain_until REAL NOT NULL, prev_api_request_id TEXT, cache_ttl_s INTEGER, cache_ttl_min_s INTEGER,
    PRIMARY KEY (session_id, api_request_id)
)'''
# Columns added after the first pre-release draft of the table; a draft table gains them in place.
FINGERPRINT_ADDED = (('prev_api_request_id', 'TEXT'), ('cache_ttl_s', 'INTEGER'), ('cache_ttl_min_s', 'INTEGER'))
FINGERPRINT_INDEX = 'CREATE INDEX IF NOT EXISTS cache_fingerprints_expiry ON cache_fingerprints(retain_until)'
FINGERPRINT_COLUMNS = ('session_id', 'api_request_id', 'started_at', 'key_id', 'system_hash', 'tools_hash',
                       'history_hash', 'history_prefix_hash', 'message_count', 'prev_message_count', 'tool_count',
                       'tools_diff', 'retain_until', 'prev_api_request_id', 'cache_ttl_s', 'cache_ttl_min_s')
FINGERPRINT_INSERT = (f"INSERT OR REPLACE INTO cache_fingerprints ({', '.join(FINGERPRINT_COLUMNS)}) "
                      f"VALUES ({','.join('?' for _ in FINGERPRINT_COLUMNS)})")
# Stream timing of a main call (docs/latency.md), added in 0.6. A side table rather than new `requests` columns: an
# earlier release inserts positional 21-value rows, so extra columns would break a downgrade. A row exists only when the
# hook carried `first_chunk_at`; NULL there means Hermes reported no first chunk (not streamed), never 0.
REQUEST_TIMING = '''CREATE TABLE IF NOT EXISTS request_timing (
    event_id TEXT PRIMARY KEY, first_chunk_at REAL, finish_reason TEXT
) WITHOUT ROWID'''
# Every report reads a date window (`started_at >= ?`) and the context view reads the latest call (ORDER BY started_at
# DESC LIMIT 1). Without this index each is a scan (and sort) of the whole ledger: 0.22 s for the latest call on a
# 650k-row ledger, under 0.1 ms with it. Cost: about 8.5% more ledger bytes, one B-tree append per row (rows arrive
# in time order) and a one-time build (0.5 s at 650k rows, on the observer's writer thread, never the hook).
# Not a numbered schema step: it changes no row or column, every reader is correct with or without it (SQLite plans
# either way), and a version bump would make an older tokenscope refuse the ledger. It is built only when the disk
# budget admits it (ensure_request_index), so it never pushes a full ledger past TOKENSCOPE_MAX_BYTES.
# Schema 4: the cache-write TTL split (a 1h write costs more than a 5m one) and a small key/value table for the last
# error text of the writer counters. The split columns are NULL when unknown, never 0; when both are known they add up
# to `cache_write_tokens`, which stays the total. Added with ALTER TABLE, so the 21-column positional INSERT of earlier
# releases would fail on a v4 ledger: they refuse it first (the version guard), and `insert` below names its columns.
SPLIT_COLUMNS = ('cache_write_5m_tokens', 'cache_write_1h_tokens')
# Schema 5: what an SDK event or an ingest said about the agent's setup at that call, as a JSON object of the SETUP_FIELDS it knew
# (docs/sdk.md), and the `project` it named. Calls share a setup, so each is stored once: a call costs two bytes here, not two hundred. `calls`
# counts them, so that a setup goes with its last call. A call without one has an unknown setup.
SETUP_WORDS = ('agent_version', 'config_version', 'effort', 'permission_mode', 'sandbox', 'mode', 'cache_ttl', 'instructions')
SETUP_COUNTS = ('mcp_servers', 'context_window')
SETUP_FIELDS = SETUP_WORDS + SETUP_COUNTS
SETUPS = 'CREATE TABLE IF NOT EXISTS setups (id INTEGER PRIMARY KEY, setup TEXT NOT NULL UNIQUE, calls INTEGER NOT NULL)'
LEDGER_META = 'CREATE TABLE IF NOT EXISTS ledger_meta (name TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID'
REQUEST_COLUMNS = ('event_id', 'request_id', 'kind', 'outcome', 'session_id', 'turn_id', 'hermes_task_id', 'provider',
                   'model', 'api_mode', 'aux_task', 'started_at', 'ended_at', 'retry_count', 'error_type', 'status_code',
                   'input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
REQUEST_INDEX = 'CREATE INDEX IF NOT EXISTS requests_started ON requests(started_at)'
REQUEST_INDEX_BYTES_PER_ROW = 48  # measured ~42 (8-byte REAL key + rowid + cell overhead); rounded up


class Request(tuple):
    """A ``requests`` row. ``timing`` is its ``(first_chunk_at, finish_reason)`` for ``request_timing``, or None when
    the hook did not report stream timing (auxiliary and failed calls, or a Hermes without ``first_chunk_at``)."""
    timing = None
    setup = None  # JSON object of the SETUP_FIELDS and the project the source reported, else None
    split = None  # (cache_write_5m_tokens, cache_write_1h_tokens) when the source reported the TTL split, else None


class Fingerprint(tuple):
    """A ``cache_fingerprints`` row on its way to the ledger (tells it apart from a ``requests`` row in the queue).

    Defined here, not in ``cachebust``, so the observer imports nothing from the optional feature."""


class FingerprintPurge(tuple):
    """``(key_id,)``: delete every fingerprint row hashed under that key. Queued once by a hook that stopped because
    `cachebust off` (or a new key) made its key stale, so digests it wrote after the CLI's delete do not survive."""


HEALTH_RESERVE = 32 * 1024
TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_tokens', 'reasoning_tokens')
COVERAGE_FIELDS = ('with_usage', 'failed', 'auxiliary', 'stream_handoffs')
IDENTIFIER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:/@+\-]{0,255}', re.ASCII)


def plain(text):
    """`text` with every character a terminal may act on (escapes, bidi marks) written as \\uXXXX; line breaks and tabs stay."""
    if text.isprintable():
        return text
    return ''.join(c if c.isprintable() or c in '\n\t' else ''.join(
        f'\\u{int.from_bytes(b, "big"):04x}' for b in (lambda u: (u[:2], u[2:]))(c.encode('utf-16-be', 'surrogatepass')) if b) for c in text)


def identifier(value):
    if type(value) is str and len(value) <= 256 and '://' not in value and IDENTIFIER.fullmatch(value):
        return value
    return None


MODEL_VARIANT = re.compile(r'\[[A-Za-z0-9]{1,16}\]\Z', re.ASCII)


def model_id(value):
    """``identifier``, plus one trailing context-variant suffix: hosts name the 1M-context variant ``claude-opus-5-6[1m]``."""
    if type(value) is not str or len(value) > 256:
        return None
    return value if identifier(MODEL_VARIANT.sub('', value)) else None


def base_model(name):
    """``name`` without the ``[1m]`` suffix: the 1M-context variant is the same model at the same price."""
    return name.removesuffix('[1m]')


def _integer(value):
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _timestamp(value):
    return float(value) if type(value) in (float, int) and 0 <= value < 10**11 and math.isfinite(value) else None


def _usage(value):
    # Hermes delivers canonical buckets, not the wire payload. Do not renormalize by route.
    if type(value) is not dict:
        return (None,) * len(TOKEN_FIELDS)
    uncached, output, read, write, reasoning = (
        _integer(value.get(key)) for key in
        ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'reasoning_tokens')
    )
    total = _integer(value.get('prompt_tokens'))
    if uncached is not None and read is not None and write is not None:
        computed = uncached + read + write
        if total is not None and total != computed:
            return (None,) * len(TOKEN_FIELDS)
        total = computed
    return total, output, read, write, reasoning


def project(hook, payload):
    """Select and validate metadata before queuing. Never retain hook objects or free text."""
    if hook not in HOOKS:
        raise ValueError('unsupported hook')
    request_id = identifier(payload.get('api_request_id'))
    if request_id is None:
        raise ValueError('missing request identity')
    session, turn, task, provider, mode, aux_task = (
        identifier(payload.get(k)) for k in
        ('session_id', 'turn_id', 'task_id', 'provider', 'api_mode', 'aux_task')
    )
    model = model_id(payload.get('model'))
    if model is None:  # Hermes also reports the model the response names; better than leaving the row to a state.db join
        model = model_id(payload.get('response_model'))
    error = payload.get('error')
    aux = hook == 'post_auxiliary_call'
    failed = hook == 'api_request_error' or (aux and error is not None)
    error_type = identifier(payload.get('error_type')) if failed else None
    if hook == 'api_request_error' and type(error) is dict:
        error_type = identifier(error.get('type'))
    started = _timestamp(payload.get('started_at'))
    ended = _timestamp(payload.get('ended_at'))
    retry = _integer(payload.get('retry_count'))
    # Main retries share a logical ID and start time. Only their error completions
    # carry an attempt timestamp; aux starts are per attempt, including fallbacks.
    key = [hook, session, request_id, started]
    if aux:
        key.append(retry)
    elif failed:
        key.extend((ended, retry))
    event_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    status = _integer(payload.get('status_code')) if failed else None
    if status is not None and not 100 <= status <= 599:
        status = None
    outcome = ('failed' if failed else 'stream_handoff' if aux and payload.get('streaming') is True else 'success')
    row = Request((event_id, request_id, 'auxiliary' if aux else 'main', outcome,
                   session, turn, task, provider, model, mode, aux_task if aux else None, started, ended, retry,
                   error_type, status, *_usage(payload.get('usage'))))
    if hook == 'post_api_request' and 'first_chunk_at' in payload:  # absent key = timing not reported (unknown)
        first = payload['first_chunk_at']
        ts = None if first is None else _timestamp(first)
        # None = Hermes saw no first chunk (not streamed); an unparseable value records nothing, so it reads as
        # 'not recorded' rather than asserting 'not streamed' from garbage
        if first is None or ts is not None:
            row.timing = (ts, identifier(payload.get('finish_reason')))
    return row


def runtime_setting(name, default, minimum, maximum):
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        value = None
    if value is None or not minimum <= value <= maximum:
        raise ValueError(f'{name} must be an integer between {minimum} and {maximum}')
    return value


MIN_LEDGER_BYTES = 512 * 1024  # below 400 KiB `admit` refuses the first call of a new ledger of schema 5


DEFAULT_LEDGER_BYTES = 64 * 1024**2
DEFAULT_RETENTION = 7 * 86400
MAX_BYTES, RETENTION = 'TOKENSCOPE_MAX_BYTES', 'TOKENSCOPE_RETENTION_SECONDS'
LEDGER_SETTINGS = {MAX_BYTES: (MIN_LEDGER_BYTES, 1024**4), RETENTION: (1, 3650 * 86400)}
STUDY = 'TOKENSCOPE_STUDY'
SETTINGS_META = 'settings'  # the ledger_meta entry, JSON {variable: [value, None for the default; where it came from]}


def ledger_setting(name, db=None):
    """(value, where it comes from) of the size limit or the retention time; None stands for the default. The variable wins.
    A process without it, such as a hook, goes by what ``connect_writer`` stored in the ledger ``db`` when another one had it."""
    low, high = LEDGER_SETTINGS[name]
    given = os.environ.get(name)
    if given == 'default':  # how to go back, as an absent variable says nothing
        return None, 'environment'
    if given is not None:
        with suppress(ValueError):
            if low <= int(given) <= high:
                return int(given), 'environment'
        raise ValueError(f'{name} must be an integer between {low} and {high}, or `default`')
    stored = _stored_settings(db).get(name) if db is not None else None
    if type(stored) is list and len(stored) == 2 and (stored[0] is None or type(stored[0]) is int and low <= stored[0] <= high):
        return stored[0], 'ledger_size' if stored[1] == 'ledger_size' else 'ledger'
    return None, 'default'


def max_ledger_bytes(db=None):
    value = ledger_setting(MAX_BYTES, db)[0]
    return DEFAULT_LEDGER_BYTES if value is None else value


def retention_window(db=None):
    value = ledger_setting(RETENTION, db)[0]
    return DEFAULT_RETENTION if value is None else value


def _stored_settings(db):
    row = db.execute('SELECT value FROM ledger_meta WHERE name = ?', (SETTINGS_META,)).fetchone() if _has_table(db, 'ledger_meta') else None
    try:
        data = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        return {}
    return data if type(data) is dict else {}


def _outgrown(db):
    """The limit of a ledger that is too large for the default one while nothing says another: it was filled under a higher limit
    that an earlier version did not store. Room for what it holds and at least a quarter more. None for any other ledger."""
    pages, size = (db.execute(f'PRAGMA {k}').fetchone()[0] for k in ('page_count', 'page_size'))
    need, limit = _budget(pages, size) + pages * size + HEALTH_RESERVE, DEFAULT_LEDGER_BYTES
    if ledger_setting(MAX_BYTES, db)[1] != 'default' or need <= limit + 1024**2:  # a schema upgrade may take a full one a little over
        return None
    while limit < need * 1.25:
        limit *= 2
    return limit


def _settings_to_store(db):
    """The stored settings with those that this process was given."""
    out = _stored_settings(db)
    for name in LEDGER_SETTINGS:
        value, source = ledger_setting(name, db)
        if source == 'environment':
            out[name] = [value, source]
    if study_mode():
        out[STUDY] = [1, 'environment']
    if limit := _outgrown(db):
        out[MAX_BYTES] = [limit, 'ledger_size']
    return out


def setting_errors():
    """What is wrong with the settings without which nothing is recorded: their names and ranges, never their values."""
    out = []
    for name in LEDGER_SETTINGS:
        try:
            ledger_setting(name)
        except ValueError as error:
            out.append(str(error))
    return out


def study_mode(db=None):
    """Opt-in (``TOKENSCOPE_STUDY=1``): no time-based pruning, so a study keeps its data. The size ceiling
    (TOKENSCOPE_MAX_BYTES) still applies: a full ledger refuses new rows (`doctor` warns) rather than grow without
    bound. Off unless the variable is exactly ``1``; the default retention is unchanged. A writer with the variable notes the
    study in the ledger ``db``, and from then on it holds for every process, whatever its own variable says (``end_study``)."""
    return os.environ.get(STUDY) == '1' or db is not None and STUDY in _stored_settings(db)


def end_study(db_path):
    """Forget the study that a ledger notes, so that it deletes calls again. Only for what a person types: see sdk.settle_study."""
    with closing(connect_writer(db_path)) as db, writer_transaction(db):
        set_meta(db, {SETTINGS_META: json.dumps({k: v for k, v in _stored_settings(db).items() if k != STUDY})})


class LedgerFull(sqlite3.DatabaseError):
    """A write was refused by the ledger's disk admission policy."""


STUDY_FULL = f'; it keeps all its calls for a study, so nothing new is recorded until {MAX_BYTES} is higher or the study ends'


def disk_full(db=None):
    return LedgerFull('TokenScope ledger disk budget exhausted' + (STUDY_FULL if study_mode(db) else ''))


def why(error):
    """What is said of a failed write: the class name only, and the fixed text of a full ledger."""
    return f'{type(error).__name__}: {error}' if isinstance(error, LedgerFull) else type(error).__name__


class LedgerTooNew(sqlite3.DatabaseError):
    """The ledger was written by a newer tokenscope (its ``PRAGMA user_version`` is above ours). A subclass of
    ``sqlite3.DatabaseError`` so every writer path that already survives an unwritable ledger survives this too."""


_newer_warned = False


def _refuse_newer(path, version):
    # Once per process: the hook retries on every event, and a warning per call would flood the Hermes log.
    global _newer_warned
    if not _newer_warned:
        _newer_warned = True
        import logging  # slow to import, and every hook imports this module
        logging.getLogger(__name__).warning(
            'TokenScope ledger %s was written by a newer tokenscope (schema %d, this version supports up to '
            '%d) and will not write to it. Upgrade tokenscope.', path, version, LEDGER_SCHEMA_VERSION)
    raise LedgerTooNew(f'ledger schema {version} is newer than supported {LEDGER_SCHEMA_VERSION}')


def ledger_bytes(db_path):
    path = Path(db_path)
    total = 0
    for sibling in path.parent.iterdir():
        if sibling.name == path.name or sibling.name.startswith((path.name + '-', path.name + '.')):
            try:
                total += sibling.stat().st_size
            except FileNotFoundError:
                pass  # SQLite can unlink a sidecar when its last connection closes.
    return total


def admit(db, path, max_bytes, *, reserve=0):
    # With cache spill disabled, no dirty pages have reached the WAL. Budget for
    # every page being dirty, plus checkpoint growth, commit padding and WAL index.
    pages = db.execute('PRAGMA page_count').fetchone()[0]
    page_size = db.execute('PRAGMA page_size').fetchone()[0]
    growth = max(0, pages * page_size - Path(path).stat().st_size)
    if ledger_bytes(path) + growth + _budget(pages, page_size) + reserve > max_bytes:
        raise disk_full(db)


def _budget(pages, page_size):
    """The bytes that writing every page of a ledger once may take beside it."""
    return pages * (page_size + 24) + 96 * 1024 + (pages // 4096) * 32768


@contextmanager
def writer_transaction(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        yield


def _has_table(db, name):
    return db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() is not None


def _ledger_version(db):
    return db.execute('PRAGMA user_version').fetchone()[0]


def _additive_schema_current(db):
    if not _has_table(db, 'cache_fingerprints') or not _has_table(db, 'cache_fingerprints_expiry'):
        return False
    columns = {r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')}
    return all(name in columns for name, _ in FINGERPRINT_ADDED) and _has_table(db, 'request_timing')


WRITER_TIMEOUT = 0.05  # seconds a writer waits for a busy ledger: short, so a hot path never stalls; `ingest` raises it


def _switch_to_wal(db):
    """SQLite does not call the busy handler for a journal-mode change, so two writers opening a brand-new ledger
    at once would fail one of them at once, whatever the timeout. Wait it out here, for the same WRITER_TIMEOUT."""
    deadline = time.monotonic() + WRITER_TIMEOUT
    while True:
        try:
            return db.execute('PRAGMA journal_mode=WAL').fetchone()[0]
        except sqlite3.OperationalError as error:
            if not _busy_error(error) or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


def _close_to_others(path):
    """Only the owner may read a ledger: it says which models were used and when. SQLite gives its sidecars the same mode, but
    those that are there already keep theirs."""
    if os.name == 'posix':
        for name in (path.name, f'{path.name}-wal', f'{path.name}-shm'):
            with suppress(OSError):  # no such sidecar, or a filesystem without modes
                file = path.with_name(name)
                file.chmod(file.stat().st_mode & 0o700)


def connect_writer(db_path, *, max_bytes=None, retention_seconds=None):
    """Open a ledger for writing, create or upgrade it, and store the settings this process was given (``ledger_setting``)."""
    given, max_bytes = max_bytes, max_ledger_bytes() if max_bytes is None else max_bytes
    retention_seconds = retention_window() if retention_seconds is None else retention_seconds
    path = Path(db_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() and ledger_bytes(path) + 256 * 1024 > max_bytes:
        raise disk_full()
    db = sqlite3.connect(path, timeout=WRITER_TIMEOUT, factory=_Connection)
    try:
        # First, before any pragma or write that could touch a ledger from a newer tokenscope.
        if (version := _ledger_version(db)) > LEDGER_SCHEMA_VERSION:
            _refuse_newer(path, version)
        if version < LEDGER_SCHEMA_VERSION:  # new, or of an earlier version; not at every open, so that sharing it on purpose holds
            _close_to_others(path)
        if given is None:
            max_bytes = _outgrown(db) or max_ledger_bytes(db)
        mode = db.execute('PRAGMA journal_mode').fetchone()[0]
        if mode != 'wal':
            if ledger_bytes(path) + 256 * 1024 > max_bytes:
                raise disk_full(db)
            if _switch_to_wal(db) != 'wal':
                raise sqlite3.OperationalError('TokenScope ledger requires WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('PRAGMA cache_spill=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        _upgrade(db, RETENTION_VERSION, retention_seconds, lambda: admit(db, path, max_bytes))
        try:
            # Deliberately not gated by admit(): the table, its index and the added columns take a few pages. Gating
            # them would make a ledger already at its budget fail to open, so housekeeping could never prune it back
            # under budget and every later request row would be lost, with the feature on or off.
            _upgrade(db, LEDGER_SCHEMA_VERSION, retention_seconds)
        except LedgerTooNew:
            raise
        except sqlite3.Error as error:
            if _busy_error(error):
                raise  # another writer: the caller retries the open, as for any busy write
            # A full disk or an I/O error: the transaction rolled back, so the ledger is exactly as it was. Open
            # it without the table, as before it existed: request rows still land, housekeeping skips the table
            # (maintain() checks for it), a fingerprint write fails into its own counters, and the next open
            # tries again.
        if _has_table(db, 'ledger_meta') and _settings_to_store(db) != _stored_settings(db):
            with writer_transaction(db):  # not gated by admit() either: a value of one row
                set_meta(db, {SETTINGS_META: json.dumps(_settings_to_store(db))})
        ensure_request_index(db, path, max_bytes)
        return db
    except BaseException:
        db.close()
        raise


def ensure_request_index(db, path, max_bytes):
    """Build requests_started if it is missing and the disk budget admits it. Fail soft: a busy, full or failing
    ledger is left without it (reads scan, as before it existed) and the next writer open tries again."""
    try:
        if _has_table(db, 'requests_started'):
            return True
        rows = db.execute('SELECT count(*) FROM requests').fetchone()[0]
        with writer_transaction(db):
            admit(db, path, max_bytes, reserve=rows * REQUEST_INDEX_BYTES_PER_ROW)
            db.execute(REQUEST_INDEX)
        return True
    except (sqlite3.Error, OSError):  # LedgerFull is an sqlite3.DatabaseError; admit() stats the file
        return False


def _busy_error(error):
    return (getattr(error, 'sqlite_errorcode', 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _migrate_fingerprints(db):
    db.execute(CACHE_FINGERPRINTS)
    columns = {r[1] for r in db.execute('PRAGMA table_info(cache_fingerprints)')}
    for name, kind in FINGERPRINT_ADDED:
        if name not in columns:
            db.execute(f'ALTER TABLE cache_fingerprints ADD COLUMN {name} {kind}')
    db.execute(FINGERPRINT_INDEX)
    db.execute(REQUEST_TIMING)  # the 0.6 timing table rides the same additive, un-admitted migration


RETENTION_VERSION = 2


def _step_baseline(db, retention_seconds):
    for statement in SCHEMA_V1.strip().split(';')[:-1]:
        db.execute(statement)


def _step_retention(db, retention_seconds):
    for statement in SCHEMA_V2.strip().split(';')[:-1]:
        db.execute(statement)
    # Rows an older ledger already holds have no receipt time: they get one full window from this upgrade.
    db.execute('''INSERT INTO ledger_retention
        SELECT CASE WHEN EXISTS (SELECT 1 FROM requests) THEN ? END''', (time.time() + retention_seconds,))


def _step_fingerprints(db, retention_seconds):
    _migrate_fingerprints(db)  # looked up at call time, so a test can swap it


def _step_split(db, retention_seconds):
    columns = {r[1] for r in db.execute('PRAGMA table_info(requests)')}
    for name in SPLIT_COLUMNS:
        if name not in columns:
            db.execute(f'ALTER TABLE requests ADD COLUMN {name} INTEGER')
    db.execute(LEDGER_META)


def _step_setup(db, retention_seconds):
    if 'setup_id' not in {r[1] for r in db.execute('PRAGMA table_info(requests)')}:
        db.execute('ALTER TABLE requests ADD COLUMN setup_id INTEGER')
    db.execute(SETUPS)


# Ordered and idempotent: each step is safe to run on a ledger that already has its tables. Never edit a released
# step or its DDL constant: add a new numbered step instead, or ledgers upgraded earlier and later will differ.
UPGRADE_STEPS = ((1, _step_baseline), (2, _step_retention), (3, _step_fingerprints), (4, _step_split), (5, _step_setup))


def _inferred_version(db):
    """Where a ledger with no stamp (user_version 0) really stands, judged by what it contains."""
    if not _has_table(db, 'requests'):
        return 0  # empty file: a new ledger
    if not _has_table(db, 'ledger_retention'):
        return 1
    return 3 if _additive_schema_current(db) else 2


def _upgrade(db, target, retention_seconds, after=None):
    """Run the steps above the ledger's version up to ``target`` and stamp it, in one write transaction.

    The version is read again once the write lock is held, so a second process that opened the same ledger meanwhile
    finds it done and runs nothing: no step is applied twice and a crash leaves either all of it or none. An
    unversioned ledger gets only the steps its tables lack. ``after`` runs inside the transaction once a step ran."""
    if _ledger_version(db) >= target:
        return
    with writer_transaction(db):
        have = _ledger_version(db) or _inferred_version(db)
        if have > LEDGER_SCHEMA_VERSION:
            _refuse_newer(db.execute('PRAGMA database_list').fetchone()[2], have)
        pending = [(version, step) for version, step in UPGRADE_STEPS if have < version <= target]
        for _, step in pending:
            step(db, retention_seconds)
        if pending and after is not None:
            after()
        stamp = max(have, target)
        if stamp != _ledger_version(db):
            db.execute(f'PRAGMA user_version = {stamp}')


def sweep_timing(db):
    """Delete timing rows whose request is gone: an earlier release, run after a downgrade, prunes requests without
    knowing this table. An anti-join over the table, so the observer runs it once per connection from housekeeping,
    never on open or per event. Return how many."""
    if not _has_table(db, 'request_timing'):
        return 0
    return db.execute('''DELETE FROM request_timing WHERE NOT EXISTS
        (SELECT 1 FROM requests r WHERE r.event_id = request_timing.event_id)''').rowcount


def insert_fingerprint(db, row):
    db.execute(FINGERPRINT_INSERT, row)


def purge_fingerprints(db, key_id):
    """Delete the rows hashed under ``key_id``; return how many. A ledger without the table has none."""
    if not _has_table(db, 'cache_fingerprints'):
        return 0
    return db.execute('DELETE FROM cache_fingerprints WHERE key_id = ?', (key_id,)).rowcount


class _Connection(sqlite3.Connection):
    has_split = False  # set once the split columns are seen (a column never goes away)


def _has_split(db):
    """Only a positive answer is cached, on a connection from connect_writer: if this open's migration failed the
    columns are absent and the check repeats, so a failed migration is never mistaken for a present column."""
    if getattr(db, 'has_split', False):
        return True
    found = {r[1] for r in db.execute('PRAGMA table_info(requests)')} >= set(SPLIT_COLUMNS)
    if found and isinstance(db, _Connection):
        db.has_split = True
    return found


def insert(db, row, retention_seconds, retain_until=None):
    """Store a row once; False when it was there. It is kept for `retention_seconds` from now, or until `retain_until`."""
    columns, values = REQUEST_COLUMNS, tuple(row)
    split = getattr(row, 'split', None)
    if split is not None and _has_split(db):  # absent only if this open's migration failed: the split is then dropped
        columns, values = columns + SPLIT_COLUMNS, values + tuple(split)
    sql = (f"INSERT INTO requests ({', '.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
           'ON CONFLICT(event_id) DO NOTHING')
    if not db.execute(sql, values).rowcount:
        return False
    db.execute('INSERT INTO request_receipts VALUES (?, ?)', (row[0], time.time() + retention_seconds if retain_until is None else retain_until))
    timing = getattr(row, 'timing', None)
    if timing is not None and _has_table(db, 'request_timing'):  # absent only if this open's migration failed
        db.execute('INSERT OR REPLACE INTO request_timing VALUES (?, ?, ?)', (row[0], *timing))
    return True


def insert_setup(db, row):
    """Keep the setup of a recorded call; True when it was not known before. A stored one is never changed."""
    if row.setup is None or not _has_table(db, 'setups'):  # absent only if this open's migration failed
        return False
    if db.execute('SELECT 1 FROM requests WHERE event_id = ? AND setup_id IS NULL', (row[0],)).fetchone() is None:
        return False
    db.execute('INSERT INTO setups (setup, calls) VALUES (?, 1) ON CONFLICT (setup) DO UPDATE SET calls = calls + 1', (row.setup,))
    db.execute('UPDATE requests SET setup_id = (SELECT id FROM setups WHERE setup = ?) WHERE event_id = ?', (row.setup, row[0]))
    return True


def add_health(db, counts):
    db.executemany('''INSERT INTO observer_health VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET count = count + excluded.count''', counts.items())


def taskkill_tree(pid):
    """Windows: force-kill ``pid`` and its descendants. Runs System32's taskkill by absolute path: a bare name is
    searched in the current directory first, where a repository could plant its own taskkill.exe."""
    import subprocess  # local: core loads in every Hermes process; this runs only after a probe timed out

    exe = os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'taskkill.exe')
    subprocess.run([exe, '/T', '/F', '/PID', str(pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=False, timeout=10)


ERROR_TEXT_MAX = 200
_PATH = re.compile('|'.join((
    r"""(['"])(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|\.{0,2}[\\/]|[\w.-]+[\\/])[^'"]*\1""",  # quoted: to the closing quote, spaces and all
    r"""[A-Za-z]:[\\/][^\s'"]*""",  # drive path
    r"""\\\\[^\s'"]+""",  # UNC \\host\share\...
    r"""~[\\/][^\s'"]*""",  # home-relative
    r"""(?<![\w:])\.{0,2}[\\/][^\s'"]+""",  # rooted or ./ ../ POSIX path
    # relative path with a separator: profiles\alice\x, or a/b/c (a lone a/b, as in "disk I/O", is prose)
    r"""(?<![\w.-])[\w.-]+(?:\\|(?:/[^\s'"/]+){2})[^\s'"]*""",
)))


def error_text(error):
    """``ClassName: message`` for the ledger meta table: paths (they carry user names) replaced first, then one line,
    at most ERROR_TEXT_MAX characters (so a cut can never leave half a path). SQLite and OS error messages hold no
    secrets; request data never reaches them."""
    return f"{type(error).__name__}: {' '.join(_PATH.sub('<path>', str(error)).split())}"[:ERROR_TEXT_MAX]


def set_meta(db, items):
    """Store ``{name: value}`` in ledger_meta (skipped on a ledger whose v4 migration did not land)."""
    if items and _has_table(db, 'ledger_meta'):
        db.executemany('INSERT INTO ledger_meta VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value',
                       items.items())


# Expired rows pruned per housekeeping pass, so one pass holds the write lock only briefly.
PRUNE_BATCH = 32


DELETED = 'deleted_until'  # the ledger_meta entry, JSON [latest start time of a deleted call, how many were deleted by then]


def deleted_until(db):
    """(the time up to which calls were deleted from this ledger, whether every deletion was noted); None when none was. Calls do not
    expire in the order they began: how long one is kept was decided when it was recorded. So older ones may still be stored,
    but only from this time on is the record whole. Releases before the note count what they delete and no more. What they
    took is then judged by the call that expires next: one kept as long as that was deleted only if it began before it, and
    longer ago than it is kept."""
    if not _has_table(db, 'observer_health'):
        return None
    row = db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone()
    if not row or not row[0]:
        return None
    until, counted = 0.0, None
    noted = db.execute('SELECT value FROM ledger_meta WHERE name = ?', (DELETED,)).fetchone() if _has_table(db, 'ledger_meta') else None
    try:
        until, counted = json.loads(noted[0]) if noted else (until, counted)
        until = float(until)
    except (TypeError, ValueError):
        until, counted = 0.0, None
    if counted == row[0]:
        return until, True
    soon = db.execute(f'''SELECT min(r.started_at, ? - (a.retain_until - r.started_at)) FROM request_receipts a JOIN requests r USING (event_id)
        WHERE {dated()} ORDER BY a.retain_until LIMIT 1''', (time.time(),)).fetchone() if _has_table(db, 'request_receipts') else None
    return max(until, soon[0] if soon else 0.0), False


# Which sessions lost calls, beside the requests like REQUEST_TIMING, so no schema step. The session is a hash, '' the calls that
# named none (not the auxiliary ones, which routinely do not); how: bits, 1 recorded as they were made, 2 read from a transcript.
DELETED_SESSIONS = '''CREATE TABLE IF NOT EXISTS deleted_sessions (
    session TEXT PRIMARY KEY, first_at REAL NOT NULL, last_at REAL NOT NULL, how INTEGER NOT NULL
) WITHOUT ROWID'''
TASK = 'task\0'  # before the id of a task that a deleted call was bound to; it is noted like a session
MAX_DELETED_SESSIONS = 50_000  # about 3 MB; above it the oldest go, and count as deleted without a note
NOTE_SHARE = 1024  # in a ledger that is nearly full, one for so many bytes of its limit: calls come before notes
NOTED = 'deleted_sessions'  # the ledger_meta entry, JSON [the time up to which calls went without a note, how many were deleted by then]


def digest(text, chars=16):
    """How a session id is stored outside its calls: enough to recognise it, not the id itself."""
    return hashlib.sha256(str(text).encode('utf-8', 'surrogatepass')).hexdigest()[:chars]


def _meta_json(db, name):
    row = db.execute('SELECT value FROM ledger_meta WHERE name = ?', (name,)).fetchone() if _has_table(db, 'ledger_meta') else None
    try:
        return json.loads(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def _deleted_count(db):
    row = db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone() if _has_table(db, 'observer_health') else None
    return row[0] if row else 0


def _not_noted(db):
    """The time up to which calls may be missing from this ledger without an entry in deleted_sessions: an earlier version
    deleted them, or did not store them because they were too old (`from` of sdk.file_meta). 0 when there are none."""
    count = _deleted_count(db)
    try:
        until, then = _meta_json(db, NOTED)
        until = float(until)
    except (TypeError, ValueError):
        files = _meta_json(db, 'files')
        until, then = files.get('from') if type(files) is dict else 0, 0
        until = float(until) if type(until) in (int, float) else 0.0
    return until if then == count else max(until, (deleted_until(db) or (0.0,))[0])


def note_deleted(db, calls, pruned=0):
    """Remember which sessions lost ``calls``: [(session id or None, start time, read from a transcript)]. Noting a call again
    changes nothing. ``pruned``: how many calls the caller is about to count as deleted (call this before it does)."""
    until, seen = _not_noted(db), {}
    for sid, at, transcript in calls:
        lo, hi, how = seen.get(sid, (at, at, 0))
        seen[sid] = min(lo, at), max(hi, at), how | (2 if transcript else 1)
    if seen:
        db.execute(DELETED_SESSIONS)
        db.executemany('''INSERT INTO deleted_sessions VALUES (?, ?, ?, ?) ON CONFLICT (session) DO UPDATE SET
            first_at = min(first_at, excluded.first_at), last_at = max(last_at, excluded.last_at), how = how | excluded.how''',
                       [(digest(sid) if sid else '', *x) for sid, x in seen.items()])
    set_meta(db, {NOTED: json.dumps([until, _deleted_count(db) + pruned])})


def bound_notes(db, max_bytes, share=NOTE_SHARE):
    """Drop the oldest entries of deleted_sessions above what a ledger with this byte limit has room for. Call it after the calls went."""
    if not _has_table(db, 'deleted_sessions'):
        return
    pages, free, size = (db.execute(f'PRAGMA {k}').fetchone()[0] for k in ('page_count', 'freelist_count', 'page_size'))
    used = pages - free
    full = _budget(used, size) + used * size + 2 * HEALTH_RESERVE > 0.9 * max_bytes  # as admit; twice, for the WAL index
    most = min(MAX_DELETED_SESSIONS, max_bytes // share) if full else MAX_DELETED_SESSIONS
    more = db.execute('SELECT count(*) FROM deleted_sessions').fetchone()[0] - most
    if more <= 0:
        return
    old = db.execute("SELECT session, last_at FROM deleted_sessions WHERE session <> '' ORDER BY last_at LIMIT ?",
                     (more + most // 50,)).fetchall()  # some at a time: finding the oldest sorts them all
    if old:
        db.executemany('DELETE FROM deleted_sessions WHERE session = ?', [(o[0],) for o in old])
        set_meta(db, {NOTED: json.dumps([max(_not_noted(db), old[-1][1]), _deleted_count(db)])})


def deleted_sessions(db):
    """({session hash, '' for calls that named none: (first, last start time of its deleted calls, how)}, the time up to which other
    calls may be missing without such an entry, 0 for none): see note_deleted."""
    noted = {r[0]: tuple(r[1:]) for r in db.execute('SELECT session, first_at, last_at, how FROM deleted_sessions')} \
        if _has_table(db, 'deleted_sessions') else {}
    return noted, _not_noted(db)


def prune(db, ids, max_bytes=DEFAULT_LEDGER_BYTES, share=NOTE_SHARE):
    """Delete the rows of these ``(event_id,)`` with all that belongs to them, count them and note how late they began and of
    which sessions they were. ``max_bytes``: the limit of the ledger, ``share``: see NOTE_SHARE."""
    before = deleted_until(db)
    found = (db.execute(f'''SELECT session_id, started_at, event_id, kind, (SELECT b.hermes_task_id FROM task_bindings b
        WHERE b.hermes_task_id = requests.hermes_task_id) FROM requests WHERE event_id = ? AND {dated()}''', i).fetchone() for i in ids)
    calls = [r for r in found if r]
    until = max((r[1] for r in calls), default=0.0)
    named = [(r[0], *r) for r in calls if r[0] or r[3] != 'auxiliary'] + [(TASK + r[4], *r) for r in calls if r[4]]
    note_deleted(db, [(name, r[1], from_transcript(r[2])) for name, *r in named], len(ids))
    if _has_table(db, 'setups'):
        db.executemany('UPDATE setups SET calls = calls - 1 WHERE id = (SELECT setup_id FROM requests WHERE event_id = ?)', ids)
        db.execute('DELETE FROM setups WHERE calls < 1')
    db.executemany('DELETE FROM requests WHERE event_id = ?', ids)
    db.executemany('DELETE FROM request_receipts WHERE event_id = ?', ids)
    if _has_table(db, 'request_timing'):
        db.executemany('DELETE FROM request_timing WHERE event_id = ?', ids)
    add_health(db, {'pruned': len(ids)})
    count = db.execute("SELECT count FROM observer_health WHERE name = 'pruned'").fetchone()[0]
    set_meta(db, {DELETED: json.dumps([max(until, before[0] if before else 0.0), count])})
    bound_notes(db, max_bytes, share)


def maintain(db, path, max_bytes):
    """Checkpoint and prune one bounded batch of expired rows.

    Return True when more housekeeping is due soon: rows were pruned (more may have expired), or a
    reader kept the checkpoint from truncating a WAL large enough to matter to the disk budget (over an
    eighth of it). A small pinned WAL is left to the idle cadence, so a long-lived reader cannot keep
    the observer taking the write lock every second.
    """
    def wal_pressing(result):
        # The disk budget counts the WAL file, which a partial checkpoint does not shrink, so measure the
        # file rather than the frames in the current log.
        if not result[0]:
            return False
        try:
            return os.path.getsize(f'{path}-wal') > max_bytes // 8
        except OSError:
            return False

    blocked = wal_pressing(db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone())
    now = time.time()
    with writer_transaction(db):
        ids = [] if study_mode(db) else db.execute('''SELECT event_id FROM request_receipts WHERE retain_until < ?
                            ORDER BY retain_until LIMIT ?''', (now, PRUNE_BATCH)).fetchall()
        # A ledger whose retention row is missing (written by an older `tokenscope demo`) has no legacy deadline.
        row = db.execute('SELECT legacy_retain_until FROM ledger_retention').fetchone()
        legacy = row[0] if row else None
        if not ids and legacy is not None and legacy < now and not study_mode(db):
            ids = db.execute('''SELECT r.event_id FROM requests r WHERE NOT EXISTS
                (SELECT 1 FROM request_receipts a WHERE a.event_id = r.event_id) LIMIT ?''', (PRUNE_BATCH,)).fetchall()
            if not ids:
                db.execute('UPDATE ledger_retention SET legacy_retain_until = NULL')
                admit(db, path, max_bytes)
        stale = 0
        if _has_table(db, 'cache_fingerprints'):  # always true after connect_writer; cheap insurance
            stale = db.execute('''DELETE FROM cache_fingerprints WHERE rowid IN
                (SELECT rowid FROM cache_fingerprints WHERE retain_until < ? LIMIT 64)''', (now,)).rowcount
        if ids:
            prune(db, ids, max_bytes)
            admit(db, path, max_bytes)
    if ids:
        blocked = wal_pressing(db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone())
    return bool(ids or blocked or stale > 0)


def record(db_path, hook, payload):
    """Synchronously insert one Hermes completion (mainly for import/tests)."""
    row = project(hook, payload)
    path = Path(db_path).resolve()
    with closing(connect_writer(path)) as db, writer_transaction(db):
        saved = insert(db, row, retention_window(db))
        if saved:
            admit(db, path, max_ledger_bytes(db), reserve=HEALTH_RESERVE)
        return saved


RESERVED_TASKS = ('hermes:', 'turn:', 'session:')  # the names ATTRIBUTED gives to calls that nobody bound


def task_name(value):
    """``identifier`` for a task that a person or program names: not one of the names of unbound calls."""
    return value if identifier(value) and not value.startswith(RESERVED_TASKS) else None


def bind_task(db_path, hermes_task_id, task_id):
    """Explicitly attribute past and future requests under a Hermes task ID."""
    if identifier(hermes_task_id) is None or task_name(task_id) is None:
        raise ValueError('invalid task identifier')
    path = Path(db_path).resolve()
    with closing(connect_writer(path)) as db, writer_transaction(db):
        db.execute('''INSERT INTO task_bindings VALUES (?, ?)
                      ON CONFLICT(hermes_task_id) DO UPDATE SET task_id = excluded.task_id''',
                   (hermes_task_id, task_id))
        admit(db, path, max_ledger_bytes(db), reserve=HEALTH_RESERVE)


# A usable start time, as `_timestamp` accepts it: a number in range. SQLite orders text and blobs after every number, so
# the upper bound leaves them out too.
DATED = 'started_at >= 0 AND started_at < 100000000000'


def dated(column='started_at'):
    """SQL for the calls a report can place in time: DATED, and not later than now. A call from a clock that was ahead began at
    an unknown time; counted as dated, it would be the newest use of every period. `undated` is every other row. Both can
    use the started_at index. The unary + leaves the lower end of the search to a report's own `started_at >= ?`: given two,
    SQLite takes the first, and a report on one day would walk the whole index."""
    return f'+{column} >= 0 AND {column} <= {time.time()!r}'


def undated():
    return f'started_at IS NULL OR started_at < 0 OR started_at > {time.time()!r}'


def read_only(path):
    """The SQLite address that opens an absolute path for reading only. ``Path.as_uri`` loads an HTTP client on Python 3.14,
    a sixth of the time a status line takes."""
    from urllib.parse import quote  # here: what opens no ledger, such as a hook, does not wait for it

    return ('file://' + quote(os.fsencode(path)) if os.name == 'posix' else path.as_uri()) + '?mode=ro'


@contextmanager
def reader(db_path):
    path = Path(db_path).resolve()
    if not path.exists():
        yield None
        return
    with closing(sqlite3.connect(read_only(path), uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        yield db


def _measurement_health(db, state='not_initialized'):
    """Evidence from retained request rows, not a claim of agent liveness or account coverage."""
    out = {'ledger': state, 'scope': 'retained_observed_request_rows',
           'observed_rows': None, 'counter_coverage': None, 'contradictory_cache_rows': None,
           'observer_counters': {'dropped': None, 'duplicates': None},
           'active_agents': None, 'last_successful_ingestion_at': None,
           'efficiency_conclusion': 'not_established'}
    if db is None:
        return out
    if db.execute('PRAGMA user_version').fetchone()[0] > LEDGER_SCHEMA_VERSION:
        out['ledger'] = 'unsupported_schema'
        return out
    observed = db.execute(f"""SELECT count(*), {', '.join(f'count({key})' for key in TOKEN_FIELDS)},
        count(CASE WHEN input_tokens IS NOT NULL AND
            coalesce(cached_input_tokens, 0) + coalesce(cache_write_tokens, 0) > input_tokens THEN 1 END)
        FROM requests""").fetchone()
    count = observed[0]
    out.update(ledger='readable', observed_rows=count,
               counter_coverage={key: {'reported': n, 'missing': count - n}
                                 for key, n in zip(TOKEN_FIELDS, observed[1:-1])},
               contradictory_cache_rows=observed[-1])
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='observer_health'").fetchone():
        out['observer_counters'].update(dict(db.execute(
            "SELECT name, count FROM observer_health WHERE name IN ('dropped', 'duplicates')")))
    # set by the observer and the SDK writer when a write is accepted; absent in older ledgers: unknown
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='ledger_meta'").fetchone():
        row = db.execute("SELECT value FROM ledger_meta WHERE name='last_ingest_at'").fetchone()
        try:
            out['last_successful_ingestion_at'] = _timestamp(float(row[0])) if row else None
        except (TypeError, ValueError):
            pass
    return out


def measurement_health(db_path):
    """Read retained-ledger measurement evidence without changing the ledger, even when unavailable."""
    try:
        with reader(db_path) as db:
            return _measurement_health(db)
    except (OSError, sqlite3.Error):
        return _measurement_health(None, 'unavailable')


ATTRIBUTED = '''
WITH attributed AS (
    SELECT r.*, CASE WHEN b.task_id IS NOT NULL THEN 'explicit'
                     WHEN coalesce(r.hermes_task_id, r.turn_id, r.session_id) IS NOT NULL THEN 'inferred'
                     ELSE 'unallocated' END AS attribution,
           CASE WHEN b.task_id IS NOT NULL THEN b.task_id
                WHEN r.hermes_task_id IS NOT NULL THEN 'hermes:' || r.hermes_task_id
                WHEN r.turn_id IS NOT NULL THEN 'turn:' || r.turn_id
                WHEN r.session_id IS NOT NULL THEN 'session:' || r.session_id END AS task_id
    FROM requests r LEFT JOIN task_bindings b ON r.hermes_task_id = b.hermes_task_id
)
'''
USAGE_PRESENT = ' OR '.join(f'{field} IS NOT NULL' for field in TOKEN_FIELDS)
TOTALS = ', '.join(['count(*) AS requests', *(f'sum({k}) AS {k}' for k in TOKEN_FIELDS),
                    *(f'count({k}) AS {k}_reported' for k in TOKEN_FIELDS),
                    f'count(CASE WHEN {USAGE_PRESENT} THEN 1 END) AS with_usage',
                    'count(CASE WHEN outcome = \'failed\' THEN 1 END) AS failed',
                    'count(CASE WHEN kind = \'auxiliary\' THEN 1 END) AS auxiliary',
                    'count(CASE WHEN outcome = \'stream_handoff\' THEN 1 END) AS stream_handoffs'])


def _with_field_coverage(row):
    data = dict(row)
    data['field_coverage'] = {key: data.pop(f'{key}_reported') for key in TOKEN_FIELDS}
    return data


def summary(db_path):
    """Return observed totals, attributed task totals and partial-coverage diagnostics."""
    with reader(db_path) as db:
        if db is None:
            totals = {**dict.fromkeys(('requests', *COVERAGE_FIELDS), 0), **dict.fromkeys(TOKEN_FIELDS),
                      'field_coverage': dict.fromkeys(TOKEN_FIELDS, 0)}
            tasks = []
        else:
            totals = _with_field_coverage(db.execute(f'SELECT {TOTALS} FROM requests').fetchone())
            tasks = [_with_field_coverage(row) for row in db.execute(ATTRIBUTED + f'''
                SELECT task_id, attribution, {TOTALS} FROM attributed
                GROUP BY attribution, task_id ORDER BY attribution, task_id''')]
    coverage = {key: totals.pop(key) for key in COVERAGE_FIELDS}
    coverage['without_usage'] = totals['requests'] - coverage['with_usage']
    coverage['scope'] = 'observed_hermes_request_events'
    coverage['account_complete'] = False
    coverage['attribution'] = dict.fromkeys(('explicit', 'inferred', 'unallocated'), 0)
    for task in tasks:
        coverage['attribution'][task['attribution']] += task['requests']
    return {**totals, 'tasks': tasks, 'coverage': coverage,
            'account': dict.fromkeys(('identity', 'plan', 'quota_remaining', 'actual_cost'))}


def inspect_task(db_path, task_id):
    """Read metadata for a task (None selects the unallocated bucket)."""
    with reader(db_path) as db:
        return [] if db is None else [dict(row) for row in db.execute(ATTRIBUTED + '''
            SELECT * FROM attributed WHERE task_id IS ? ORDER BY started_at, ended_at, event_id''', (task_id,))]
