## Reranking

Both search paths admit a budgeted rerank only when the remaining time covers the rerank reserve plus `DELIVERY_RESERVE_SECONDS`. The projected path gains the check it lacks today.

**Cold model.** A budgeted call never loads the model inside the request. A cold load alone can exceed the cold reserve.
When the reranker is not resident, the call starts one background load on a thread named `reranker-load`, if none is running. It then keeps the fused order with the outcome `{"decision": "deferred", "reason": "model_loading"}`. The response is marked degraded `reranker`, as the warming path already does, so the result is not cached. An unbudgeted call keeps today's synchronous load.
A failed background load is recorded with its error class. For the next 60 s, budgeted calls report rerank unavailable with today's reasons (`dependency_unavailable` for an import error, `runtime_failure` otherwise) instead of loading again. After that, one call may start a new load.

**Bounded scoring.** A warm, admitted call scores through `request_budget.bounded_blocking_call` on one process-wide slot. The work wait ends at the budget's remaining time less the delivery reserve.
The worker thread is named `rerank-scorer`. It gets only the query and detached passage strings: no request context, no store handle.
It scores in batches of 8 pairs and checks an abandon flag between batches. Batch padding can move float32 scores slightly, so equality with an unbudgeted rerank is defined on order, not on raw scores. The caller sets the flag when its wait ends, so scoring stops within one batch for a caller that has left.
Each batch takes the model gate on its own, so query encodes can interleave. Authorisation, score validation and ordering stay with the caller. Late scores are ignored.

**Outcomes.** These do not mix:
- The work wait ends: the call notes `rerank` truncated on the budget, keeps the fused order and does not cache the result (`_budget_yielded`).
- The slot is busy: the call waits for the slot no longer than the remaining time less reserve and delivery (`slot_seconds`). If the wait runs out, it keeps the fused order with the outcome `{"decision": "skipped", "reason": "reranker_busy"}` and the seconds the slot has been held. This is neither a budget outcome nor warming. It also appends `rerank` to `failed_out` (below), which already keeps the result out of the cache.
- Success: the call applies the order an unbudgeted rerank gives the same candidates.

**What the caller sees.** `rerank_outcome` reaches a response only on timing-enabled requests, so it cannot be the only marker.
A rerank that was due but did not run, because it was busy, its load failed, or its scorer failed, appends `rerank` to `failed_out`. The caller already surfaces that list as the response's `degraded` marker, distinct from `warming`, and never caches such a result.
A cold model reports `rerank` through `degraded_out` (warming), because the model really is loading. A budget truncation reports through the budget's truncated stages, as today.
The reason stays in `rerank_outcome` for timing-enabled requests. Today's ordinary-path scorer failure (`runtime_failure`, `dependency_unavailable`) gains the same `degraded` marker. Today no default response shows it.
The projected result gains the same channel: a `degraded_components` tuple beside `warming_components`, mapped by its caller to the same `degraded` marker. A projected scorer failure moves there; today it reads as warming.

**Projected path.** Under a budget, it scores the same capped prefix as the ordinary path (`rerank_candidate_limit`, 30 for a limit of 10) and keeps the fused order below it, so one reserve measures both. The outcome names the prefix size and the candidate count.
An unbudgeted projected search keeps scoring every fused candidate. Under a budget, a candidate outside the prefix can no longer rise into the returned page, so the cap can change the top results, not only the order below the prefix. Every connector call is budgeted, so this applies to every connector call. The ordinary path already makes that trade. The quality effect is unmeasured; the batch reports it as a known limit, not as proven parity.
`rerank_batch` lets the bounded call's timeout and busy outcomes propagate unchanged. It still wraps every other scorer error as `ProjectedLaneUnavailable`, and `projection_runtime` maps the outcomes as above.

## Command CPU

The source is the Linux task accounting that `thread_dump._cpu_seconds` reads: user plus system ticks and start time for each task under `/proc/self/task`.

**Cost bound.** One shared snapshot serves every invocation that starts within 1 s of it. A newer invocation refreshes it. A command whose wall time reaches 10 s takes one exit snapshot.
10 s sits above the typical duration of a tool call, so fast calls pay at most one directory read a second across the process. The snapshot runs on the command's worker thread, never on the event loop, and outside the ledger lock.

**Attribution.** Match tasks by native id and start time, so a reused id is never attributed.
The row reports:
- the window and its source;
- the command thread's CPU;
- the process CPU;
- up to six other threads with the largest positive deltas;
- a residual: process CPU less every matched thread, which covers exited and unmatched threads such as a finished `rerank-scorer`.

**Labels.** A label is the thread's name truncated before its first digit and capped at 32 characters, so per-run ids never enter the ledger. A thread that runs reads on a request's behalf is marked `shared`.
The collection-store thread registers itself so at start: one line in the store package, made only with the single-store owner's agreement.
Missing, changed or unreadable coverage reads as partial or unavailable, never as zero. An omitted tail is marked.
The sample describes CPU that overlapped the invocation. It does not prove that another thread delayed the request.
Skip sampling when the ledger is off or logging is content-private. A failed observation never changes the call's result.

## Smaller budget gaps

- `find._writer_resolver_snapshot` peeks the resolver cache with a timed acquire of 100 ms. A short hold by another cache peek still serves the cache. When a whole-vault build holds the lock, the writer takes the store or corpus route instead of waiting behind it. The span records `lock_busy`.
- The bootstrap due list reports any error that is not a budget stop as `unavailable`, before or after the deadline, distinct from an empty list. A budget stop stays truncated, as today.
- On a deadline stop, each `_raise_catalog_outcome` call site passes the lane whose gate stopped it, so the budget's truncated stages name that lane. A not-ready catalogue keeps today's warming refusal, and the refusal's shape does not change. One module constant holds the candidate-window stage name.

## Delivery

One pull request with a user note. The request changes roll back independently of startup policy and installation.
Verify the budget and the installed ledger after the service owner upgrades the worker.
