# Source overlap: one request, two records

When two writers record the same provider request, reports count it twice. TokenScope removes a copy only when both
records carry the same provider request id inside one ledger. Everything else it can match is reported by `doctor` as a
possible overlap: deleting on similarity could drop two real requests that look alike.

## Writers

| Family | Writer | Ledger | Provider request id |
| --- | --- | --- | --- |
| `hermes` | Hermes observer hooks | the profile's own | no (Hermes' logical call id only) |
| `claude-code` | `ingest claude-code` (also run by the Claude Code plugin hook) | `agent:claude-code` | yes, hashed, when the transcript has one |
| `codex` | `ingest codex` (also run by the Codex plugin hook) | `agent:codex` | no |
| `opencode` | `ingest opencode` | `agent:opencode` | no |
| `other-id` | SDK `record` / `track`, `tokenscope record` | any `agent:<name>` | when the caller sends `request_id` |
| `otlp` | OTLP Claude Code log events, OTLP GenAI spans (`ingest otlp`, `otlp-receiver`) | `agent:<service or --agent>`; logs default to `agent:claude-code` | log events only |

Families come from the event-ID prefix and the ledger's location. They are **not** authenticated provenance: `other-id`
is any unprefixed row in an agent ledger.

## Pairs

*Deduplicated*: one row is kept. *Reported*: both rows stay and `doctor` counts a possible overlap. *Cannot overlap*: no
supported writer path records the same request in both; the reason is given. Tests are in
`tests/test_source_overlap.py`.

| Pair | Same ledger | Across ledgers | Test |
| --- | --- | --- | --- |
| `hermes/hermes` | Deduplicated: a replayed hook has the same event ID | Reported: only a copied profile does this; each profile observes its own calls | `test_a_replayed_hermes_hook_adds_nothing`, `test_cross_ledger_possible_overlap_is_reported` |
| `hermes/claude-code` | Cannot overlap: Hermes writes profile ledgers, the others agent ledgers | Reported. Not expected: each client records its own calls | `test_cross_ledger_possible_overlap_is_reported`, `test_clients_with_their_own_history_are_not_flagged_against_each_other` |
| `hermes/codex` | Cannot overlap: different ledgers | Reported. Not expected: Hermes hooks do not see the Codex app-server loop | `test_cross_ledger_possible_overlap_is_reported` |
| `hermes/opencode` | Cannot overlap: different ledgers | Reported. Not expected: each client records its own calls | `test_cross_ledger_possible_overlap_is_reported` |
| `hermes/other-id` | Cannot overlap: different ledgers | Reported: Hermes calls also sent through the SDK | `test_cross_ledger_possible_overlap_is_reported` |
| `hermes/otlp` | Cannot overlap: different ledgers | Reported: Hermes calls also sent by an OTLP exporter | `test_cross_ledger_possible_overlap_is_reported` |
| `claude-code/claude-code` | Deduplicated: a re-read has the same event ID | Cannot overlap: the adapter writes one ledger | `test_re_reading_a_native_history_adds_nothing` |
| `claude-code/codex` | Cannot overlap: each adapter has its own ledger | Cannot overlap: each reads only its client's history (still compared) | `test_clients_with_their_own_history_are_not_flagged_against_each_other` |
| `claude-code/opencode` | Cannot overlap: each adapter has its own ledger | Cannot overlap: each reads only its client's history (still compared) | `test_clients_with_their_own_history_are_not_flagged_against_each_other` |
| `claude-code/other-id` | Deduplicated with a shared request ID, else reported | Reported | `test_claude_shared_provider_request_keeps_one_row`, `test_claude_native_and_sdk_without_provider_id_in_one_ledger`, `test_cross_ledger_shared_provider_request_id_needs_no_session_or_time` |
| `claude-code/otlp` | Deduplicated with a shared request ID (log events), else reported (spans) | Reported | `test_shared_provider_request_id_in_one_ledger_keeps_one_row`, `test_claude_native_external_span_without_provider_id`, `test_cross_ledger_possible_overlap_is_reported` |
| `codex/codex` | Deduplicated: a re-read has the same event ID | Cannot overlap: the adapter writes one ledger | `test_re_reading_a_native_history_adds_nothing` |
| `codex/opencode` | Cannot overlap: each adapter has its own ledger | Cannot overlap: each reads only its client's history (still compared) | `test_clients_with_their_own_history_are_not_flagged_against_each_other` |
| `codex/other-id` | Reported: Codex rows carry no request ID | Reported | `test_native_and_independent_sdk_possible_overlap`, `test_cross_ledger_possible_overlap_is_reported` |
| `codex/otlp` | Reported | Reported | `test_independent_source_overlap_is_reported_without_deleting_rows`, `test_cross_ledger_possible_overlap_is_reported` |
| `opencode/opencode` | Deduplicated: a re-read has the same event ID | Cannot overlap: the adapter writes one ledger | `test_re_reading_a_native_history_adds_nothing` |
| `opencode/other-id` | Reported: OpenCode rows carry no request ID | Reported | `test_native_and_independent_sdk_possible_overlap`, `test_cross_ledger_possible_overlap_is_reported` |
| `opencode/otlp` | Reported | Reported | `test_independent_source_overlap_is_reported_without_deleting_rows`, `test_cross_ledger_possible_overlap_is_reported` |
| `other-id/other-id` | Not matched: only `event_id` decides, since one logical request may have several attempts | Reported: two agent names | `test_other_id_is_not_asserted_to_be_sdk_or_matched_with_itself`, `test_cross_ledger_possible_overlap_is_reported` |
| `other-id/otlp` | Deduplicated with a shared request ID (log events), else reported | Reported | `test_shared_provider_request_id_in_one_ledger_keeps_one_row`, `test_generic_sdk_and_external_genai_span`, `test_cross_ledger_possible_overlap_is_reported` |
| `otlp/otlp` | Deduplicated on a re-send; a log event plus a span, or two instrumentations, are reported | Reported: one export ingested under two agent names | `test_two_otlp_records_of_one_request_in_one_ledger`, `test_cross_ledger_possible_overlap_is_reported` |

