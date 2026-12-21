# Round trips and cumulative exposure

`tokenscope tools --round-trips` answers a question result size cannot: what happened to the context *after* a tool
returned. A 50-token result still needs a model call to read it, and that call re-sends the whole conversation.

```
tokenscope tools --days 7 --round-trips          # add --json for the `round_trips` object
```

The same figures are in the standalone dashboard under **Tool exposure**. Nothing here calls a model or reads message text into
the ledger; it joins recorded tool-result sizes and times to recorded calls.

## What each figure is

| Figure | Kind | How |
|---|---|---|
| Follow-up calls, and their input | **observed** | the first main call of the same session that starts after the result came back; its tokens are the provider's. The share counts only sessions with recorded results, so sources without them do not dilute it |
| Join coverage | **observed** | results matched to such a call / all results. Unmatched ones are counted (`results_without_later_call`, `results_without_session`) |
| Cumulative exposure | **estimated** | result size (chars/4) added to every later call until a recorded compaction boundary |
| Exposure as cache read / write / fresh | **estimated** | a result's first call takes that call's uncached part first (new text cannot be read from cache); retained results share the rest. `split_unknown` when the call did not report it |
| Batching ceiling | **inferred upper bound** | see below |

Rules that keep the estimate honest:

- **Never more than was sent.** If the retained estimate exceeds a call's reported input, it is scaled down to fit, and
  stays down: removed text does not come back by itself. `calls_capped` counts how often. This differs from the older
  `reread_tokens` column, which is size x later turns with no cap and can exceed total usage.
- **No double counting.** When one call carries several results, the call is divided between them, so tools add up to
  the number of calls.
- **Unknown stays unknown.** A call without cache fields is counted in `calls_unknown_usage` or `calls_unknown`, never
  priced as zero.
- **No causal claim.** "Ran after a result" is timing. The model may have made that call anyway.

## Batching candidates

A candidate run is three or more back-to-back calls, each carrying exactly one result of at most 500 estimated tokens
from the same tool. A user turn, a plain answer, a parallel call, a large result or two results of identical size in a row
(polling, repeats) ends the run.

The ceiling is the prompt re-sent by every call of the run except the last, in weighted units. New content is left out,
because one batched command would still bring it in. Output is left out too. It bounds the **detected runs only**:
mixed-tool and two-step sequences are not detected, so it does not bound batching in general. When a candidate call did
not report cache fields, `ceiling_units` is null and `known_units` holds the part that is known.

**It is not a saving.** Whether a step needed the previous answer is not recorded, and dependent steps cannot be batched.
Polling with changing output, retries and edit-test loops can also look like candidates.
`optimise` therefore reports it under R15 as an experiment to run, and only when there are at least 10 runs in 3 sessions
worth 1% of the window's weighted units. If your newest completed experiment with a `"kind": "batch"` arm found a quality
cost or a higher cost, the finding drops to an observation and says so. An inconclusive one does not count against it.

## Testing it

Use [`compress-experiment`](compress-experiment.md) with `"kind": "batch"` on the batching arm. The report shows, per
attempt and including failed attempts: calls, failed calls, fresh input, cache reads, cache writes, output and wall time.
Cost per success divides **all** units spent by accepted tasks and is undefined when none passed. A batch arm that made no
fewer calls than the baseline is never recommended: the batching did not happen.

`benchmarks/batching.py` runs that path end to end with a scripted agent: 24 tasks, 3 blocks, warm and cold cache,
**0 model calls**. Results in [`benchmarks/reports/batching.json`](../benchmarks/reports/batching.json):

| Task type | Arm | Calls per attempt | Passed | Cost ratio, warm | Cost ratio, cold | Recommended |
|---|---|---|---|---|---|---|
| independent lookups | batch | 5.5 -> 2.0 | 36/36 | 0.809 | 0.381 | yes |
| dependent lookups | batch (stays sequential) | 5.5 -> 5.5 | 36/36 | 1.000 | 1.000 | no |
| dependent lookups | batch everything | 5.5 -> 2.0 | **0/36** | 0.809 | 0.381 | **no: quality cost** |

These ratios follow from the fixture's assumed sizes (20,000-token prefix, 120-token results). They show that the pipeline
recovers a known answer and rejects a cheaper arm that fails. **They say nothing about what a real model would save.**
They do show why the cache condition must be stated: with these assumed sizes, the same cut in calls is worth three times
as much when nothing is cached, and a real agent sits near the warm end.

## Limits

- Tool results exist for Hermes and Claude Code only. Codex, OpenCode and OTLP calls appear in no tool figure.
- chars/4 is rough for code and non-English text.
- System instructions, skill text and tool definitions are not separated from the rest of the prompt.
- Delegated child sessions are measured as their own sessions; exposure is not carried across the parent boundary.
- The Claude Code join uses the same rule but has only been checked on synthetic data, not on a real ledger.
- The compaction point comes from counting assistant turns, which can differ slightly from recorded calls.
- Truncation or summarising without a recorded boundary is only seen through the input cap.
- A profile's figures are shares of its own use. Do not rank profiles that do different work.
