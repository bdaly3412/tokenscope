# Architecture decisions

**Boundary.** TokenScope is a consumer of execution metadata, not a provider proxy. The Hermes observer and dashboard are separate drop-ins. Normal observation must neither wrap the provider nor transform a tool result. Hermes owns sessions, permissions, cache assembly, credentials and billing integrations. CCE owns code retrieval. No network service is required by the analysis library.

**Units.** A request attempt is a resource expenditure; a session is a container, not evidence of task success. Auxiliary calls and failed attempts matter. Prefer provider-complete counters; do not add session summaries to request counters. A cache read can be a subset of input, and reasoning a subset of output. Do not add Anthropic disjoint input categories using OpenAI subset semantics. Preserve unknowns. Per-success measures require a trustworthy outcome denominator; zero successes does not mean zero cost.

**Storage.** Profile-local SQLite ledger → read-only reporting → Hermes dashboard. Record no raw prompts by default. Never aggregate profiles just because a filesystem path is readable. Provider pricing, quotas and outcomes are independent evidence streams, not proxies for each other.

**Offline laboratory.** `lab.analysis` consumes ordered HMAC identities and externally supplied estimates. Repeated appearances at distinct physical positions count; transport wrappers must not be submitted twice. Historical exposure is not avoidable cost. Forecast = most recent contribution × median supplied remaining steps, conditional on unchanged retention, not a trained lifetime model. Net token-equivalents require a supplied aggregate penalty. No automatic eviction or evidence of irrelevance. `lab.artifacts` is opt-in and not called from production hooks. It uses scope-bound HMAC addressing, prepared queries, byte-exact recovery and bounded excerpts. Structured formats abstain rather than silently flatten semantics. The trusted caller, not a model argument, selects the scope/key and enforces permission.

**Routing.** Recommendations compare only permitted, capable candidates with known budget headroom and enough outcomes. Manual selections take precedence. No switching, budget termination or shell execution. Defer statistical training and active enforcement.

**Evidence.** Isolated hook dispatch, simulated providers, offline fixtures and real provider reports are separate evidence classes. Do not derive a production saving or quality claim from excerpt size. See core.md, dashboard.md and implementation-plan.md for concrete coverage and release gates.