**TokenScope's own OTLP export**, re-imported into the home that still holds the source rows, is deduplicated by both
span IDs ([otel.md](otel.md#idempotency)). The export hashes session IDs, so an export imported into *another* home that
records the same calls through a different writer is not matched unless it was made with `--include-session-ids`.

## What `doctor` reports

Run `tokenscope doctor`. It checks every ledger of the default home (Hermes profiles and ingested agents); `--home` or
`TOKENSCOPE_HOME` choose another home, and `--db <ledger>` checks one ledger. The overlap checks give only counts, never
IDs or values. The top-level fields below describe one ledger (`db_path`: a damaged one first, else the running Hermes
profile's or the home's own, else the first found); `ledgers` has each ledger's own `possible_source_overlap`.

- `possible_source_overlap`: pairs inside that ledger. Counts are rows of the left-hand format with at least one
  possible match (`otlp/otlp`: rows that have a later match).
- `possible_cross_ledger_overlap`: pairs across all ledgers of that ledger's home, which is what reports sum
  (excluded profiles and agents are left out). Counts are rows of the first family in a pair (`x/x`: of the earlier
  ledger). When something is found, `warnings` says so too. `not_checked`: the file is not in a home's layout.
- `matched_rows`, in both: distinct rows on either side of a match, each counted once. The `pairs` counts are not additive.

`tokenscope health` shows one figure (`possible_duplicates.rows`): the distinct rows that either check matched, so a row
matched in its own ledger and in another counts once. Both sides of a match are counted. It is not a number of surplus
copies: four records of one request give 4.

**Matching.** Two records match when session, provider, model and known input and output totals are equal, their
completion times are within two seconds (start times too, unless one side only has a usage timestamp: Claude Code
transcripts and Codex), and no known cache or reasoning counter contradicts. Across ledgers, a shared provider request ID
also matches, without session or time, unless a known provider, model or counter contradicts. Across ledgers it is not
deduplicated: an SDK `request_id` is chosen by the caller, so two agents can reuse one for different requests.

**Limits.** In one ledger: the newest 100,000 successful main calls per format. Across ledgers: 256 ledgers and 300,000
successful calls (any kind) between them; a small ledger is read whole and the large ones share the rest, newest first.
Each check stops after 2,000,000 candidate comparisons. When a limit is hit, `truncated` is true, a warning says so and
`limits_hit` lists each one:

- `rows_per_format` (one ledger): `skipped` is the older rows not read, also given `by_format`.
- `ledgers` (across): the ledgers not opened.
- `rows` (across): the older rows not read, from `ledgers_cut` ledgers.
- `comparisons`: the rows not fully compared, also given `by_pair` in one ledger.

`today`, `week` and the hooks do not run this check.

**`none_detected` is not proof of uniqueness.** It misses rows without a session, provider, model or totals and without a
request ID (`uncomparable_rows`), a second instrumentation that names the session, provider or model differently, failed
attempts, rows outside the bounds, and copies already pruned.
