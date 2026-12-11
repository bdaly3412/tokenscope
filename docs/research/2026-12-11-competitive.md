> Research-agent output, retrieved 2026-12-11. Most evidence comes from search snippets because full-page fetches were rate-limited. Items marked Unknown were not verified. The Token Lens row was re-checked against the official catalog page by the orchestrator on 2026-12-11. Treat this as leads, not settled fact.

# TokenScope — competitive & demand assessment (retrieved 2026-12-11)

Backend: exa keyless extract hit 429 on several pages; most evidence came via parallel `web_search` snippets (which quote page text) plus exa extract where it worked. Everything below is public-source, read-only, no installs. "Unknown" = not verified this session. Supersedes nothing silently: it corrects docs/competitive-analysis.md (2026-12-01) where noted.

## VERDICT (read first)

1. **Context-composition profiling is NOT differentiated.** At least 7 open-source tools already do per-request breakdown (system / tool+MCP schemas / history / tool results), and one is a *Hermes plugin in the official catalog*: **Hermes Token Lens** (not mentioned in the 2026-12-01 analysis). Do not lead with it.
2. **Config audit + recommendations is also partly occupied** (Token Lens detectors; mcpweigh/mcp-bloat/agent-context-cost; Hermes core `hermes prompt-size`).
3. **What I could NOT find anywhere: a tool that joins per-request token/cost to independently verified task success for a user's own agent config, with paired/cache-regime-controlled comparison and CI regression gating.** Pieces exist (Harbor/Inspect/Promptfoo/RepoGauge/agent-evals for benchmarking; Promptfoo CI action; Langfuse/LangSmith evals), but none combine them with composition + cache attribution on live coding-agent sessions. That is the one defensible wedge. It is *narrow, still empty as far as I can verify, and easy for Token Lens / cost-xray / Langfuse to approach*.
4. Demand for "what is eating my tokens / cache" is **strong and recurring** (≈35 issues across 5 agents). Demand for "cost per *verified* success" from individual users is **not evidenced** in issues; it exists as practitioner blog posts and eval-rig projects only.

## (a) Competitive matrix

Legend: Y = Yes, P = Partial, N = No, ? = Unknown (not verified). Source in each cell is the link in the row footnote list below the table. "Cache" = cache-read/write analysis. All pages retrieved 2026-12-11.

