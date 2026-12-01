# Observe-only ledger pilot

TokenScope writes projected Hermes request metadata to `tokenscope/ledger.sqlite3` under the active Hermes home. It neither changes requests nor makes provider calls. Totals include only retained, successfully observed events; they are not billing records or lifetime totals.

## Per-profile settings

Export these variables in the environment that starts the **isolated pilot profile**. Restart its processes to change settings. No Hermes config write is required. Use the same disk limit in every process sharing a ledger; do not share the ledger between profiles. An invalid value disables that observer and logs the setting name without its value.

| Variable | Default | Accepted range |
| --- | ---: | ---: |
| `TOKENSCOPE_QUEUE_CAPACITY` | 512 pending rows per observer | 1–8,192 |
| `TOKENSCOPE_MAX_BYTES` | 67,108,864 bytes (64 MiB) | 262,144–1,099,511,627,776 bytes |
| `TOKENSCOPE_RETENTION_SECONDS` | 604,800 (7 days) | 1–315,360,000 seconds |
| `TOKENSCOPE_WRITE_RETRIES` | 3 retries per item | 0–5 |

The callback projects metadata and uses a nonblocking enqueue; it never waits for SQLite or maintenance. Queue overflow drops the incoming row. On the worker, only SQLite busy/locked errors get retry attempts (50 ms SQLite timeout, 25/50/100 ms backoff, capped at 100 ms). Other writes fail without automatic replay; real I/O or sync latency is not bounded by that lock timeout. Clean shutdown gives the worker three seconds to drain by default. A timed-out or killed process may lose queued/in-flight metadata and unflushed counters; committed transactions remain in SQLite. There is no disk spool and no automatic crash replay. After an abrupt exit, restart the writer before reading health; a read-only connection on Windows can temporarily fail to open the stale WAL/SHM state.

## Disk and replay guarantees

- New events, migrations, and explicit task bindings pass admission under `BEGIN IMMEDIATE`. SQLite stays in WAL mode with full synchronous commits. Reports keep their normal read snapshot while another connection writes or prunes. The worker attempts checkpoints and bounded expiry batches roughly once a second and on clean shutdown. Long readers can block WAL truncation; close the reader rather than remove SQLite sidecars.
- Admission uses the apparent size of the database, WAL, SHM, rollback journal and sibling files prefixed by the ledger basename followed by `-` or `.`. It also reserves space conservatively for transaction WAL frames, later database growth, and health-only writes. Drops can start well before the nominal cap. This is not a filesystem quota: existing or externally enlarged files, filesystem allocation, backups outside the filename convention, and other programs writing directly to the ledger are outside the guarantee. A pre-existing ledger above the cap may need a larger pilot budget before an upgrade or maintenance can proceed. Never delete WAL or SHM manually; use a SQLite-aware backup or stop all pilot processes before moving the ledger.
- An event remains deduplicated through its promised retention window, measured from the writer's receipt time, not a provider or payload timestamp. Old schema rows get a full window from successful migration. A replay neither renews nor shortens the window; changing the setting affects new receipts only. Rows may persist beyond expiry while maintenance catches up. **Once pruned, an older event is outside the supported replay window and can count as new if submitted again.** Do not backfill expired history into the pilot ledger. Pruning records and their identities together increments `pruned`; it does not remove task bindings and is not secure erasure. SQLite reuses freed pages but does not shrink the main file automatically. Disk pressure never evicts an event early.

## Reading health

Use `python -m tokenscope.cli --db /path/to/pilot/tokenscope/ledger.sqlite3 status` against the isolated ledger. Persisted counters accumulate across process starts. `dropped` includes queue overflow and failed admissions/writes; `disk_dropped`, `retry_exhausted`, and `permanent` are its storage-related subsets. `retried` is the number of extra attempts, not failed rows; `duplicates` counts suppressed replays. `invalid` counts rejected projections separately. `write_errors` includes non-budget storage failures; `maintenance_errors` counts failed maintenance operations; `pruned` counts expired requests removed. Counters with no recorded events may be absent. If SQLite stays unwritable, the worker logs a warning but cannot persist the counters until storage recovers. Zero persisted drops is not proof of complete capture or observer liveness.

## Named-profile selection and rollback evidence

On installed Hermes `caafe5389a`, `tests/test_named_profile_pilot.py` runs the real CLI startup selector (`-p` and `profile use`) before the TokenScope reporting CLI, guarded workload, or authenticated dashboard app starts. It uses two named fixture profiles under one disposable root; it does not export either profile's home as the launch selector. The CLI and two concurrent dashboards read 2 rows for `pilot-alpha` and 4 for `pilot-beta`. Switching the sticky profile changes the next CLI and dashboard launch to beta; running dashboards stay on their original ledgers. Wrong dashboard tokens return 401. Invalid and stale selectors return errors, issue no provider requests, leave both fixture ledgers unchanged, and do not create a default ledger.

**Shared-dashboard backend switching passed; full rollback remains open.** The dashboard apps run under loopback uvicorn with lifespan off, not through the managed server launcher. With a guarded subprocess for the real Hermes plugin-host protocol, an authenticated alpha→beta request returned HTTP 200 and beta's 4 rows; beta→alpha returned alpha's 2. This verifies the host's secondary-profile API routing, not a separate browser-selector or managed-launcher test.

The documented `plugins disable tokenscope` invokes package-manager admission. On this Windows install, PM attempted to acquire a tool-store lock outside the disposable root while provisioning its runtime. The guard refused the write and the profile config stayed byte-identical. The check also reproduced the refusal against a scratch checkout of the same host revision. After stopping fixture processes, removing only alpha's plugin directory (including the dashboard drop-in), and restarting, neither observer hooks nor the dashboard extension loaded. The replay returned the same two `fixture-ok` outputs and sent two requests; alpha's ledger stayed at 2 rows and passed `doctor`; beta stayed at 4. A fully self-contained offline Hermes installation with a pre-provisioned PM runtime is still needed to verify the supported disable transaction; do not relax the guard on the production installation to clear this gate.

With `TOKENSCOPE_HERMES_SOURCE` and `TOKENSCOPE_HERMES_PYTHON` set as in [core verification](core.md#verification-and-evidence), run `python -m pytest -q -s tests/test_named_profile_pilot.py`. The test uses fixture configuration only and denies model network access beyond the synthetic loopback server.

## Proposed single-writer storage envelope

`python -m pytest -q -s tests/test_pilot_storage.py` uses one observer, a 512-row queue, a 64 MiB admission budget, seven-day retention, and four bursts of 60 requests on each of eight virtual days. Filesystem operations, SQLite transactions, observer drains, and a concurrent read snapshot are real; only receipt days are accelerated. This is a proposed pilot limit, not observed subscription traffic.

The Windows run submitted 1,920 unique requests and eight replays. It retained 1,680 rows after pruning 240, suppressed all eight replays, and recorded no drops or write/maintenance errors. The largest **sampled** ledger-plus-sidecars size was 7,032,504 bytes. This covers the stated single-writer envelope with bounded bursts; it does not certify longer reader stalls, multiwriter workloads, actual disk-full behaviour, or power loss.

No production profile, provider reconciliation, disk-full or power-loss testing, or deployment approval is implied by the offline pilot tests.
