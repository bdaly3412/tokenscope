# Install

TokenScope is one Python package with no runtime dependencies (standard library only, Python 3.11+). Pick the path that matches the agent you use. Every path is local: nothing is uploaded, and no model is called.

| You use | Install | First report |
| --- | --- | --- |
| Claude Code or Codex | `uv tool install tokenscope-ai` | `tokenscope init && tokenscope optimise --source all` |
| OpenCode (only on `main`, not yet released) | `uv tool install git+https://github.com/bdaly3412/tokenscope` | `tokenscope init && tokenscope optimise` |
| Hermes Agent | `hermes plugins install bdaly3412/tokenscope --enable`, then restart Hermes | `hermes tokenscope profile` |
| Anything that emits OpenTelemetry GenAI spans or logs | `uv tool install tokenscope-ai` | `tokenscope ingest otlp FILE` or `tokenscope otlp-receiver` |
| Your own agent or script | `uv tool install tokenscope-ai` | `tokenscope record events.ndjson` ([sdk.md](sdk.md)) |
| Just looking | `uv tool install tokenscope-ai` | `tokenscope demo --out ts-demo && tokenscope profile --home ts-demo` |

`pipx install` and `pip install` (in a virtual environment) take the same argument. The PyPI package is named `tokenscope-ai` (`tokenscope` on PyPI is an unrelated project), so that is the name to install, upgrade or uninstall; the command and the import stay `tokenscope`.

To try it without installing, put `uvx --from tokenscope-ai` before any command. To install from Git instead, use `git+https://github.com/bdaly3412/tokenscope@v0.10.0`; without the tag you get the latest `main`, and a full commit SHA pins exactly.

## Check it works

```bash
tokenscope --help                 # lists the commands
tokenscope demo --out ts-demo     # synthetic data, clearly labelled
tokenscope profile --home ts-demo # the profiler report on that data
```

If those three work, the install is fine. Real data comes next.

## Claude Code

TokenScope reads the transcripts Claude Code already writes under `~/.claude/projects` (or `$CLAUDE_CONFIG_DIR/projects`). It copies only usage metadata (model, token counts, timestamps, session id) into its own ledger, and reads tool-result sizes at report time without storing them.

```bash
tokenscope ingest claude-code --dry-run   # counts only: files, calls, duplicates, skipped
tokenscope ingest claude-code             # write usage rows (safe to re-run: duplicates are skipped)
tokenscope profile                        # where the context went, top consumers, inefficient sessions
tokenscope waste --source claude-code     # repeated Read calls, oversized tool results
tokenscope tools --source claude-code     # result size and re-read cost per tool / MCP server
```

Details, the field mapping and what it cannot see: [claude-code.md](claude-code.md).

## Hermes Agent

You need Hermes Agent v1.0 or newer and Git.

```bash
hermes plugins install bdaly3412/tokenscope --enable
hermes gateway restart          # or close and reopen Hermes
```

Make one chat request, then:

```bash
hermes tokenscope status        # ledger found, rows written, nothing dropped
hermes tokenscope profile       # the profiler report
```

The plugin records each model call through Hermes' usage hooks, in every profile where it is enabled. Other options:

| Goal | Command |
| --- | --- |
| Try it on one profile first | `hermes -p <profile> plugins install bdaly3412/tokenscope --enable` |
| Pin an exact version | `hermes plugins install bdaly3412/tokenscope --ref <full 40-character commit SHA> --enable` |
| Install from your own clone | `git clone https://github.com/bdaly3412/tokenscope "<hermes home>/plugins/tokenscope"`, then `hermes plugins adopt tokenscope` and `hermes plugins enable tokenscope` |

`<hermes home>` is `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` on Linux and macOS, unless `HERMES_HOME` is set. Every CLI command accepts `--home <path>` to point elsewhere.

Dashboard tab: run `hermes dashboard` and open **TokenScope**. Desktop app: **Capabilities → Plugins → TokenScope**.

## OpenTelemetry

If your agent already exports OpenTelemetry (for example Claude Code with `CLAUDE_CODE_ENABLE_TELEMETRY=1`, or any tool using the GenAI semantic conventions), TokenScope can ingest OTLP/JSON files or run a loopback-only receiver. See [otel.md](otel.md).

