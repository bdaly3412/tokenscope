# DirectSDK route: what Hermes persists and what TokenScope records

Scope: Observe only. Evidence comes from `tests/test_directsdk_route.py` (opt-in, Windows), which drives the
installed `claude-subscription-directsdk-experimental` plugin through a real Hermes `AIAgent` turn.
Chat-completions loopback (`tests/test_core_hermes_integration.py`, `provider=custom`) is **not** DirectSDK
proof: it never loads this plugin, never spawns a process and never goes through the admission relay, so its
usage shape (`prompt_tokens_details.cache_write_tokens`) is not the shape DirectSDK emits
(`cache_creation_input_tokens` + `native_usage`).

Run: set `TOKENSCOPE_HERMES_SOURCE`, `TOKENSCOPE_HERMES_PYTHON` (installed interpreter) and optionally
`TOKENSCOPE_DIRECTSDK_PLUGIN` (default `%LOCALAPPDATA%/hermes/plugins/claude-subscription-directsdk-experimental`), then
`pytest -q -rs tests/test_directsdk_route.py`. Otherwise both tests skip. Observed on this host: `2 passed` (about 30 s alone; timing is machine-dependent).

## Route (read-only map; paths relative to the plugin dir unless noted)

1. **Selection.** `__init__.py:244-275` builds `ClaudeOAuthDirectSDKProfile` (`auth_type='external_process'`,
   `api_mode='chat_completions'`, `base_url='process://...'`, `supports_streaming=True`) and calls
   `register_provider`. `__init__.py:164` `create_client` returns `directsdk.Client`. Hermes finds it as a user
   model-provider plugin under `HERMES_HOME/plugins/<name>` (`kind: model-provider`, `plugin.yaml`); it need not
   be in `plugins.enabled`. Hermes re-copies it to `HERMES_HOME/runtime/provider-plugins/owned-*/` and imports that copy
   (seen in the traceback paths of the run log). Command: `resolve_runtime_provider` ->
   `hermes_cli/auth.py:2239` `resolve_external_process_provider_credentials` (command from
   `CLAUDE_SUBSCRIPTION_DIRECTSDK_COMMAND`, hermes `auth_external_process.py:13`) -> `agent_init.py:729`
   passes it as `command`/`args` to the client.
2. **Spawn.** `directsdk.py:536-541` `Request.spawn` -> `subprocess.Popen`; command line at `directsdk.py:1201`
   (`-p --input-format stream-json --output-format stream-json --verbose --include-partial-messages --tools ''
   --max-turns 1 --permission-mode dontAsk --no-session-persistence --session-id ...`), called at `:1213`.
3. **Environment it reads/sets.** `directsdk.py:1134` copies `os.environ`; `:1137-1146` drops API keys and
   Hermes-internal secrets and refuses `ANTHROPIC_BASE_URL`/Bedrock/Vertex overrides;
   `directsdk_setup.py:282-300` `apply_config_dir` (setting `claude_config_dir`, then
   `CLAUDE_SUBSCRIPTION_DIRECTSDK_CONFIG_DIR`, then `CLAUDE_CONFIG_DIR`; the default `<USERPROFILE>/.claude` is
   deliberately *not* exported, `:581-587`); `apply_login` (`:363`, `:495-542`: `CLAUDE_CODE_OAUTH_TOKEN`, pool
   rows); `reap_orphaned_refresh_lock` (`:590`, stats `<config>/.oauth_refresh.lock`); `_with_login_identity`
   (`directsdk.py:708`, `USER`/`USERNAME`); Windows essentials (`:695`). It forces `CLAUDE_CODE_MAX_RETRIES=0`
   (`:1170`) and sets `ANTHROPIC_BASE_URL` to the relay (`:1192`). So with no config dir set, a real Claude Code reads
   `%USERPROFILE%\.claude` (login). The test sets `CLAUDE_CONFIG_DIR`, `HOME`, `USERPROFILE` to scratch.
4. **Relay.** `directsdk.py:1188` `relay()` -> `admission.py:732` `Admission`: a 127.0.0.1 HTTP server with a random
   per-request path prefix (`:764`). It admits exactly one upstream POST (`:918-927`; later ones get a 400
   `HERMES_MODEL_ADMISSION_CONSUMED`, counted in `denied`), forwards to the upstream (`:947-959`; default
   `https://api.anthropic.com`, or the `upstream_url` plugin setting, `directsdk_setup.py:983-1021`; `http://` only for
   loopback), records `request-id`/`x-request-id` (`:987`), HTTP status (`:988`), and feeds the SSE body to `Capture`
   (`:1009`, `admission.py:593-666`).
