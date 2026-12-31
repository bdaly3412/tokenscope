# History: is my agent more efficient than last month?

```bash
tokenscope history                 # the last 28 whole days against the 28 before
tokenscope history --days 7 --daily
tokenscope history --json          # schemas/history.json
tokenscope history update          # bring the daily aggregates up to date now
```

The ledger keeps each call for 7 days, or 90 when it was ingested from an agent's files. Before calls expire, TokenScope adds them to a small file of daily sums, and `history` compares two periods from it. The answer is **yes**, **no** or **cannot tell**, with the reasons. It is an association, not proof, and weighted units are not money.

## When it says yes or no

The verdict is the one [`experiment report`](experiments.md) would give for the same calls: same thresholds, same intervals, and `yes` needs outcomes that show quality held and less used per accepted task. So [record outcomes](outcomes.md), or the answer stays "cannot tell".

Both periods move with every day, and each run is one look at them. Run daily, it finds a change by chance [several times as often](measurement.md#one-look-on-a-fixed-date) as run once. For a verdict on a change you made, use [`experiment`](experiments.md#the-decision-date), which has a date fixed in advance.

It is also "cannot tell" when:

- a day in either period was not wholly recorded, for any profile with calls in them. No change figure is given then;
- the models or the projects shifted by more than 15 points, or the project of many calls is not known (not recorded, or [stored by an older version](projects.md#results-from-before-this)): that may be different work;
- calls were stored without the model that `state.db` names for them, and your multipliers make that matter ([below](#what-is-kept)). No change figure is given then;
- a history file cannot be used;
- an agent was not read since the last full day ended, because the [update before the report](commands.md#automatic-update) did not finish or did not work.

Settings, versions, models and profiles that changed on the way are listed under "What changed", with where the change falls: in the earlier period, between the two, or in the later one. That does not say they caused anything.

## Is my configuration more efficient?

That is a narrower question, and it is answered per agent, below the overall answer and as `configuration` in JSON. The overall answer can be yes only because a new version of the agent uses less. The answer for the configuration never is: it is yes or no only when

- the comparison for that agent alone, as with `--profile`, says yes or no;
- at least one recorded setting changed: the share of calls made under some value of it moved by more than 15 points. These settings are named in `changed`;
- the version of the agent did not change by as much, and is recorded for enough calls to know.

Otherwise it is "cannot tell", with the reasons. A setting that the agent did not record counts as unknown, never as unchanged: `not_recorded` gives its share of calls, and `not_known` names the settings whose change cannot be told. When several settings changed, the answer is about all of them together. Something that no field records can still have changed.

| Setting | Claude Code | Codex | OpenCode | SDK event | Hermes |
|---|---|---|---|---|---|
| `agent_version` | yes | yes | yes | if sent | from its install record |
| `effort` | yes | yes | model variant | if sent | no |
| `permission_mode` | yes, not in subagents | approval policy | no | if sent | no |
| `sandbox` | no | yes | no | if sent | no |
| `mode` | no | collaboration mode | agent used | if sent | no |
| `cache_ttl` | requested lifetime | no | no | if sent | no |
| `context_window` | no | yes | no | if sent | no |
| `mcp_servers` | how many, never which | no | no | if sent | no |
| `instructions` | hash of your own `CLAUDE.md` files | no | no | if sent | no |
| `config_version` | no | no | no | if sent | no |

For Hermes it is five settings of its configuration instead: `compression.threshold`, `compression.threshold_tokens`, `compression.proactive_prune_tokens`, `compression.micro_compact` and `delegation.max_spawn_depth`. They are read at each update, so a day counts as made under the last value seen on it. Not tracked for any agent: the instructions of a project, automatic memory, and what makes a session compact. Older versions of an agent may record less.

## What is kept

One file beside each ledger, `ledger-history.sqlite3`. For each UTC day:

- sums of each token counter per session, model, kind of call, outcome and *set of counters reported*. A counter that was not reported stays null, with its calls counted, so the bounds of a day are those of its calls ([rules](measurement.md));
- what followed each compression;
- days that lost calls: pruned before they were added, dropped by the observer, or gone with a replaced ledger. **Such a mark is never removed**;
- how many main calls were made under each value of each setting above. At most 20 values per setting and day; the calls of the others count as not recorded;
- a Hermes setting, on the day it was seen to differ.

Results of tasks stay in `outcomes.jsonl`, which is never pruned, and are read from there. `experiment stop` keeps the result beside the experiment in `experiments.json`.

A day is written again from its rows while they all exist, so late calls and completed counters arrive. Once a row is pruned, calls can only be added to that day.

**Calls the source did not store.** Codex and OpenCode keep totals of their own. What these hold beyond the recorded calls is kept in the ledger, also for 400 days, and counts [against the answer](measurement.md#calls-that-were-never-recorded). `capture` in `--json` and the notes give the state of each agent.

**Models.** A Hermes call that names no model is stored under the one that `state.db` names for its session, as in every other report. If neither names one, it stays unknown and has no multiplier. Earlier versions did not ask `state.db`. The days they stored are written again while the ledger still holds all their calls. Older ones stay as they are: their weighted units become a range when a multiplier could apply, and the comparison says so. In a home without a `state.db` nothing changes.

**Late calls.** A day also keeps an 8-byte hash of each call it counted, for as long as the day itself is kept. So calls that arrive months later are added, and calls that were already counted and are read again change nothing. A day without these hashes is closed: any call that arrives for it leaves its sums as they are and marks the day as not wholly recorded, even if the call may have been counted before. A day is closed when its hashes were given up for space, or by an earlier version, which deleted them after 35 days.

**Limits.** 400 days and 32 MB per ledger. Above 32 MB, the call hashes of days over 35 days old with no rows left in the ledger go first, oldest first. If that is not enough, or after 400 days, the oldest whole days are deleted and then read "not recorded", not 0. In a synthetic test, 400 days of 5,000 calls in 50 sessions took 22 MB, 14 MB of it hashes. A day with over 5,000 groups keeps its sums but no sessions, and cannot be compared. A comparison reads at most 300,000 calls.

**Privacy.** No prompts, paths, task text or ids are stored. Session ids and call ids are stored as short SHA-256 hashes without a key. Projects are stored as hashes made with a [key that stays in the home](projects.md#the-key); entries from before that are unkeyed hashes of a folder name, which a guess can confirm. Model names, the allowlisted Hermes settings, agent versions and the settings in the table are stored as they are when they are one of the agent's own words, such as `high` or `plan`. Any other word, such as an agent or variant you named, and your instructions are stored as a short hash made with a key that stays beside the agent's ledger (`setup.key`): that they changed can be seen, what they say cannot be guessed from the store alone. What an SDK event sends is stored as sent, but the project it names only as a hash, as above.

**Format.** This is format 2. A file in format 1 is upgraded at its next update and loses nothing; its older days have no settings of agents, which reads as not recorded. The next ingest adds them for calls the ledger and the agent's files still hold. An older TokenScope refuses a file in format 2.

**To keep none,** set `TOKENSCOPE_HISTORY=0` where your agents and ingests run, then delete the file. Without the setting it is made again from the calls still in the ledger. `history update` by hand still writes.

## When it is updated

- The Hermes plugin does it at most hourly, on its background writer, before it deletes expired calls.
- `ingest` and `init` do it first, before they delete any, if the last update is over an hour old. So do the Claude Code and Codex plugins, which run an ingest, and `otlp-receiver` does it hourly.
- Agents that only use the [SDK or `tokenscope record`](sdk.md) are **not** covered: run `tokenscope history update`, or call `sdk.update_history()`, at least weekly, for example from cron. Calls that expired before an update are marked as missing.

[`anomalies`](anomalies.md#days-whose-calls-have-expired) and [`budgets suggest`](outcomes.md#days-whose-calls-have-expired) read the same days.

`history` itself only reads; it adds the newest calls in memory. `history update` exits 2 if a file could not be updated. A file that is damaged, or was written by a newer version, is reported and left as it is: move it away to start again.

A plugin that was switched off records nothing and leaves no mark. If Hermes counted the calls of those sessions, they count as missing.
