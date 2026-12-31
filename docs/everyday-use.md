# Everyday use

Day-to-day use, retention limits and removal. TokenScope only observes. The full list of commands is in [commands.md](commands.md).

## Day to day

With Claude Code, Codex or OpenCode, run `tokenscope init` once. After that, reports [read what is new first](commands.md#automatic-update).

```bash
tokenscope today               # one screen: usage, waste, the first thing to change
tokenscope optimise            # every finding and how to check a change helped
tokenscope doctor              # are the ledgers healthy?
tokenscope dashboard           # the same in a browser
```

With the Hermes plugin, usage is recorded as you work. Write `hermes tokenscope today` and so on, and check that rows arrive with `hermes tokenscope status`.

In `stats`, `status` and the JSON outputs, `null` means nobody reported the value and `0` is a reported zero. A sum over fewer calls than were recorded is a lower bound. An empty or missing ledger is not evidence of zero usage.

## Retention and limits

Set these in the environment of the process that writes the ledger. For Hermes, set them where the profile's processes start and restart them; an invalid value disables that observer and logs the setting name. For Claude Code, Codex and OpenCode, set them where `ingest`, `init`, reports and the plugin hooks run.

**`TOKENSCOPE_MAX_BYTES` and `TOKENSCOPE_RETENTION_SECONDS` are stored in the ledger** by the first process that writes to it with them. A process without the variable, such as an agent's hook, uses the stored value and gives up no calls. A process with another value uses its own and stores that: a shorter time or a smaller limit does give up calls. To go back to the default, set the variable to `default` for one write, for example `TOKENSCOPE_RETENTION_SECONDS=default tokenscope ingest codex`. Each ledger has its own values, and a deleted ledger loses them. `doctor` (`limits`) and `health` say which values apply and where they come from.

| Variable | Default | Range |
| --- | --- | --- |
| `TOKENSCOPE_MAX_BYTES` | 67,108,864 (64 MiB) | 524,288 (512 KiB) to 1,099,511,627,776 |
| `TOKENSCOPE_RETENTION_SECONDS` | 604,800 (7 days); 90 days for [calls ingested from agent files](sdk.md#calls-read-from-an-agents-own-files) | 1 to 315,360,000 |
| `TOKENSCOPE_HISTORY` | on | `0` keeps no [daily history](history.md) |
| `TOKENSCOPE_AUTO_INGEST` | on | `0`: no report reads new agent files first ([automatic update](commands.md#automatic-update)) |
| `TOKENSCOPE_STUDY` | off | Not stored in the ledger. `1` turns **study mode** on: no time-based pruning, so a study keeps all its rows. `TOKENSCOPE_MAX_BYTES` still caps the ledger; at the cap new rows are refused and counted as dropped. `doctor` warns while it is on, **from the environment of the shell that runs `doctor`**: it cannot see the environment of the Hermes process that writes the ledger, so check it there too. **Turning study mode off resumes pruning**: receipts already past `retain_until` are deleted, a batch per housekeeping pass, so within a few passes the rows older than the retention window disappear. Export first. Default behaviour is unchanged |
| `TOKENSCOPE_QUEUE_CAPACITY` | 512 | 1 to 8,192 |
| `TOKENSCOPE_WRITE_RETRIES` | 3 | 0 to 5 |

Leave `TOKENSCOPE_CONTEXT_FIXTURE_PORT` unset. A ledger too large for the default limit and without a stored one was filled by an earlier version under a higher limit: it gets a limit with room for at least a quarter more. Details and caveats: [ledger-pilot.md](ledger-pilot.md).

## Stop or remove

To stop the Hermes plugin, run `hermes plugins disable tokenscope` (add `-p <profile>` for one profile) and restart Hermes. Your ledgers stay. To remove the command, the plugins or the data, see [install.md](install.md#uninstall).
