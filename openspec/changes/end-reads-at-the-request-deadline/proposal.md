## Why

A search could run past its request deadline while it waited on a slow read: a ranking query, the catalogue row fill or the dataset value lane. The contract let the budget bound only waiting and optional work, so a read that the answer needs had no deadline. The client had stopped listening before the reply left.

## What Changes

- A search stops its catalogue queries, its catalogue row fills and its waits for another request's fill at the request deadline. The dataset value lane stops between cards. A lane that has not started at the deadline is skipped.
- A stopped read that the answer needs ends the call with the retryable refusal `SEARCH_DEADLINE_REACHED`. Its message says that time ran out and tells the caller to narrow the search or retry after the wait. The call's budget names the stopped stage.
- A stopped read that the answer does not need leaves out that lane. The reply keeps the other lanes' results, says it is partial, and the budget names the lane.
- A search that a stopped read cut is never stored in the result cache.
- A search that ends before its deadline returns what it returned before.
- A read that began before the deadline and is not a catalogue query runs whole: the opening and pinning of snapshots, the readiness proof and a vector lane that is already running.

## Capabilities

### Modified Capabilities

- `connector-request-budget`: the request budget bounds a search's catalogue reads as well as its waits and optional stages. A search that a needed read cut ends with a refusal, the one exception to "the call is a success" for a budgeted response.

## Impact

The change touches the search path of `find` and `ask_memory`, the catalogue reads, the dataset value lane and the hot result cache. A caller that received a late reply now receives a refusal it can retry. Writes and audits keep their rules. The reference check that releases a reply keeps its existing behaviour.

This change archives after `bound-request-latency-across-surfaces`. That change rewrites the first sentence of the requirement "The Budget Bounds Waits, Never Canonical Commits" so that it no longer says the budget bounds "only" waiting and optional work. This change adds a requirement beside that sentence and does not rewrite it, so a second rewrite never overwrites the first. Until the other change archives, the canonical sentence still says "only" and this change's added requirement is the exception that it names.