| Tool | Usage tracking | Context attribution | Cache analysis | Tool/MCP overhead | Config audit | Outcome tracking | Benchmarking | Regression detection | Subscription support | Privacy/local | Cross-agent | Recommendations | Install ease | Licence |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **TokenScope** (self) | Y | planned | planned | planned | planned | planned | planned | planned | ? | Y (metadata-only) | Hermes only today | planned | plugin | Apache-2.0 |
| **Hermes Token Lens** [1] | Y exact per-call via hooks | **Y** (system, tool schemas per-MCP, skills, memory, history, tool results, output, reasoning; estimated buckets rescaled to billed totals; exact vs estimated badged) | Y (low-cache-hit detector) | Y (per-MCP-server schemas; unused-MCP detector) | P (deterministic detectors) | N (only "acted-on" predicted vs observed token change) | N | N | ? | Y local SQLite; but after 10 sessions an LLM call sends aggregated stats + MCP/plugin names; optional history import reads message text for estimation | N (Hermes) | Y (copy-paste plans) | Y `hermes plugins install token-lens` | Not stated on pages read (?) |
| **Hermes Session Lens** [2] | Y | P (system-prompt weight, tool-result "context weight" = chars÷4) | Y ("prompt-cache health") | P | P (instruction-rule grading, tool/MCP stats) | N | P (model comparison w/ cheaper-route evidence) | N | **Y** (quotas/plan windows) | Y read-only, no content sent | N (Hermes Desktop) | P | Y (catalog) | MIT |
| **Hermes Plan Usage** [3] | P (plan windows, API spend via admin keys) | N | N | N | N | N | N | N | **Y** (Claude & ChatGPT/Codex 5h/weekly) | Y | N | N | Y (catalog) | MIT |
| **Hermes core `hermes prompt-size`** [4] | N | P (bytes, not tokens; fresh-session fixed prompt: system tiers, skills index, memory, tool schemas per toolset) | N | Y (per toolset) | P | N | N | N | N | Y offline | N | P (tip text) | Built-in | Core (Nous) |
| **ccusage** [5] | Y (daily/weekly/monthly/session; 20+ sources incl. Claude Code, Codex, OpenCode, Hermes, OpenClaw) | N | P (reads/creation counts in usage) | N | N | N | N | N | P (Claude 5h `blocks`) | Y local | **Y** | N | Y `npx` | MIT |
| **Grafana agento11y** [6] | Y | P (conversations/tool views) | P | ? | N | P (evaluators on live traffic) | N | P (evaluators "find regressions") | ? | P local app + Cloud; Hermes uses separate plugin, shared launcher does not support Hermes | Y (Cursor, Claude Code, Codex, Copilot CLI, OpenCode…) | N | P (curl/brew/go) | Apache-2.0 |
| **Langfuse** [7] | Y (usage_details incl. cache read buckets) | N (no auto composition) | P (cache buckets, cost) | N | N | P (scores/datasets) | P (experiments) | P (via evals; no coding-agent CI gate verified) | N | Y self-host | P (SDK/OTel) | N | P (self-host stack) | MIT core; `/ee` commercial |
| **LangSmith** [8] | Y | N | ? | N | N | P (evaluators incl. coding-agent PR/cost doc) | P | ? | N | N for cloud (traces incl. prompts; self-host = Enterprise) | Y (Claude Code, Codex, Cursor, Devin plugins) | N | P | Proprietary; Dev free 5k traces/mo, Plus $39/seat/mo (2026-12-11) |
| **Arize Phoenix** [9] | Y | N | ? | N | N | P (evals) | P (experiments) | ? | N | Y self-host | P (OTel) | N | P | "Other" on GitHub (source-available; terms not read) |
| **OpenTelemetry GenAI semconv** [10] | spec | N | **Spec**: `gen_ai.usage.cache_read.input_tokens`, cache creation renamed to `cache_write` in genai v0.1.0 (2026-11-21); status **Development** | N | N | N | N | N | N | n/a | Y (standard) | N | n/a | Apache-2.0 |
| **Helicone** [11] | Y | N | ? | N | N | N | N | N | N | self-host | proxy | N | proxy URL | Open source; **maintenance mode** since acquisition by Mintlify 2026-03-03 |
| **LiteLLM** [12] | Y (proxy/spend) | N | P | N | N | N | N | N | N | self-host | Y | N | P | MIT (+ `enterprise/` dir separate) |
| **AgentOps** [13] | Y | N | ? | N | N | P | P | ? | N | P (cloud/self-host) | P (frameworks, not coding CLIs) | N | P | MIT |
| **Promptfoo** [14] | P (cost/latency assertions) | N | N | N | N | **Y** deterministic assertions, trajectory assertions on OTel traces | **Y** matrix compare | **Y** exit code, pass-rate threshold, official GitHub Action | N | Y local (telemetry on by default per third-party review) | Y (any provider/HTTP) | N | Y npx | MIT; **owned by OpenAI since 2026-03-09 announcement** |
| **Inspect AI** [15] | P | N | N | N | N | **Y** scorers, sandboxes, epochs + stderr | **Y** | P (no documented PR-gate; DIY from logs, per third-party review) | N | Y | Y | N | Y pip | MIT |
| **Terminal-Bench / Harbor** [16] | P | N | N | N | N | **Y** (task tests) | **Y** (runs Claude Code, Codex, OpenHands…) | P | N | Y (containers) | Y | N | Y `uv tool install harbor` | Apache-2.0 |
| **SWE-bench** [17] | N | N | N | N | N | **Y** (test-verified resolve) | **Y** | N | N | Y | n/a | N | heavy (Docker) | MIT (not re-verified) |
| **RouteLLM** [18] | N | N | N | N | N | N | P (router benchmarks) | N | N | Y | n/a | P (routing) | P | Apache-2.0 |
| **Code Context Engine (CCE)** [19] | P (savings claims) | N | N | N | N | N | P (own FastAPI benchmark, 94% claim — vendor claim) | N | N | Y local MCP | Y (Claude Code, Codex, Copilot, Cursor, Gemini) | N | Y `uvx … cce init` | MIT |
| **RTK** [20] | P (`rtk gain`, bytes/4 estimate) | N | N (claims proxy preserves cache) | N | N | N | P (pipeline benchmarks by authors) | N | N | Y | Y (many agents) | P (`rtk discover`) | Y | Apache-2.0 CLI + BUSL-1.1 engine/proxy |
| **LLMLingua** [21] | N | N | N | N | N | N | P (research) | N | N | Y | n/a | N | pip | MIT |
| **Context Lens** (larsderidder) [22] | Y | **Y** composition treemap (system, tool defs, history, tool results, thinking, images), turn diffs, findings (large tool results, unused tools, compaction) | P | Y | P (findings) | N | N | N | N | Y local proxy | **Y** (Claude Code, Codex, Gemini CLI, Cline, Aider, Pi…) — Hermes not listed | P | Y (proxy env var) | Not read (?) |
| **token-inspectour** [23] | Y | **Y** per-file attribution (CLAUDE.md chain, skills, MCP, memory, harness); uses Anthropic `count_tokens`; total = server `usage`; unattributed shown | Y (cache split) | Y (per MCP server) | P | N | N | N | ? | Y local proxy | N (Claude Code) | N | node proxy | ? |
| **cost-xray** (tigerless-labs) [24] | Y | **Y** wire-capture; estimator (tiktoken) + calibration so total equals provider `usage`, split between sources approximate; per-call cost | Y (fresh / read / write $ per source) | Y (unused-MCP waste) | P | N | N | N | ? | Y local | Claude Code + Codex | P | ? | ? |
| **session-devtools** [25] | Y | **Y** per-chunk attribution via local MITM proxy; call diff; sub-agent trace | ? | P | N | N | N | N | ? | Y local (proxy writes `~/.claude/settings.json`) | N (Claude Code) | N | ? | ? |
| **ContextSpy** [26] | Y | **Y** classifier (system, tool defs, history, tool results, file contents) | Y (cache read/creation) | Y per-tool | N | N | N | N | ? | Y local proxy | Y (Copilot, Claude, opencode, SDK) | N | proxy + CA cert | ? |
| **ai-agent-profiler** [27] | Y | P (context composition, message-stack split) | Y | P | N | N | N | N | ? | Y (secret redaction) | proxy | P (insights) | ? | ? |
| **contextflame** [28] | Y | Y (flamegraph; tools/files; duplicates) | ? | Y | N | N | N | N | ? | Y | Claude Code | P | ? | ? |
| **MCP schema weighers**: mcpweigh [29], mcp-bloat [30], mcp-context-cost [31], agent-context-cost [32], mcp-token-analyzer [33] | N | N (static schema size only) | P (mcpweigh models cached vs uncached cost) | **Y** (mcpweigh: 8 clients incl. Codex, OpenCode; **CI `--budget`**) | **Y** (duplicates, bloat; agent-context-cost audits CLAUDE.md/skills/rules/memory, offline, names & sizes only) | N | N | **P** (CI token budget / snapshot diff) | N | Y offline | Y | Y (exact edit/command) | Y `npx` | mixed (not all read) |
| **RepoGauge / agent-evals (preetdhaliwal) / Stet** [34] | Y | N | P | N | N | **Y** (own-repo / SWE-bench Verified; cost per resolved instance, failed attempts included) | **Y** | **P** (RepoGauge: "rerun next month and diff") | N | Y | Y (OpenCode, Claude Code, Codex CLI…) | N | ? | ? |

