# Context attribution: installed-Hermes fixture

TokenScope verifies one physical context replay, not semantic provenance. On the installed Hermes source (`caafe5389a`), `agent/turn_api_request.py` fires `pre_api_request` after request assembly and middleware. For the tested custom Chat Completions route, `request_messages` carries the assembled messages. `agent/turn_response_intake.py` supplies completion usage via `post_api_request`; TokenScope matches session, attempt ID and start time in memory. An integration test checks two real `POST /v1/chat/completions` requests against a guarded loopback HTTP fixture. The first turn's user text appears at zero-based `messages[1]` in both, first as the current turn and then as replayed history. Neither test success nor hook metadata proves any CCE, skill, memory, tool or project-file origin. CCE is not registered as a semantic context provider on this host. Other transports and assembled system-envelope internals are out of scope.

For what real sessions' contexts are made of, from recorded metadata, see [composition.md](composition.md).

## Inspect

`tokenscope --db <disposable-profile>/tokenscope/ledger.sqlite3 context inspect`

`context inspect` is read-only. It returns the last completed fixture capture, `not_captured` if absent, or `invalid` for malformed/oversized evidence. The isolated harness alone sets `TOKENSCOPE_CONTEXT_FIXTURE_PORT` in the child. The plugin registers the attribution callbacks only with that explicit opt-in and accepts only `custom` / `chat_completions` / `fixture-model` at `http://127.0.0.1:<port>/v1`. Do not enable this in a real profile. No proxy, middleware, tool capture, provider calls, credentials or production configuration changes are required.

- **Projection:** First user slot among the first eight messages, only if its content is a non-empty string of at most 8,192 codepoints. No scan of tool or system content. At most 32 selected attempts per run; unmatched attempts have no usage row. Unsupported slots, capped attempts and incomplete matches are counted separately.
- **Identity and retention:** Compare exact text in the same session and physical slot inside one run. Fresh in-memory HMAC key per plugin load; no key or digest on disk. File contains only run-local ordinals, slot indexes, numeric estimates, normalized fixture usage and counters. Clean unload replaces one file (`context-fixture.json`, at most 8 KiB), with one bounded atomic staging file; a hard stop can leave prior evidence. Single writer in a disposable profile; deleting that profile deletes the evidence. No effect on production ledger retention or schema.
- **Units:** `local_token_estimate` is `ceil(codepoints / 4)` over selected text, not a tokenizer and not usage. For the fixture this is 8 estimated tokens per appearance and 8 repeated estimated tokens. `fixture_usage` is whole-attempt usage supplied by the synthetic server: 21 total prompt tokens (including 7 cache-read), 8 output (including 3 reasoning). `lab.analysis` computes repeated and historical exposure over projected slots only. No full-prefix inference, cache-hit attribution, measured savings, recovery cost or forecast; no remaining-step evidence was supplied.
- **Unexplained difference:** `unexplained_prompt_gap_diagnostic` subtracts the selected slot's local estimate from the synthetic prompt counter: 13 per fixture request. The two quantities are not calibrated against each other. The difference is not measured usage attributed to the remaining messages, tool definitions or framing. If the fixture doesn't report a prompt count the diagnostic is `null`.

## Reproduce

Point `TOKENSCOPE_HERMES_SOURCE` at the installed source and `TOKENSCOPE_HERMES_PYTHON` at its managed Python executable. From the TokenScope repo:

```sh
uv run --offline --no-project --with pytest python -m pytest -q tests/test_core_hermes_integration.py tests/test_context_attribution.py
uv run --offline --no-project python -m benchmarks.context --pairs 12
uv run --offline --no-project python -m benchmarks.observer
```

`benchmarks.context` alternates disabled/enabled order, using fresh scratch profiles and the same two-turn fixture for each arm. Enabled means ledger plus fixture attribution. It validates both outputs, HTTP method/path/model, exact replay slot, request counts and enabled evidence after each trial. Timed region is both `run_conversation` calls, including observable overlap with the writer; it excludes process and agent setup, unload, evidence publication and final drain. Report includes arm medians and nearest-rank p95s, paired deltas and a percentile bootstrap interval for the median paired percentage. This is a small synthetic host sample, not a production overhead estimate. `benchmarks.observer` separately times the ledger enqueue callback against a no-op; it is not end-to-end or attribution callback timing.

The [Windows host run](../benchmarks/reports/context-loopback-paired.json) verified 24 timed HTTP requests and 24 task outputs per arm across 12 pairs. Disabled median/p95: 960.78/1155.22 ms. Enabled: 928.13/1040.58 ms. Median paired change: −5.12%, with a 95% bootstrap interval from −11.77% to +6.31%; this does not establish a speedup or an overhead bound. A [separate callback run](../benchmarks/reports/observer-pilot-callback.json) captured all 80 enqueues after drain (paired median 5.6 µs, p95 7.3 µs).

The run above enabled fixture attribution, not the normal-Observe configuration intended for a pilot. Use the separate [normal-Observe performance gate](implementation-plan.md) for the pilot decision.
