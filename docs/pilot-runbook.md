# Pilot runbook (three days, operator steps)

This runbook applies only after written approval of the [approval draft](subscription-pilot.md#approval-request-draft-for-the-owner--ready-not-sent). Run commands from a checkout of this repository, in Git Bash.

```bash
P="$LOCALAPPDATA/hermes/profiles/ts-pilot"
DB="$P/tokenscope/ledger.sqlite3"
CHECK="python -m tokenscope.cli pilot-check --state-db $P/state.db --ledger $DB"
TODAY=$(date -u +%F)
```

## Day 1, before normal use (about 10 minutes)

1. Make sure no benchmark or other heavy job is running. Check that Claude `/usage` shows the 5-hour window below 50%, and note the percentages.
2. Run `hermes -p ts-pilot chat`, send one short ordinary message, then exit.
3. Rollback replay:
   1. Run `python -m tokenscope.cli --db "$DB" stats > rollback-before.json`.
   2. Run `hermes -p ts-pilot plugins disable tokenscope` and remove `$P/plugins/tokenscope`.
   3. Send one more short message in `hermes -p ts-pilot chat`.
   4. Run `stats` again: it must equal `rollback-before.json`. Then run `python -m tokenscope.cli --db "$DB" doctor`.
   5. Reinstall TokenScope ([core install](core.md#install-and-remove)) and run `hermes -p ts-pilot plugins enable tokenscope`.
4. Back up the ledger: `sqlite3 "$DB" ".backup '$DB.day0.bak'"`, or use Python's `sqlite3` backup API.

## Each pilot day (09:00–18:00 GMT)

- Use `hermes -p ts-pilot chat` for ordinary, low-risk work: one window, one session at a time. Keep everything else in your normal profile.
- Before each new session, and about hourly while one is open, run `$CHECK --day $TODAY --stop-rule`. Stop for the day if `stop_rule.daily.stop` or `stop_rule.rolling_window.stop` is `true`.
- Also stop for the day if `/usage` reaches 75% in the 5-hour window. If it reaches 75% weekly, end the pilot.

## End of each day

```bash
$CHECK --day $TODAY --stop-rule > pilot-$TODAY.json; echo "exit $?"   # 0 pass, 1 fail, 2 no evidence
python -m tokenscope.cli --db "$DB" status
python -m tokenscope.cli --db "$DB" doctor
```

A `fail` verdict, any non-zero `dropped`, `invalid`, `write_errors` or `maintenance_errors`, or a `doctor` result other than ok ends the pilot (see [stop conditions](subscription-pilot.md#stop-conditions-any-one-ends-the-pilot-for-the-day-items-marked--end-it-entirely)). Take a ledger backup after each day.

## After day 3

Keep the three daily JSON files, which contain no IDs or content. The aggregate report is written from those files. Delete the ledger within 7 days, and delete the `ts-pilot` profile once the report is accepted. Installing TokenScope into the default profile is a separate decision, made after the report.
