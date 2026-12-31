# Recording usage from any agent (`tokenscope.sdk`)

Hermes calls are recorded by the observer. Any other agent or script can record the same metadata with the SDK or `tokenscope record`; every existing report then sees it. Stdlib only, offline, no prompt or response text.

## Event: `tokenscope.usage.v1`

One JSON object per LLM call. Unknown keys are rejected. A missing field is stored as NULL, never 0.

| Field | Required | Meaning |
|---|---|---|
| `agent` | yes | Your agent's name, `[a-z0-9][a-z0-9_-]{0,63}` |
| `event_id` | yes | Identifier unique per call; recording it twice counts it once |
| `outcome` | yes | `success` or `failure` |
| `started_at` | yes | Epoch seconds |
| `schema` | no | If present, must be `tokenscope.usage.v1` |
| `ended_at`, `first_chunk_at` | no | Epoch seconds; `started_at <= first_chunk_at <= ended_at` |
| `kind` | no | `main` (default) or `auxiliary` |
| `provider`, `model`, `api_mode`, `session_id`, `turn_id` | no | Identifiers (letters, digits, `_.:/@+-`, max 256, no spaces, no URLs). `model` may also end in one variant suffix such as `[1m]` |
| `request_id` | no | Defaults to `event_id` |
| `task_id` | no | The [task](#tasks) this call belongs to: an identifier that does not start with `hermes:`, `turn:` or `session:`. Versions before this field existed reject the event |
| `retry_count`, `status_code` | no | Integer; `status_code` 100-599 and only with `failure` |
| `error_type` | no | Identifier, only with `failure` |
| `input_tokens` | no | **TOTAL prompt tokens, including cache reads and cache writes.** Not the uncached remainder |
| `output_tokens` | no | Output tokens, including reasoning |
| `cached_input_tokens` | no | Part of `input_tokens` read from cache |
| `cache_write_tokens` | no | Part of `input_tokens` written to cache |
| `reasoning_tokens` | no | Part of `output_tokens` |
| `cache_write_5m_tokens`, `cache_write_1h_tokens` | no | The cache-write TTL split (a 1h write costs more than a 5m one). Omit both when unknown: NULL is stored, never 0. They are given together, with `cache_write_tokens`, and add up to it |
| `finish_reason` | no | Identifier; `kind` main only, as is `first_chunk_at` |
| `config_version` | no | Your own name for the configuration this call ran with, such as a commit id. [History](#history) uses it |
| `agent_version`, `effort`, `permission_mode`, `sandbox`, `mode`, `cache_ttl`, `instructions` | no | Other parts of the setup, in your own words. Identifiers of at most 64 characters: send a hash of instructions, not the text |
| `mcp_servers`, `context_window` | no | Integers: how many MCP servers were there, and the size of the context window |
| `project` | no | Identifier of the project the session worked on. Reports [show it](projects.md#when-the-source-names-the-project). Without it neither `history` nor `experiment report` can tell whether the work was the same |

The last four rows are new: versions before them reject an event that has them.

Providers that report uncached input separately (for example Anthropic's `input_tokens`) must send `uncached + cache_read + cache_write` as `input_tokens`. Inconsistent values (cache tokens above the total, `ended_at` before `started_at`, ...) are rejected, never fixed up. Integers are 0 to 2147483647.

## Storage

`<home>/tokenscope/agents/<agent>/tokenscope/ledger.sqlite3`, with `<home>` as for the other commands (`--home`, `TOKENSCOPE_HOME`, `HERMES_HOME` root, default Hermes home). An agent directory is shaped like a profile directory, and the `requests` table is the same one the observer writes (stream timing goes in `request_timing`). Reports show agents as `agent:<name>` (a colon cannot occur in a Hermes profile name) in summary, report, export, check, outcomes, latency and the other usage commands. Hermes-specific views (the context alert, handoff, cachebust, state.db joins) leave them out. The context status names an SDK agent without a size: events do not say which context a call belongs to. An empty `<agent dir>/tokenscope/exclude` file leaves an agent out of reports, as for profiles. `--profile agent:NAME` selects one.

Events you record are kept as in Hermes ledgers (`TOKENSCOPE_RETENTION_SECONDS`, default 7 days from receipt): each write prunes one bounded batch of expired rows from that agent's ledger, so an agent that stops recording keeps its last rows until it writes again. The ledger size cap (`TOKENSCOPE_MAX_BYTES`, default 64 MiB) applies, and a write beyond it fails rather than dropping data. Writes commit agent by agent: when one agent's ledger fails, agents written before it keep their rows; rerunning the same input is safe (idempotent). Agent names are Hermes-style ids (`[a-z0-9][a-z0-9_-]{0,63}`) and Windows device names (`con`, `nul`, `com1`, ...) are refused; a directory under `tokenscope/agents/` with any other name is ignored by reports.

### Calls read from an agent's own files

`ingest claude-code`, `ingest codex` and `ingest opencode` read files that can be read again. What they store follows from those files and the clock, not from how often they ran:

- A call is kept for 90 days, the longest range the dashboard offers, counted **from the call**, not from the ingest. Whole UTC days are kept, so calls expire once a day. An older call is not stored at any run; `skipped.older_than_kept` counts it.
- `--since` leaves older calls out. The ledger notes which sessions they belong to, so a task that lost its start this way does not look cheap ([outcomes](outcomes.md)); an ingest that stores the calls removes the note.
- A stored call stays for its 90 days even if the agent deletes its file earlier.
- `TOKENSCOPE_RETENTION_SECONDS`, when set, replaces the 90 days, exactly. A longer time brings back the calls the files still hold, a shorter one deletes at the next ingest. The ledger [stores the value](everyday-use.md#retention-and-limits), so an ingest without the variable, such as a plugin's, keeps to it.
- `TOKENSCOPE_STUDY=1` deletes nothing. The ledger notes it, so plugins and automatic updates keep to it until you [end the study](everyday-use.md#study-mode).
- A ledger that 0.10.0 filled under a longer time does not say so, but the receipts of its calls do. Those calls stay until then, unless you set a time.
- The first full ingest passes calls of up to 400 days through the ledger to the [daily history](history.md). Calls are always added to the history before they are deleted.
- **At the byte limit the newest calls stay.** The oldest eighth is deleted, nothing older is stored from then on, and every ingest and every report whose window reaches further back says so. A lower limit does the same at the next ingest with new calls. A higher `TOKENSCOPE_MAX_BYTES` brings the calls back. The limit is stored in the ledger as well. In study mode the ingest fails instead and says why.

A call takes about 0.4 KB, and SQLite's write-ahead log is reserved for, so the default 64 MiB holds about 75,000 to 80,000 calls: 90 days at up to 800 calls a day, or about 38 days at 2,000 (measured on synthetic data). `TOKENSCOPE_MAX_BYTES=201326592` (192 MiB) is enough for 90 days at 2,000 a day.

A call that the OTLP receiver recorded first stays as long as its transcript's call would. Other OTLP and SDK events keep the 7 days.

## Idempotency

`event_id` is the ledger key: re-recording an event is a no-op (`record` returns False, the CLI counts it under `duplicates`). Use a stable id per call (a provider request id or a UUID) so a retried upload does not double count.

If the same agent is also recorded by `ingest claude-code` or `ingest otlp`, send the provider's request id as `request_id`: an answered request that two sources report under one agent name is then counted once, and the first record stays. Among SDK events only `event_id` decides, because a logical request may have several attempts.

## Privacy

Only identifiers, numbers and timestamps are stored. Strings that are not identifiers (spaces, URLs, over 256 characters) and unknown keys are rejected, and a rejection message never repeats the value. The setup fields and `project` are stored as sent, and reports on this machine show the project; `share` and `export` do not. There are no fields for prompts, responses, account ids or money (weighted units are a proxy, not cost). Validation is by shape, not meaning: an identifier may contain `@`, `:` and `/`, so an email or a key-shaped string sent in `session_id` or `model` would be stored as given, as would one in a setup field. Send opaque ids there, never an email, account id or secret.

## Python

```python
from tokenscope import sdk

sdk.record({'agent': 'my-bot', 'event_id': 'req_123', 'outcome': 'success', 'started_at': t0, 'ended_at': t1,
            'provider': 'anthropic', 'model': 'claude-x', 'input_tokens': 1200, 'cached_input_tokens': 900,
            'output_tokens': 80})            # True when new; ValueError when invalid
written, rejected = sdk.record_many(events)   # rejected: [(index, reason)]
sdk.validate(event)                           # normalised dict or ValueError

with sdk.track('my-bot', provider='anthropic', model='claude-x') as call:
    reply = client.call(...)
    call['input_tokens'], call['output_tokens'] = reply.total_prompt, reply.out
```

`track` times the block and records `success`, or `failure` with the exception's type name (the exception is re-raised). A recording problem is logged, never raised.

Threads and processes can record to the same agent at once. A write waits up to about a second for a ledger that another one holds. After that `track` logs that the usage was not recorded, and `record` raises `sqlite3.OperationalError`; recording the event again is safe.

## Tasks

A task can span agents, sessions and ledgers ([what counts and what does not](v2-attribution.md#tasks-across-agents)). A call that carries `task_id` is tied to it explicitly. The other calls of a task are tied by a binding:

```python
sdk.define_task('ship.tests', parent='ship', project='shop')   # False when already defined; FileExistsError when it differs
sdk.record({..., 'task_id': 'ship.tests'})                     # also sdk.track('my-bot', task_id='ship.tests')
sdk.bind_task('ship.tests', 'agent:codex', session=thread_id, attempt=2, agent_version='0.178', config_version='sha-a1')
```

`bind_task` takes `session` (optionally with `start` and `end`), `events=[event ids]`, or `start` and `end` alone, which ties by time only and is reported as inferred. `define_task` and `bind_task` write to `<home>/tokenscope/tasks.jsonl` and raise when they cannot; unlike `track`, do not call them where an exception would break the measured call. The versions given here belong to the binding. An event that is not stored, because another source recorded the request first, does not pass on its `task_id`: bind the stored call instead.

The versions of a binding describe an attempt at a task. [History](#history) does not read them: send `config_version` with the event.

## Outcomes

```python
sdk.record_outcome('fix-142', True, session='s1', profile='agent:my-bot')   # what `tokenscope outcome record` stores
sdk.set_outcome_profile(['fix-140', 'fix-141'], 'agent:my-bot')             # for outcomes already stored without one
```

`record_outcome` also takes `start` and `end` in place of `session`, `score`, `kind`, `labels` and `replace` ([rules](outcomes.md#recording-outcomes-tokenscope-outcome)). `profile` says whose session it is: `agent:<name>` for an SDK agent. It is needed only when several profiles use the same session id. Both write to `<home>/tokenscope/outcomes.jsonl` and raise when they cannot.

## History

`tokenscope history` [compares two periods](history.md) for an SDK agent as for any other. The same result from Python:

```python
sdk.record({..., 'session_id': 's1', 'project': 'shop', 'agent_version': '2.1.0', 'config_version': 'sha-b2'})
sdk.update_history()                             # {'agent:my-bot': 'updated'}: at least weekly, before calls expire
d = sdk.history(profile='agent:my-bot', days=28) # what `tokenscope history --json` prints; only reads
d['answer'], d['configuration'][0]['answer'], d['configuration'][0]['reasons']
```

`answer` says whether the agent got more efficient, `configuration` whether that can be tied to its [configuration](history.md#is-my-configuration-more-efficient). For a yes or no, send `session_id`, `project`, `agent_version` and `config_version` with every call, and [record outcomes](outcomes.md). Change `agent_version` when your code changes and `config_version` when only the configuration does; if both change at once, the two cannot be told apart. Leave a field out when you do not know it: that is counted as not recorded.

`days` is a whole number from 7 to 180. `update_history` gives `updated`, or why a file was not, for each ledger, and raises for none of them. The setup of a call is kept as it was first sent; sending the event again adds one only if it had none.

## Health

`sdk.home_health(home)` returns what `tokenscope health --json` prints ([rules](measurement.md#data-health)); `sdk.measurement_health(path)` covers one ledger.

## CLI

```
tokenscope record events.ndjson            # or '-' / no file for stdin; one JSON object also works
tokenscope record --dry-run events.ndjson  # validate only
```

Prints `written N, duplicates N, rejected N` and up to five `line N: reason` lines (no event content). Exit 0 all recorded, 1 some rejected, 2 ledger not writable, 3 unreadable input.