Footnote sources (all retrieved 2026-12-11):
[1] https://hermes-agent.nousresearch.com/marketplace/token-lens ; https://github.com/patrickluvsoj/hermes-token-lens (created 2026-06-12; 8 stars) ; https://hermeswatcher.com/plugins/token-lens (in catalog 2026-10-23, updated 2026-12-09) ; https://www.psuzuki.com/projects/token-lens
[2] https://hermes-agent.nousresearch.com/marketplace/session-lens (v0.55.1, MIT, verified on Hermes 0.23.3)
[3] https://hermes-agent.nousresearch.com/marketplace/plan-usage (MIT, requires Hermes ≥0.23.0)
[4] https://hermes-agent.nousresearch.com/docs/reference/cli-commands?format=full ; PR https://github.com/NousResearch/hermes-agent/pull/35276
[5] https://github.com/ryoppippi/ccusage (README now lists Hermes Agent, OpenClaw, OpenCode, Codex; MIT; ~19.8k stars)
[6] https://github.com/grafana/agento11y (Apache-2.0; created 2026-03-31; "For Hermes, use its separate Python plugin guide. The shared launcher does not support Hermes.")
[7] https://langfuse.com/docs/observability/features/token-and-cost-tracking ; https://langfuse.com/handbook/chapters/open-source
[8] https://www.langchain.com/pricing ; https://docs.langchain.com/langsmith/trace-claude-code ; https://docs.langchain.com/langsmith/coding-agents
[9] https://github.com/Arize-ai/phoenix (licence shown "Other")
[10] https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/ ; https://github.com/open-telemetry/semantic-conventions-genai/releases (v0.1.0, 21 Nov, rename cache_creation→cache_write) ; https://raw.githubusercontent.com/open-telemetry/semantic-conventions-genai/main/docs/gen-ai/openai.md (Status: Development)
[11] https://www.mintlify.com/blog/mintlify-acquires-helicone (2026-03-03)
[12] https://github.com/berriai/litellm/blob/main/LICENSE
[13] https://github.com/agentops-ai/agentops
[14] https://openai.com/index/openai-to-acquire-promptfoo/ (2026-03-09) ; https://www.evalshift.dev/blog/promptfoo-alternatives (third-party, 2026-11-12/17; MIT, v0.125.1)
[15] same evalshift page (third party; MIT, 0.3.289, 2026-11-10) — Inspect's own docs not fetched
[16] https://github.com/harbor-framework/harbor (Apache-2.0, ~8k stars)
[17] not fetched this session — licence/capability from prior knowledge: **unverified**
[18] https://github.com/lm-sys/routellm
[19] https://github.com/elara-labs/code-context-engine (MIT)
[20] https://github.com/rtk-ai/rtk ; https://www.rtk-ai.app/docs/resources/editions/
[21] https://github.com/microsoft/LLMLingua (MIT)
[22] https://github.com/larsderidder/context-lens
[23] https://github.com/itIsJim/token-inspectour
[24] https://github.com/tigerless-labs/cost-xray
[25] https://github.com/tony-shi/session-devtools
[26] https://github.com/RimantasZ/contextspy/blob/main/SPEC.md
[27] https://github.com/rguiu/ai-agent-profiler
[28] https://github.com/jcgs2503/contextflame
[29] https://github.com/mcpweigh/mcpweigh (and https://github.com/Yi-111-a/mcpweigh — two repos, same name)
[30] https://github.com/pranayasharma/mcp-bloat
[31] https://github.com/athakur3/mcp-context-cost
[32] https://github.com/GroMarketing/agent-context-cost
[33] https://github.com/tjhop/mcp-token-analyzer
[34] https://repogauge.org/ ; https://evals.preetdhaliwal.dev/ ; https://www.stet.sh/blog/cost-per-successful-task

