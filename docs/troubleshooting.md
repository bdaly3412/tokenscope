# Troubleshooting

Start with the health commands. They are read-only.

```bash
tokenscope doctor                       # every ledger of the home: integrity, rows, configuration
tokenscope --db <ledger file> status    # one ledger: rows written and dropped, last write
```

With Hermes, prefix each command with `hermes` (`hermes tokenscope status`), which needs no `--db`. Without Hermes, run `tokenscope` directly. `doctor` and the reports accept `--home <path>` if your data lives somewhere other than the default.

## No data

| Symptom | Cause | Fix |
| --- | --- | --- |
| `tokenscope: --home … is not there` | The path is mistyped, or nothing has made it yet | Check the path. `init` and `ingest` make a new home; reports do not. The MCP server starts all the same and reports no usage. |
| `tokenscope: no ledger under … yet` | Nothing has been recorded or ingested in that home | Hermes: check `hermes plugins list` shows TokenScope enabled, restart Hermes, make one request. Claude Code, Codex or OpenCode: run `tokenscope init`. Wrong folder: pass `--home`. A message that names a profile means `--profile` matched none: use a name it lists. |
| `ingest claude-code` reports 0 files | Claude Code stores transcripts somewhere else | Pass `--claude-dir <path to the projects folder>`, or set `CLAUDE_CONFIG_DIR` the way Claude Code uses it. |
| `ingest claude-code` reports calls but `profile` shows nothing | The report window is shorter than your data | Use `--days 30`; transcripts older than the window are in the ledger but not in the default view. |
| `waste` / `tools` show nothing for Claude Code | This home has not ingested Claude Code, or the release you run reads Hermes data unless told otherwise | Run `tokenscope ingest claude-code`, or add `--source claude-code`. |
| Reports show `unknown` instead of numbers | The source did not report that usage field | Expected. TokenScope never turns a missing value into zero. `tokenscope diagnose` shows which calls lack usage. |

## Hermes plugin

| Symptom | Fix |
| --- | --- |
| `hermes tokenscope` is an unknown command | The plugin is not enabled for this profile: `hermes plugins enable tokenscope`. |
| No TokenScope tab in the dashboard | Restart `hermes dashboard` after installing. |
| No tab in the desktop app | Switch TokenScope on under **Capabilities → Plugins**. |
| Context meter over 100% | The chat is past your `--cap`. Set your model's window: `hermes tokenscope alert --cap <tokens>`. |
| Leave a profile out of reports | Create an empty file at `profiles/<name>/tokenscope/exclude`. |
| `status` shows dropped rows | The write queue was full, so rows were dropped and counted rather than blocking your chat. Rare bursts are harmless; a steady count means the disk is slow or the ledger is at its 64 MiB size budget (see [ledger-pilot.md](ledger-pilot.md)). |
| `update` does nothing | `hermes plugins show tokenscope` says `Source: user` or you pinned `--ref`: run `hermes plugins remove tokenscope`, then install again. Your ledgers stay. |
| Errors right after installing into a running gateway | Restart Hermes once after installing; a hot reload can briefly open the ledger twice. Short writer contention should now defer harmlessly. Run `doctor` and investigate actual dropped rows, write errors or shutdown warnings; see [evidence](evidence.md#limitations). |
| `doctor` says a `tokenscope demo` home is `damaged` and not in WAL mode | Expected: the demo writes a plain file that no writer has opened. The reports read it. |
| Problems after a Hermes update | `hermes plugins doctor tokenscope`. |

## OpenTelemetry

| Symptom | Fix |
| --- | --- |
| `ingest otlp` says the file is not JSON | TokenScope reads OTLP/JSON only. Configure the exporter for `http/json` (not `grpc` or `http/protobuf`). |
| The receiver refuses requests with 403 | It accepts loopback only, checks the `Host` header and refuses browser `Origin`s. Point the exporter at `http://127.0.0.1:<port>`. |
| The receiver returns 415 | Send `Content-Type: application/json`. |

## Windows

| Symptom | Fix |
| --- | --- |
| Bars or sparklines print as `?` | Your console encoding cannot show block characters. Reports fall back to ASCII when they detect this; if not, set `PYTHONIOENCODING=utf-8`. |
| `tokenscope` is not found after `pipx install` or `uv tool install` | Run `pipx ensurepath` or `uv tool update-shell` and open a new terminal. |
| `pip install tokenscope` installed something else | `tokenscope` on PyPI is an unrelated project. Run `pip uninstall tokenscope` and install TokenScope as shown in [install.md](install.md). |
| The Hermes home is not where you expect | It is `%LOCALAPPDATA%\hermes` unless `TOKENSCOPE_HOME` or `HERMES_HOME` is set. |

## Still stuck

Open an issue with the bug template: <https://github.com/bdaly3412/tokenscope/issues/new/choose>. Include the output of `tokenscope doctor` (in Hermes, also `hermes tokenscope status`) and your OS. That output can name your home folder and profiles: replace your home path and user name with `<home>` and `<user>` before pasting. Do not paste prompts, transcripts, ledger files, API keys or tokens. Report security problems privately ([SECURITY.md](../SECURITY.md)).
