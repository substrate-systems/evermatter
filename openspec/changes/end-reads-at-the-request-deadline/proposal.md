## Why

A search could run past its request deadline while it waited on a slow read: a ranking query, the catalogue row fill, the dataset value lane, or the reference check on its reply. The contract let the budget bound only waiting and optional work, so a read the answer needs had no deadline. The client had stopped listening before the reply left.

## What Changes

- A search stops each of its reads at the request deadline.
- A stopped read that the answer needs ends the call with a refusal the caller can retry. The call's budget names the stopped stage.
- An optional lane that has not started at the deadline is skipped, and the reply names it.
- A reference check cut at the deadline withholds what it could not check, and the reply says that time ran out.
- A result whose budget names a skipped or truncated stage is never stored in the result cache.
- A search that ends before its deadline returns what it returned before.

## Capabilities

### Modified Capabilities

- `connector-request-budget`: the request budget bounds a search's reads as well as its waits and optional stages.

## Impact

The change touches the search path of `find` and `ask_memory`, the catalogue reads, the dataset value lane, the reference gate and the hot result cache. A caller that received a late reply now receives a refusal it can retry. Writes and audits keep their rules.

The requirement "The Budget Bounds Waits, Never Canonical Commits" keeps its text in this change. The active change `bound-request-latency-across-surfaces` already rewrites its first sentence, so this change adds requirements instead of a second rewrite.