## Update

| Installed with | Update |
| --- | --- |
| uv | `uv tool upgrade tokenscope-ai` |
| pipx | `pipx upgrade tokenscope-ai` |
| uv or pipx, from Git | `uv tool install --force git+https://github.com/bdaly3412/tokenscope@<new tag>`, or the same with `pipx install --force` |
| Hermes plugin | `hermes plugins update tokenscope`, then `hermes gateway restart` |

Ledgers live outside the code, so updates keep every row. A pipx or uv install made before 0.8.1 is registered as `tokenscope`; remove it with `pipx uninstall tokenscope` / `uv tool uninstall tokenscope` before installing 0.8.1 or later.

### What to expect from an upgrade

Before you upgrade, copy the TokenScope folders while no agent is running, if you may want to go back: `<home>/tokenscope/`, the `tokenscope/` folder in each `<home>/profiles/<name>/`, and your experiments in `~/Documents/TokenScope-Reports/`. [`<home>`](#uninstall) is explained below.

Coming from 0.10.0:

- **Upgrade the command and the Hermes plugin together, then restart Hermes and your own programs that use the SDK.** The first write of the new version changes the format of a ledger. A 0.10.0 that starts after that still reads it, but records nothing in it and logs `written by a newer tokenscope`. One that is still running goes on deleting calls after seven days, also in a ledger for which you have just started a [study](everyday-use.md#study-mode).
- **The first update reads every Claude Code and Codex file once.** It runs with your next report, `ingest`, `init` or plugin hook. Hooks return at once meanwhile. A report waits 2 seconds at most for it and says when it is not finished.
- **Some totals over more than 7 days rise.** 0.10.0 deleted these calls seven days after it had read them. Those of the last 90 days come back once, as far as the agent's files still exist. Hermes and SDK calls that have expired do not come back.
- **Expect fewer verdicts and more `at least`.** A call that did not report its usage is no longer counted as 0, and failed calls count.
- **Experiments go on, but old results may decide less.** One that 0.10.0 started has no decision date, so its best result is `improved (decision date not fixed in advance)`. Where 0.10.0 has deleted calls of the compared periods, the answer is `inconclusive (calls no longer stored)`. `eval` runs of 0.10.0 are compared for pass rate and not for cost if their price cannot be told. A finished `compress-experiment` has to be run again (`--restart --force`).

Check the result with `tokenscope health` and `tokenscope doctor`. Your settings, outcomes, plugin hooks and status line work as they are.

### Go back to the version before

1. Install it again: `uv tool install --force tokenscope-ai==0.10.0`, or the same with `pipx install --force`. For Hermes, [pin the commit](#hermes-agent) of that release.
2. Reports work at once. New calls are not recorded in a ledger that the newer version has written to: `ingest` says so, but a plugin hook is silent.
3. To record again, stop your agents and put the copies you made back in place of the folders. Calls recorded since then are only in the newer folders, so keep those.
4. Without a copy, move `claude-code` and `codex` out of `<home>/tokenscope/agents/` and run `tokenscope init`. It fills new ledgers from the agents' files. For Hermes and the SDK there are no such files: move `ledger.sqlite3` and the files whose names start with `ledger.sqlite3-` aside, and a new, empty ledger begins.

Do not delete what you moved. The newer version reads it again when it is back in place.

## Uninstall

| Installed with | Remove the code | Remove the data |
| --- | --- | --- |
| pipx / uv | `pipx uninstall tokenscope-ai` / `uv tool uninstall tokenscope-ai` | delete `<home>/tokenscope/` |
| Hermes plugin | `hermes plugins remove tokenscope` | delete `tokenscope/` in the Hermes home and in each `profiles/<name>/` |

`<home>` is the Hermes home above, unless `TOKENSCOPE_HOME` is set. Without Hermes the same folder is still used, created on first write: `%LOCALAPPDATA%\hermes` on Windows if that folder exists, otherwise `~/.hermes` (Linux, macOS, WSL). Set `TOKENSCOPE_HOME` or pass `--home` to put it elsewhere. Deleting the folder is a normal file delete, not secure erasure.

Something not working? [troubleshooting.md](troubleshooting.md).