5. **Outcome/usage production.** When the relay was used, the adapter ignores native's own result usage and reads
   the **relay's captured upstream message** (`directsdk.py:1387`, `:1425`). Non-200 or incomplete capture ->
   `ClaudeAPIError(message, status_code=<first attempt status>, request_id=admission.request_id)` (`:1372-1386`,
   class `:79-96`; the `req_...` id is appended to the message text and kept as `.request_id`). A clean 200 returns at
   native's `result` event (`_fast_eligible`, `:556-565`). Usage (`:1458-1466`): `prompt_tokens = input + cache_read +
   cache_creation`, `prompt_tokens_details.cached_tokens = cache_read`, top-level `cache_creation_input_tokens`,
   `cache_creation` = tier split (`cache_write_tiers`, `:68-76`), `native_usage` (raw), reasoning from
   `output_tokens_details.thinking_tokens`, and `native_admission = {upstream_requests, blocked_requests, request_id}`.
   Streaming error classification: `__init__.py:216-241` (`ClaudeAPIError` is not special-cased except extra-usage 400s).
6. **Hermes persistence.** `agent/turn_usage.py:143` `record_response_usage` -> `normalize_usage(..., api_mode=
   'chat_completions')` (`agent/usage_pricing.py:707`, `_CHAT_USAGE_SHAPE` `:677-691`): input = prompt - read - write,
   write read from top-level `cache_creation_input_tokens`; then `queue_usage(... api_call_count=1)`
   (`turn_usage.py:349`) -> `update_token_counts` (`persistence/sqlite/conversation/_store/usage.py`). Cost goes through
   `profile.get_usage_cost` (`__init__.py:144`), which is `unknown` unless native sent a `list`-basis cost (a synthetic
   `claude` sends none).
7. **Hooks.** `post_api_request`: `agent/turn_response_intake.py:66-110`, `usage = normalize_usage(...)` summary
   (`agent/api_request_hooks.py:35-47`; `raw_usage` is stripped, so `native_usage`/`native_admission` do **not** reach
   hook subscribers). `api_request_error`: `agent/turn_api_error.py:142` (via `api_request_hooks.py:163`) with
   `status_code`, `retry_count`, `max_retries`, `retryable`, `reason`, `error={type,message}`. `api_request_id` is
   Hermes' logical id `<session>:<uuid>:<hash>:api:<n>` (not the Anthropic `req_...`).

## Observed field mapping (scripted fixture -> hook -> state.db -> ledger)

Fixture usage is `(uncached input, cache read, 5m write, 1h write, output)` placed in the fake upstream's
`message_start`/`message_delta`. Values below are what the test asserts; they are *independent* of the code under
test (hard-coded in the test file). Ledger input is the inclusive prompt total; state.db input is uncached.

| case | scripted upstream | hook payloads (Hermes -> subscribers) | state.db `sessions` (calls, in, out, read, write) | ledger `requests` rows |
|---|---|---|---|---|
| success | 200, `req_FIXTUREok`, (11,70,10+20,9) | `post_api_request`: `usage` in=11 out=9 read=70 write=30 `cache_write_by_ttl=[5m:10,1h:20]` prompt=111 reasoning=0, `status_code/retry_count=None` | (1, 11, 9, 70, 30) | 1 `success`: in=111 out=9 cached=70 write=30 reasoning=0, status/retry/error NULL |
| tool turn (2 calls) | 200 `tool_use` (5,40,7+5,6) then 200 text (8,52,0,4) | two `post_api_request`, ids `...:api:1`, `...:api:2`, `finish_reason` `tool_calls` then `stop` | (2, 13, 10, 92, 12) = per-call sums | 2 `success` with distinct request ids: (57,6,40,12), (60,4,52,0) |
| 429 then 200 | 429 `req_FIXTURE429` (rate_limit_error); 200 (13,21,17,5) | `api_request_error`: `status_code=429 retry_count=0 max_retries=3 retryable=True reason=rate_limit error.type=ClaudeAPIError`, message ends `(request_id=req_FIXTURE429)`; then `post_api_request` with the **same** `api_request_id` | (1, 13, 5, 21, 17): failed attempt is not an api call | `failed` (status 429, retry 0, `ClaudeAPIError`, tokens NULL) + `success` (51,5,21,17); both share one Hermes request id |
| 503 then 200 | 503 `req_FIXTURE503`; 200 (13,21,17,5) | **no `api_request_error`**; one `post_api_request` | (1, 13, 5, 21, 17) | 1 `success` only; the 503 attempt is missing |
| 400 terminal | 400 `req_FIXTURE400` (invalid_request_error) | `api_request_error`: `status_code=400 retry_count=0 retryable=False reason=format_error` | (0, 0, 0, 0, 0) | 1 `failed` (status 400, retry 0, `ClaudeAPIError`), tokens NULL |

Answers to the specific questions:
- **DirectSDK request id (`native_admission.request_id` / `req_...`) in ledger?** No. The ledger stores only Hermes'
  logical `api_request_id`; the test asserts no `req_FIXTURE*` byte string exists in `ledger.sqlite3`. The `req_` id is
  present in the hook's `error.message` text for failures only, and TokenScope does not keep free text.
  `native_admission` and `native_usage` never leave `normalize_usage`, so a successful call's wire id is unreachable
  from hooks. Linking a ledger row to an Anthropic request id would need a Hermes change or a DirectSDK-side log.
- **Failed attempts with status codes?** Yes for non-5xx failures (429, 400 observed): `status_code` from
  `ClaudeAPIError.status_code` (the relay's first-attempt status), `retry_count`, and `error_type` reach the ledger.
- **Finding (accounting gap):** a streamed 5xx is re-issued once non-streaming inside Hermes
  (`agent/chat_completion_helpers.py:3577-3631`, "unmask probe", one per 60 s) and is not reported through
  `api_request_error`. Upstream saw 2 requests; ledger and state.db show 1. A 503/529 that consumed tokens or quota
  would be invisible to TokenScope in this window. (A 5xx's synthetic usage was zero here, so the cost is only the
  counted-attempt gap, not wrongly-missing tokens, in this fixture.)
- **Cache write vs tiers:** `cache_write_tokens` = total creation (30 = 10 + 20). The per-tier split reaches the hook
  (`cache_write_by_ttl`) but TokenScope's schema (`tokenscope/core.py:15-22`) has no tier column; tiers are dropped.
- **Reasoning tokens:** always 0 in the fixture. DirectSDK reads `output_tokens_details.thinking_tokens`
  (`directsdk.py:1460`), which this fixture did not emit (see Unverified).

## What was real, what was replaced

Real (executed from the installed checkouts, unmodified; plugin copied into a disposable `HERMES_HOME`):
Hermes `AIAgent`, provider discovery, `resolve_runtime_provider`, retry loop, streaming, `normalize_usage`, state.db
writes, lifecycle hooks, TokenScope plugin and ledger; the DirectSDK profile, `Client`, `request_body`,
`prepare_history`, `Request.spawn`/`Popen`, env construction, `Admission` relay (a real listening socket, real
`http.client` forward, real `Capture`), usage normalisation and error mapping.

Replaced (all of these remain **unverified** against the real thing):
- `claude` -> `tests/test_directsdk_route.py:32-78` (`claude.cmd` shim around a Python script). It replays history
  acks, POSTs to `ANTHROPIC_BASE_URL`, echoes the SSE as `stream_event` lines, then emits assistant/result. Real Claude
  Code's flags handling, stdout shape, auth, `--max-turns` boundary, retries and exit codes are not exercised.
- Anthropic upstream -> `tests/test_directsdk_route.py:115-137` loopback server reached by the `upstream_url` plugin
  setting (`http://127.0.0.1:<port>`). TLS, `gzip` request path (`admission.py:954-959` only applies to
  `api.anthropic.com`), proxy, real headers (`request-id` format, rate-limit window headers) are not exercised.
  SSE bodies are hand-built from the documented Messages shape; field names (`cache_creation.ephemeral_*`) were taken
  from the adapter's own reader, so they test the plumbing, not Anthropic's real emission.
