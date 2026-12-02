# Counterfactual comparison: task boundary as a configuration (design, not run)

Status: design only. No paired runs have been made, and no quota has been spent on this. It extends step 2, "Benchmark analysis", in [competitive-analysis.md](competitive-analysis.md#what-to-build-in-order).

## Why this matters

The comparison space so far varied **model choice** and **context compression**. Both keep the agent's responsibility fixed and change how much it is given or which model carries it. A principal developer at Axonify suggested a third axis: the **task boundary** itself. For a discrete task inside a larger workflow, compare these setups:

| Arm | Responsibility | Context | Tools |
| --- | --- | --- | --- |
| **A. Broad** (baseline) | The whole workflow, including this task | Full workflow context | General toolset |
| **B. Broad, compressed** | The same broad responsibility | Reduced or compressed context (for example CCE retrieval or summarisation) | General toolset |
| **C. Focused** | Only this task, handed off with an explicit contract | Only the task's inputs and acceptance criteria | Task-specific tools |

TokenScope must keep **B and C separate**. They are different strategies:

- **B uses less context for the same broad responsibility.** The agent still decides what matters, so a compression loss shows up as a quality loss.
- **C narrows what each agent is responsible for.** Someone has to define the boundary and the hand-off. That cost is part of the arm: the orchestrator's decomposition calls, the brief, and re-integration of the result.

Reporting C's per-agent tokens without the orchestration overhead would overstate its savings. Reporting B as "a focused agent" would hide the quality risk of compression.

## Measurement contract

- **Unit:** one discrete task with independent acceptance assertions (tests, a rubric checked by a different model or a human, or a deterministic checker). The task revision, model and version, toolset, prompts, pricing source and cache regime are pinned per arm.
- **Resource use per arm (TokenScope ledger):** all main and auxiliary calls, including failed attempts and retries. Input (cached and uncached), output, cache writes, reasoning, wall time and turns are each reported separately. For C, the decomposition and hand-off calls are counted inside the arm, as are any re-integration and verification calls.
- **Quality per arm:** pass rate on the independent assertions, plus defects found by review. Quality is reported next to cost, never folded into it.
- **Headline:** total comparable cost per **verified** success, with the success rate shown beside it. Zero successes means the ratio is undefined, not zero.
- **Design:** paired and order-balanced, with cache isolation between arms (cold and warm strata reported separately). Each arm runs enough repetitions to give an interval; arms are not pooled across model versions.
- **Labels:** every ledger row carries its arm (`boundary=broad|broad_compressed|focused`) and its role inside the arm (`orchestrate|work|integrate|verify`). These come from task bindings set by the trusted runner, never from model output.

## What the engine should surface

1. Per task type: cost and quality for A, B and C side by side, with intervals.
2. **Boundary effect** (C against A) and **compression effect** (B against A) as separate lines. Reporting C against B shows whether narrowing responsibility beats compressing context for that task type.
3. C's orchestration overhead as its own share, so it is visible when the overhead outweighs the per-agent saving, for example on small tasks.
4. A model-version dimension, so the result can flip as models improve. The suggestion's own caveat, that better models may change this, becomes a measured question rather than an assumption.

## What the live pilot can and cannot say

The all-profile pilot (2026-12-02 to 04) observes real work. Some of it already uses focused agents: specialist one-shots (`hermes -p coder`, `qa` and others) run as separate profiles with their own ledgers. That gives **descriptive** data: how much usage goes to orchestration and how much to focused work, per profile. It is **not** a counterfactual: the same task was never run with broad context, and live tasks have no independent quality assertions. Any causal claim waits for the paired benchmark above, which needs separate approval because it spends quota.
