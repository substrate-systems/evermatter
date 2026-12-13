## 1. Bound scoring

- [x] 1.1 Admit on reserve plus delivery in both paths; start a background load for a cold reranker and defer; record a failed load and back off 60 s.
- [x] 1.2 Score warm reranks in abandonable batches through the bounded call; let its outcomes pass `rerank_batch`; cap the projected prefix under a budget.
- [x] 1.3 Mark a due rerank that did not run as degraded in both paths (projected `degraded_components`).
- [x] 1.4 Verify a cold model, a failed load, a late scorer in each path, a busy slot, a scorer failure, an unbudgeted call, the degraded marker on a default response, cache exclusion and unchanged order on success.

## 2. Attribute CPU

- [x] 2.1 Share a task snapshot per second, take an exit snapshot at 10 s, and record bounded deltas, shared marks and the residual.
- [x] 2.2 Verify attribution, an exited helper thread, a reused id, partial coverage, content-private logging and the ledger chain.

## 3. Smaller budget gaps

- [x] 3.1 Peek the writer resolver cache with a 100 ms timed acquire.
- [x] 3.2 Report a due list lost to a non-budget error as unavailable.
- [x] 3.3 Name the stopping lane on catalogue deadline stops; hold the candidate-window stage name in one constant.

## 4. Delivery

- [x] 4.1 Run the scoped tests, the privacy gate and the strict specification gate.