- Login: no credentials; the synthetic process never authenticates.

Guard (child process, audit hook `tests/test_directsdk_route.py:291-341`): only the synthetic `claude.cmd` may be
spawned (Hermes' own scratch-detach `python -c` spawn and its `hermes-agent/.env` read were refused and the run still
passed; refusals are written to `<scratch>/denied.log`); only loopback sockets/DNS literals; writes and sqlite only in
scratch; any open/listdir/scandir of a path under the real `~/.claude` or with a `.claude` path part is refused.
`CLAUDE_CONFIG_DIR`, `HOME`, `USERPROFILE`, `TEMP` point at scratch, and the test asserts the env the adapter handed the
child (`_check_isolation`). Windows `os.stat` is not an audit event, so a bare stat of `~/.claude` would not be
trapped (the adapter only stats `<CLAUDE_CONFIG_DIR>/.oauth_refresh.lock`, which is scratch here).

## Unverified

- Anything about real Claude Code behaviour (stream-json shape, retry semantics, `--no-session-persistence`,
  session files, `.claude` reads/writes) and real Anthropic responses/headers/errors (including whether 429/5xx map the
  same `status` and `request-id`, `rejected_window_*` plan-window headers, `error_max_turns` boundary on tool turns).
- Real thinking-token reporting (`reasoning_tokens` mapping) and `native_cost`/`get_usage_cost` (no cost basis sent).
- `native_admission.upstream_requests/blocked_requests` are produced by the real relay but never reach any store; the
  denied-retry branch (`admission.py:918-926`) and the 401 auth retry (`:887-908`) were not exercised.
- Auxiliary calls (title/compression) are disabled in the config; their DirectSDK path (`hermes_auxiliary`, one-shot
  cache-mark drop) is not covered. Multi-process / concurrency slots (`concurrency.py`) beyond one request not covered.
- Linux/macOS: the test skips there (`.cmd` shim); `process_tree.kill_process_tree` (Windows `taskkill`) was not
  triggered because every request finished before a cancel.
- A hung/cancelled request, interrupt, or timeout path.

## Minimal next step to close the gaps

Replay with a real Claude Code binary is not safe here (needs a login and quota). The smallest further step that stays
offline: record a real `claude -p --output-format stream-json` transcript and real Anthropic SSE/headers once, from a
disposable account the owner approves, and feed them through the same harness (swap the `SYNTHETIC_CLAUDE` script
and `_sse` bodies). Separately, a TokenScope decision is needed on the unmask-probe gap and on carrying the wire
request id (would require Hermes to expose `native_admission` to `post_api_request`).
