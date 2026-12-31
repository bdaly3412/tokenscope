# Report

`tokenscope report` writes one self-contained HTML file from your ledger. It is offline (no network, no model calls) and
read-only over the ledgers and session files.

```text
tokenscope report (--out PATH | --stdout) [--force] [--days N] [--profile P ...] [--home H]
                  [--multipliers JSON] [--include-session-ids] [--include-projects]
```

## What it shows

- Header: "Weighted units are a proxy, not billing.", a summary row, then generation time (UTC), window, where the
  ledger's coverage starts, and the profile count (names in a collapsible `<details>`). The summary is scoped: when
  part of the window precedes the ledger it reads "recorded calls since ledger start (...)", "of the N recorded calls
  have unknown usage, left out" and "K of N days not covered by the ledger (unknown, not zero)".
- Daily trend as an inline SVG bar chart, with the same data in a table. The y-axis (titled "weighted units", with
  headroom above the tallest bar) is a fixed column beside the chart, so it stays visible when the plot scrolls
  sideways on narrow screens (it opens on the latest days). Text is 12 px. Days before the ledger's first row are a
  clearly hatched background band labelled "not covered", never a bar or a zero. The day holding the ledger start is
  covered, as in `trend`; only the hours before the start are banded (a line marks where coverage begins). Partial days
  (the ledger-start day and the day still running) are outlined bars labelled "partial" under the date and
  "partial: from HH:MM UTC" / "partial: to HH:MM UTC" in the table. A dot marks a day
  with calls that did not report all of their usage: the bar has what they did report, so it is the least the day can
  have used. A day where no call reported any usage shows "?". Non-zero days keep a 2 px minimum bar; exact values are in the table.
- Models, top sessions (up to 10) and a projects summary. The numbers come from the same code as `models`, `sessions`
  and `trend`, which say "at least" or "between" where calls did not report all of their usage. Anything the ledger did not
  record is shown as `unknown`, with the count of such calls. In the summary row, "known usage" is the sum over the calls
  with a full report, and "of all recorded calls" also counts what the others did report.
- The top findings of [`optimise`](recommendations.md). As there, the tool output of every agent is read from its own files,
  and Claude Code transcripts only when the home has ingested Claude Code. The section names the agents whose tool output
  could not be read.

## Offline guarantee

The file has no `<script>`, `<link>`, web fonts or images, no JavaScript at all, and a `<meta>` Content-Security-Policy
(`default-src 'none'; style-src 'unsafe-inline'; img-src data:`). It renders the same from disk with no connection.
Every model, profile and project name is HTML-escaped. The layout reads at 390 px wide (tables scroll sideways) and
follows the system light or dark setting.

## Privacy defaults

No file paths, working directories, prompts or message text are written. Session ids are 8-character hashes unless you
pass `--include-session-ids`. Project names are hidden (`project 1`, `project 2`, ...) unless you pass
`--include-projects`. Model and profile names are always shown. Treat the file as private: timings and model names still
reveal how you work.

## Output and exit codes

`--out` is written through a private temp file and never overwrites without `--force`. `--stdout` writes UTF-8 bytes
whatever the console codepage. Exit 0 ok; 2 usage error, `--out` exists or `--out` cannot be written; 3 no ledger found.
