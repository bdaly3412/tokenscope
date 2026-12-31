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

It is also "cannot tell" when:

- a day in either period was not wholly recorded, for any profile with calls in them. No change figure is given then;
- the models or the projects shifted by more than 15 points, or the project of many calls is not known (not recorded, or [stored by an older version](projects.md#results-from-before-this)): that may be different work;
- a history file cannot be used.

Settings, models and profiles that changed on the way are listed under "What changed". That does not say they caused anything.

## What is kept

One file beside each ledger, `ledger-history.sqlite3`. For each UTC day:

- sums of each token counter per session, model, kind of call, outcome and *set of counters reported*. A counter that was not reported stays null, with its calls counted, so the bounds of a day are those of its calls ([rules](measurement.md));
- what followed each compression;
- days that lost calls: pruned before they were added, dropped by the observer, or gone with a replaced ledger. **Such a mark is never removed**;
- a Hermes setting, on the day it was seen to differ. Settings of other agents are not read, only their models.

Results of tasks stay in `outcomes.jsonl`, which is never pruned, and are read from there. `experiment stop` keeps the result beside the experiment in `experiments.json`.

A day is written again from its rows while they all exist, so late calls and completed counters arrive. Once a row is pruned, calls can only be added to that day.

**Calls the source did not store.** Codex and OpenCode keep totals of their own. What these hold beyond the recorded calls is kept in the ledger, also for 400 days, and counts [against the answer](measurement.md#calls-that-were-never-recorded). `capture` in `--json` and the notes give the state of each agent.

**Late calls.** A day also keeps an 8-byte hash of each call it counted, for as long as the day itself is kept. So calls that arrive months later are added, and calls that were already counted and are read again change nothing. A day without these hashes is closed: any call that arrives for it leaves its sums as they are and marks the day as not wholly recorded, even if the call may have been counted before. A day is closed when its hashes were given up for space, or by an earlier version, which deleted them after 35 days.

**Limits.** 400 days and 32 MB per ledger. Above 32 MB, the call hashes of days over 35 days old with no rows left in the ledger go first, oldest first. If that is not enough, or after 400 days, the oldest whole days are deleted and then read "not recorded", not 0. In a synthetic test, 400 days of 5,000 calls in 50 sessions took 22 MB, 14 MB of it hashes. A day with over 5,000 groups keeps its sums but no sessions, and cannot be compared. A comparison reads at most 300,000 calls.

**Privacy.** No prompts, paths, task text or ids are stored. Session ids and call ids are stored as short SHA-256 hashes without a key. Projects are stored as hashes made with a [key that stays in the home](projects.md#the-key); entries from before that are unkeyed hashes of a folder name, which a guess can confirm. Model names and the allowlisted Hermes settings are stored as they are.

**To keep none,** set `TOKENSCOPE_HISTORY=0` where your agents and ingests run, then delete the file. Without the setting it is made again from the calls still in the ledger. `history update` by hand still writes.

## When it is updated

- The Hermes plugin does it at most hourly, on its background writer, before it deletes expired calls.
- `ingest` and `init` do it first, before they delete any, if the last update is over an hour old. So do the Claude Code and Codex plugins, which run an ingest, and `otlp-receiver` does it hourly.
- Agents that only use the [SDK or `tokenscope record`](sdk.md) are **not** covered: run `tokenscope history update` at least weekly, for example from cron. Calls that expired before an update are marked as missing.

`history` itself only reads; it adds the newest calls in memory. `history update` exits 2 if a file could not be updated. A file that is damaged, or was written by a newer version, is reported and left as it is: move it away to start again.

A plugin that was switched off records nothing and leaves no mark. If Hermes counted the calls of those sessions, they count as missing.
