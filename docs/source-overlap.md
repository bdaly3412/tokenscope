# Possible source overlap (diagnostic)

When the same provider request is recorded in a native history and independently instrumented OTLP, the records may lack a shared provider request identity. The native Codex and OpenCode events use a derived event identifier; a GenAI span uses trace/span identity. The same synthetic response ingested through those two real adapters is retained twice on main at 386c175. Destructive similarity-based deduplication could also drop distinct legitimate requests, so the diagnostic deliberately leaves usage and ledger rows unchanged.

Run `tokenscope --db <agent-ledger> doctor` for the one selected ledger. The JSON field `possible_source_overlap` covers these two verified source-pair fixtures:

| Native history | Other source | Matching evidence |
| --- | --- | --- |
| Codex | Independent GenAI OTLP span | Same session, provider, model and known input/output totals; usage timestamp within two seconds of span end. |
| OpenCode | Independent GenAI OTLP span | Same session, provider, model and known input/output totals; start and end each within two seconds. |

Contradictory known cache/reasoning counters exclude a candidate. Unknown input/output, provider, model, or session cannot establish a candidate. Counts are native rows with at least one possible matching span, not duplicate-call totals. Multiple matching spans can indicate uncertainty; the diagnostic does **not** select a winner or subtract anything from reported usage.

At most the newest 10,000 successful main rows of each source type and 100,000 candidate comparisons are considered in one ledger. `truncated` says whether the bounded scan could miss records. `none_detected` does not rule out overlap, especially with missing or differently represented metadata, different ledgers, failed calls, or not-yet-covered source pairs. Reported fields are counts only; no raw identifiers or usage details are exposed. Existing Claude request-identity reconciliation and the separate TokenScope self-export reimport handling are not changed here. Independent SDK events, other source pairs, copies across ledgers and previously historical overlaps remain unresolved.
