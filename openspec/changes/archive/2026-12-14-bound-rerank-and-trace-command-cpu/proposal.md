## Why

The ordinary search checks its remaining time before reranking. A cold model load, or even one scoring batch, can still take longer than the caller has left.
The projected search does not check the budget before reranking at all.
A cold model load plus scoring under load can take longer than the cold reserve allows.
The ledger shows how much CPU the process used, but not which threads ran while a command waited. A slow call cannot be attributed from the ledger alone.
Three smaller budget gaps remain on the same paths. They are listed under What Changes.

## What Changes

- Bound how long a budgeted search waits for the reranker, in both the ordinary and the projected path. Apply a complete score set, or keep the fused order and report the omission.
- Record the busiest other threads during slow local Linux commands. Keep the sample out of hosted and content-private logs.
- Bound the writer resolver snapshot's wait for the resolver lock when a request budget is active.
- A bootstrap due list that fails with an ordinary error after the deadline reports truncation. Today it silently drops the list.
- A catalogue-readiness refusal names the lane that waited, not `search`. The `semantic_units_candidate_window` stage name lives in one constant.

## Impact

The change covers ordinary and projected search, the bootstrap due list, the connector request budget and the call ledger.
A busy or cold reranker can leave a request in fused order. A budgeted projected search reranks only the same capped prefix as the ordinary search, so a candidate outside that prefix can no longer rise into the returned page; the quality effect is unmeasured. A rerank that was due but did not run now marks the response degraded. Unbudgeted search keeps its current ranking and loading; its only change is that a failed rerank now marks the response degraded.
The store package gets one agreed line: its thread marks itself as serving requests, for the CPU sample. Rollback of the request changes is independent of worker startup policy and installation.
