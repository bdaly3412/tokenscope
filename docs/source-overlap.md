# Possible source overlap (diagnostic)

When the same provider request is recorded by more than one source, rows can lack a shared provider request identity. Codex and OpenCode native events use derived event identifiers; a GenAI span uses trace/span identity. Generic SDK events may use a caller-chosen identifier. The synthetic same-request fixtures below exercise their actual public adapters. Destructive similarity-based deduplication could drop distinct legitimate requests, so the diagnostic leaves usage and ledger rows unchanged.

Run `tokenscope --db <agent-ledger> doctor` for one selected ledger. The JSON field `possible_source_overlap` covers the verified source-pair fixtures:

| Left-hand format | Other format | Matching evidence |
| --- | --- | --- |
| Codex | Independent GenAI OTLP span or other-ID (SDK fixture) | Same session, provider, model and known input/output totals; usage timestamp within two seconds of other row's completion. |
| OpenCode | Independent GenAI OTLP span or other-ID (SDK fixture) | Same session, provider, model and known input/output totals; both request endpoints within two seconds. |
| Claude transcript | Independent GenAI OTLP span without shared provider ID | Same session, provider, model and known input/output totals; transcript timestamp within two seconds of span completion. |
| Other-ID (SDK fixture) | Independent GenAI OTLP span | Same session, provider, model and known input/output totals; both request endpoints within two seconds. |

Sources are identified by the existing event-ID prefix conventions, **not** authenticated provenance. `other-id` means an identifier that does not match the known Codex, OpenCode, Claude transcript or OTLP prefixes; its producer could be SDK, Hermes or something else. It is not identified as SDK in the report. Rows of the same identifier format are not matched with each other. Contradictory known cache/reasoning counters exclude a candidate. Unknown input/output, provider, model, session or required timing cannot establish a candidate and is counted in `uncomparable_rows`. Counts are left-hand rows with at least one possible matching row for each pair, not proven duplicate-call totals, and are not additive across pairs. The diagnostic does **not** choose a winner or subtract anything.

At most the newest 10,000 successful main rows per sampled identifier format and 100,000 candidate comparisons are considered in one ledger. `truncated` says whether the bounded scan could miss records. `none_detected` is not proof of uniqueness, especially with uncomparable metadata, different ledgers, failed calls or untested source pairs. Only aggregate counts are exposed.

Existing Claude request-identity reconciliation is unchanged: a transcript and an SDK event sharing the actual provider request ID correctly retain one row in the positive control. A generic span with no shared provider ID instead retains both rows. TokenScope's separate self-export reimport handling is not changed here. Cross-ledger overlaps, previous duplicates, other pair combinations and unknown source provenance remain open.
