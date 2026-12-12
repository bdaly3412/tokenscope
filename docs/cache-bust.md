# Cache-bust diagnosis (v0.3)

Names the part of a request that changed when a call had to rewrite a prompt cache that the previous call had read. Stores keyed hashes only.

## Contract

1. **Opt-in.** `tokenscope cachebust on` (and `off`, `status`) writes `<hermes home>/tokenscope/cachebust-settings.json`. The hook is registered at plugin load only when enabled, so a change applies at the next Hermes start. Default is **off**: the measured hook cost is above 1 ms (see Measured cost).
2. **Stored per request** (table `cache_fingerprints`, one row per `(session_id, api_request_id)`): HMAC-SHA256 (truncated to 128 bits) of the system prompt, of the tool set (the serialised `tools` list, order-sensitive), of the message history, and of the history prefix up to the previous request's message count; message counts; tool count; the tool-name diff against the previous request in the same session (`{"added": [...], "removed": [...]}`); a key id. **Never stored:** prompt, message, tool-schema or description text. Tool names are the only free-form-looking metadata, and they pass the same identifier filter as other ledger identifiers.
3. **Key.** 32 random bytes in `<hermes home>/tokenscope/cachebust.key` (created `0600` on first `on`; not in the ledger, so an exported ledger cannot confirm a guessed prompt). Rows carry a key id; hashes made under different keys are never compared. Hashes prove equality or difference only, and equal hashes across sessions are linkable. This is not anonymity.
4. **When a call is a bust.** Both calls are successful main calls in one session, ordered by start time. The earlier one has `cached_input_tokens > 0`; the later one has `cache_write_tokens > 0` and failed to read at least `--min-lost` (default 1024) tokens of what the earlier call left cached: `lost = prev.read + prev.write - cur.read`. Calls with a cache field missing are not evaluated (counted under `not_a_bust.cache_fields_missing`, never as zero). Routine suffix writes on a growing prefix are not busts.
5. **Cause**, first rule that applies:
   - `idle_ttl`: the gap (previous end to this start) exceeds `--ttl` (default 300 s, the first `diagnose` gap bucket). Expiry alone explains a full rebuild, so this works without fingerprints. Segments whose hashes also changed are listed in `also_changed`, not blamed.
   - `system_prompt`, `tool_set`, `history_rewrite`: that segment's hashes provably differ (history: the current request's prefix hash over the previous request's message count differs from the previous request's full history hash; a shrink counts). Several: the first in that order is `cause`, the rest are `also_changed`.
   - `unknown`: anything else. Missing fingerprints, a different key, a restart between the calls (no previous-count state), an unserialisable payload, a different message-count chain, a provider-side eviction, or a model change all land here. Unknown is reported as its own count, never folded into zero. A segment that cannot be compared is never assumed unchanged.
6. **Output.** `tokenscope cachebust [--json] [--ttl S] [--min-lost N]` and dashboard `GET /api/plugins/tokenscope/cachebust` (this profile's ledger): `by_cause` (calls and cache-write tokens for all five causes, zero included), `busts`, `consecutive_pairs`, `fingerprint_rows` out of `main_calls`, `not_a_bust` reasons, and `top` (up to 50 by write tokens: pseudonymous session label, request id, cause, `also_changed`, `gap_s`, `lost_read_tokens`, `tool_diff`). Dashboard UI is not built.
7. **Retention.** Fingerprint rows expire with the ledger's retention window and are pruned by the same housekeeping.
8. **Schema.** Additive: `connect_writer` creates `cache_fingerprints` (`IF NOT EXISTS`) on any ledger that lacks it. Existing tables are untouched, so older plugin versions keep working on a migrated ledger, and the new reader copes with an unmigrated one (`tests/test_upgrade.py`).

## Limits

- The previous-request state (tool names, history hash, message count) is in memory per session (64 sessions). After a restart the first request has no diff and no prefix hash, so a bust there is `unknown` unless it is `idle_ttl`.
- `request_messages` is what Hermes hands the hook. A system message at index 0 is excluded from the history hash (it is covered by the system hash). Providers that rewrite or reorder the body after the hook are not seen.
- Cache lifetime is provider- and plan-specific (5 min or 1 h on Anthropic); `--ttl` is yours to set. TokenScope does not know which one applies.
- Anthropic-style `cache_write` is the only signal. Providers that report no cache writes have nothing to evaluate.

## Measured cost

`python benchmarks/cachebust.py` on Windows 11, Python 3.14, 120,000-char system prompt, 80 tool schemas (95.5 kB JSON), 60 calls per row, hashing on the agent thread plus `queue.put_nowait`. Excludes Hermes's own copy and sanitise of the request for any `pre_api_request` subscriber, and the background SQLite write (worker thread).

| History | Messages (JSON) | median | p95 | max |
|---|---|---|---|---|
| 30 messages | 30 kB | 1.41 ms | 1.63 ms | 1.75 ms |
| 100 messages | 101 kB | 1.78 ms | 2.34 ms | 2.52 ms |
| 400 messages | 403 kB | 3.58 ms | 5.04 ms | 5.47 ms |

p95 is above the 1 ms bar at every realistic size, so the hook is **opt-in and default off**. At 1.4-5 ms per model call (seconds long) it is small against the call, but not free, and Hermes adds its own copy and sanitise cost whenever the hook is registered; that part was not measured here. Hashing happens on the agent thread on purpose: a message dict that Hermes mutates after the hook returns could otherwise be hashed in a different state and produce a false `history_rewrite`. `tests/test_cachebust.py::test_hook_cost_bound` only guards against gross regressions (p95 under 250 ms); the numbers above come from the benchmark.