### Answers to decision questions 1, 2 and 4

**Q1 — Per-request breakdown of where context comes from?** **Yes, many.**
- Hermes: Token Lens [1] — per-call, hook-based, content-free (token counts only; history import reads text), categories incl. skills/memory/per-MCP schemas; exact billed totals, **estimated split** (chars-based estimator rescaled per call; author notes estimator drift 10–15%, and ~2× overestimate once, absorbed by calibration). Local. Session Lens [2] covers prompt weight/cache health. Core `hermes prompt-size` [4] gives offline byte split of the fixed prefix (bytes, not tokens).
- Claude Code: token-inspectour [23] (uses `count_tokens`, closest to exact; sums reconciled to `usage`), cost-xray [24] (estimator + proportional calibration; split approximate, total exact), session-devtools [25], Context Lens [22]; built-in `/context` is cited by users (Claude Code #59650 pastes its output). **Caveat:** all of these except hooks-based Token Lens need a local MITM/forward proxy that sees request bodies (content visible locally), i.e. not "metadata-only" by construction.
- Codex: Context Lens [22], cost-xray [24]. OpenCode: ContextSpy [26], mcpweigh config discovery [29]. OpenClaw: none found (ccusage covers usage only).
- Nobody has an exact tokenizer for Claude; cost-xray states this explicitly [24]. Only `count_tokens` differencing is exact-ish.
- **Hermes-specific remaining gap:** Token Lens is a single-author plugin (8 stars). Its precision is estimated-then-calibrated — same method TokenScope plans.

**Q2 — Token/cost linked to independently verified success + CI regression gating for agent configs?** **Partially, by composition of separate tools; no single tool found.**
- Harbor/Terminal-Bench [16] and Inspect [15] and SWE-bench [17] verify outcomes; Promptfoo [14] gates in CI (exit code, threshold, GitHub Action) and has `cost`/`latency` assertions; Langfuse/LangSmith [7][8] attach scores to traces; RepoGauge, preetdhaliwal's agent-evals and Stet [34] compute **cost per resolved instance with failed attempts included** and warn about warm-cache comparisons and about the metric rewarding give-up behaviour (Stet blog: cheap setup ranked #1 on cost-per-success while losing quality).
- None links *live* per-request composition + cache attribution to those outcomes, and none targets "a Hermes config change" as the unit. That is TokenScope's open lane — but RepoGauge and agent-evals are the nearest and should be read in detail before building (not done here).

**Q4 — Hermes plugin catalog submission** (https://hermes-agent.nousresearch.com/docs/developer-guide/plugins/catalog-submission, retrieved 2026-12-11):
- Public https repo; loadable plugin at the pinned commit (`plugin.yaml` + entrypoint e.g. `__init__.py`, `dashboard/manifest.json`, `desktop/plugin.js`, `plugin.json`).
- Run `hermes plugins validate /path --install-deps` locally (manifest, `requires_hermes`, capabilities match registration, dependencies vs core constraints, security scan, desktop-surface and no-core-override checks).
- Open a PR to `NousResearch/hermes-agent` adding one file `plugin-catalog/<name>.yaml`; pin full 40-char `sha`; quote `version`; PR description must state what it does, surfaces used, and risky-behaviour disclosure (rule 13); screenshots for UI.
- Human-reviewed and merged; no self-serve registry. Rules that matter for TokenScope: exact SHA pin (rule 2); **no self-updating code** (3); **owner or major contributor only** (5); declared capabilities must match (6); security scan (`dangerous` fails) (7); public surfaces only — hooks/`register_*`, **no runtime override of core** (9); credentials only via `get_secret` (11); telemetry opt-in (13); `requires_hermes` as SemVer floor (14); no compiled binaries/pyc (17); a fork of a listed plugin is declined unless materially different (16).
- **Direct implication:** Token Lens is already listed (rule 16 "one listing per plugin lineage" concerns forks, not independent plugins, so a separately built TokenScope is not blocked, but it will be judged next to Token Lens). Python stdlib + SQLite helps rules 10/17. Plugin dashboards must follow rule 8/9 (SDK-only).
- Catalog scale evidence: Token Lens "in the catalog 2026-10-23" [1]; Marketplace announced ~2026-11-05 (https://ohrenlab.com/news/2026-11-05-hermes-marketplace-plugins-skills/, secondary source).

## (b) Demand evidence (GitHub issues, all public; dates = creation date unless noted; retrieved 2026-12-11)

Strength: these are users with stakes (money, quota) describing the pain and in many cases hand-rolling local-log analysis. No evidence of anyone *paying* for a profiler (category 1/2 evidence **not found**). Counts are of distinct issues I located, not a census.

**Hermes Agent — 10 issues → RECURRING THEME (fixed overhead, tool schemas, cache misses, no visibility)**
1. #4379 (2026-04-01, closed) 73% of each call fixed overhead, ~13.9k tokens; reporter built a dashboard — https://github.com/NousResearch/hermes-agent/issues/4379
2. #13983 (closed cannot-reproduce 2026-09-20) "16K tokens by default"; thread shows tool schemas dominate, 98% cache hit after turn 1 — https://github.com/NousResearch/hermes-agent/issues/13983
3. #20880 (2026-05-06) tools schema not cache-controlled; ~70% input overhead; later comments measure a 17× intra-turn cache-miss regression from 45 days of logs — https://github.com/NousResearch/hermes-agent/issues/20880
4. #57044 (2026-07-02, open) core tool schemas ~15k tokens every request; proposes schema linting/budget in CI — https://github.com/NousResearch/hermes-agent/issues/57044
5. #64876 RFC reduce fixed context ~30k→8k chars (skills router 17k chars) — https://github.com/NousResearch/hermes-agent/issues/64876
6. #66473 MCP smart loading; 18+ servers → hundreds of schemas every call — https://github.com/NousResearch/hermes-agent/issues/66473
7. #94222 (2026-08-24, open) user cost +58% vs Reasonix on same task; asks for cache-hit visibility — https://github.com/NousResearch/hermes-agent/issues/94222
8. #25322 background review agent busts prompt cache — https://github.com/NousResearch/hermes-agent/issues/25322
9. #68489 cache-first context management request — https://github.com/NousResearch/hermes-agent/issues/68489
10. #45686 RFC dual-session for 99% cache hit — https://github.com/NousResearch/hermes-agent/issues/45686
- **Counter-evidence:** Hermes maintainers responded with tool-schema deferral (`tools/tool_search.py`, default on per maintainer comment 2026-09-20 on #13983) and `hermes prompt-size`. The core is absorbing the cheap fixes; remaining value is attribution on *live* sessions and cache-bust diagnosis.

**Claude Code — MCP/context overhead, 8 issues → RECURRING** (many closed as duplicates)
#3406 (2025-07-12) https://github.com/anthropics/claude-code/issues/3406 ; #11364 (2025-11-10) …/11364 ; #16307 (2026-01-05) …/16307 ; #40314 (2026-03-28, 120k tokens upfront) …/40314 ; #42452 (2026-04-02, ~24k initial) …/42452 ; #47645 (2026-04-13, 14%) …/47645 ; #59650 (2026-05-16, deferred schemas inflate cache reads; asks `/context` to surface unused tool definitions) …/59650 ; #110958 (2026-11-18, open) …/110958.

**Claude Code — usage-limit drain + "can't tell what consumed it", 8+ issues, Sep–Nov 2026 → STRONG RECURRING** 
#97398 (~Sep 26) …/97398 ; #100746 (2026-10-09; reporter attributes ~2.3× cost-per-cache-read to cache busts after a deferred-tool-list change) …/100746 ; #102667 (2026-10-16) …/102667 ; #105122 (2026-10-26) …/105122 ; #105240 (2026-10-26; support "do not have access to request/token history") …/105240 ; #105352 (comments Nov 5–12: "percentage-only usage meter makes it impossible for subscribers to distinguish these explanations") …/105352 ; #108272 (2026-11-08) …/108272 ; #108534 (2026-11 ) …/108534. Nearly every reporter analyses `~/.claude/projects` transcripts by hand.
- **Caveat:** several are about server-side metering, which no local profiler can fix. A local ledger *can* produce evidence (token volume vs meter %) — which these users are manually building.

**Codex CLI — 4:** #44305 context snowballing, 12.4M input tokens in 84 requests, duplicate tool calls (Sep 2026) https://github.com/openai/codex/issues/44305 ; #44884 (2026-09-11) 4B tokens/32k requests, Pro 20× weekly allowance in ~1 day …/44884 ; #47885 mid-turn cache loss, 30 days/100k requests measured …/47885 ; #66208 0.174.0 cache misses 3.6%→23.9% …/66208.

**OpenClaw — 4 (cache misses draining subscription quota):** #84110 (2026-05-19) https://github.com/openclaw/openclaw/issues/84110 ; #138041 196M raw input tokens in 10.5h, compaction trigger in bytes not tokens …/138041 ; #202372 gpt-6.2 `instructions` never cached …/202372 ; #206421 managed app-server relay breaks cache tail, "drains ChatGPT plan limits fast" …/206421.

**OpenCode — 2, weak:** #50258 (2026-09-21) provider upstream drops cache, ~57% of bill wasted https://github.com/anomalyco/opencode/issues/50258 ; #58175 cache collapse — **author later corrected: own plugin changed the system prompt every turn** (one-off; but a good example of a bust a prefix-diff tool would have caught) https://github.com/anomalyco/opencode/issues/58175.

**Pattern read (inference):** recurring themes = (i) fixed prefix/tool-schema weight, (ii) prompt-cache busts after harmless-looking changes (tool list change, injected reminder, system-prompt rewrite, relay), (iii) subscription quota drain with no per-request visibility. Users already do multi-week analyses from local logs with ad-hoc scripts — a sign of unmet need and also of a DIY-capable, low-WTP audience. **Not evidenced:** willingness to pay; cost-per-verified-success demand from individual users.

## (c) Build / integrate / reuse / avoid for TokenScope

| Item | Recommendation | Why |
|---|---|---|
| Composition breakdown (system/tools/history/results) | **AVOID as headline; build only if cheaper than integrating; otherwise interoperate.** | 7+ tools already; Token Lens in-catalog for Hermes. Do cache-**bust diagnosis** (prefix-hash diff between consecutive calls: which segment changed) instead — evidence in #20880, #25322, #100746, #66208, #58175, #206421 shows busts are the expensive, repeated, poorly-tooled problem. I did not find a tool that does this as its main feature (ContextSpy/session-devtools do diffs but inside proxy products). |
| Estimation method | **REUSE the calibrate-to-billed-total approach** (same as Token Lens/cost-xray); label exact vs estimated; no content storage. | Keeps metadata-only claim; avoids MITM. Don't claim exact tokenisation for Claude. |
| Config audit (MCP/skills/tool schemas) | **REUSE/INTEGRATE** `hermes prompt-size --json` + mcpweigh-style budget check; **don't rebuild** a schema weigher. Add Hermes-specific rules only. | Core + 5 OSS tools cover it. |
| Usage/cost totals, subscription windows | **INTEGRATE** ccusage JSON (Hermes supported) and Hermes core usage; **leave** quotas to Plan Usage/Session Lens. | Duplicate otherwise. |
| Export | **BUILD** OTel GenAI export using `gen_ai.usage.input_tokens` (inclusive of cache) + `cache_read.input_tokens` + `cache_write.input_tokens` (not `cache_creation`) — note spec is **Development** status and renamed 2026-11-21; version-pin and document. Langfuse normalises OTel by subtracting cache from input [7]. | Lets Langfuse/Grafana/Phoenix be the UI. |
| Outcome-linked efficiency (cost per verified success, paired runs, cold/warm cache regimes, failures included, CI gate) | **BUILD — this is the wedge.** Use Harbor/Inspect/Promptfoo as *verifiers/runners*, not competitors: ingest their pass/fail, join to TokenScope ledger by run id. Report both success rate and cost-per-success with CIs; guard against the "give-up wins" artefact (Stet) and warm-cache artefacts. | Only piece with no found occupant. |
| CI regression gate | **BUILD thin**: a `tokenscope check` that fails on (a) fixed-prefix tokens up, (b) cache-hit down, (c) paired success down / cost-per-success up beyond threshold. mcpweigh already gates schema size; Promptfoo gates evals — position as the join. | |
| Router, compressor, gateway | **AVOID.** RouteLLM, LiteLLM, RTK, CCE, LLMLingua are interventions; treat as separately identified treatment arms, never pool savings claims. RTK licence note: engine/proxy BUSL-1.1 — only the `rtk-oss` edition is Apache-only. | |
| Dashboard UI | **AVOID duplicating** Session Lens/Token Lens; CLI + export first. | |
| Hermes marketplace | **DO**, via the PR flow above; read Token Lens's PR/disclosure as a template (its disclosure wording is accepted precedent). Needs hooks-only, no core patching, no self-update, opt-in telemetry. | |
| Cross-agent | Low priority; ccusage/Context Lens/cost-xray/Grafana already cross-agent. Keep Hermes-first, ingest-only adapters later. | |

## (d) Is "evidence-backed agent performance optimisation tied to verified task outcomes" still differentiated?

**Partly — only the outcome-join layer; the surrounding framing is not.**
- *Not differentiated:* "where do my tokens go" (Token Lens, Context Lens, cost-xray, token-inspectour, ContextSpy, session-devtools, ai-agent-profiler, contextflame), "audit my MCP/config" (mcpweigh, mcp-bloat, mcp-context-cost, agent-context-cost, Token Lens detectors, `hermes prompt-size`), "optimisation suggestions with predicted vs observed" (Token Lens "acted-on tracking" is a weak version), and generic "cost per resolved issue" (blog posts, Stet, agent-evals, RepoGauge — the concept is published and criticised).
- *Still apparently open (not proven empty):* a tool that takes a user's **own agent config change** and returns paired, cache-regime-controlled, outcome-verified cost-per-success with a CI gate, joined to per-request composition/cache evidence from live sessions. Nearest: RepoGauge, agent-evals, Promptfoo+Langfuse DIY. I did not read RepoGauge/agent-evals docs in depth, nor Inspect's own docs — check these before committing.
- *Risk:* Token Lens author or Langfuse could add outcome scoring cheaply; Hermes core is absorbing basics. Window is months, not years (inference).

## Corrections to docs/competitive-analysis.md (2026-12-01)
- Missing: Hermes Token Lens; the whole proxy-based composition family; MCP schema weighers; Hermes core `prompt-size` + default tool-schema deferral.
- "Session Lens … compare exact attribution methods before claiming any gap" — Session Lens uses recorded result length ÷ 4 for tool-result weight; Token Lens is the real attribution competitor.
- Helicone is in maintenance mode (since 2026-03-03); Promptfoo owned by OpenAI (2026-03-09) but MIT/still releasing as of 2026-11 per a third-party review.
- OTel cache attribute renamed `cache_creation`→`cache_write` in genai v0.1.0 (2026-11-21); status Development.

## Open questions / unverified
- Token Lens licence; Context Lens, token-inspectour, cost-xray, session-devtools, ContextSpy licences — not read (marked ?).
- Subscription (Claude Pro/Max, ChatGPT) support in the context-attribution tools: unknown.
- SWE-bench, Inspect AI primary docs, Langfuse GitHub licence file, Phoenix licence text: not fetched directly (third-party/secondary or "Other").
- Whether OpenClaw has any native composition tool: not found, not exhaustively searched.
- Willingness to pay: no evidence found (no pricing for any of the OSS profilers; LangSmith Plus $39/seat/mo is the only paid comparator, for tracing generally).
- Fetch count ≈ 26 calls (searches + extracts), under the 40 cap.
