## Why

On 2026-11-28 the store-mode migration moved the whole body of every save onto the collection store thread. Routing sends each store-mode write to that thread, and the write's leaf then runs there from its first read to its last piece of advice. The store thread became a wide mutation boundary again. This undid `shorten-mutation-critical-section`, which kept validation and model loading outside the boundary so that only the commit held it.

Two phases of each save now scale with the vault and run on the store thread: the corpus context and the records routing. Saves queue behind each other, so one slow save delays every other save and every read that needs the store thread. The diagnosis of 2026-11-30 found that the time of a slow save goes to work before and after its commit transaction, not to the transaction.

The goal is a save that answers within about a second, and checks that stay fast as the vault grows to the load target of the store load drill (20,000 pages and a hub that 10,000 pages link to).

## What Changes

- **Split each store-mode save.** The preflight runs on the request worker, over one read snapshot that refuses writes. It covers routing, the guarded read, registries, corpus context, page states, unit references, the relationship proof, the contract evaluation and the validity stamp. One short commit unit runs on the store thread: the boundary, the stamp check, source closure, the manifest, the creation lock, the commit transaction, the generation bump and the outcome record.
- **Hand a moved revision back to the worker.** The commit unit never revalidates. It returns the save to its worker, which revalidates at the new revision and resubmits until the answer budget runs out. The save then answers the retryable `COLLECTION_STORE_BASIS_MOVED` and keeps its input.
- **Key the validity stamp on canonical state.** The stamp keys on the store's append-only audit sequence, not on the derivation revision that every derivation batch moves. A soundness check gates this step (task 2.1).
- **Run advice off the store thread.** Every post-commit advisory step runs after the commit unit. At first it still arrives in the save reply. Whether advice that misses the answer budget may arrive later is the open question below.
- **Advance the corpus context by what changed, and build it off the store thread.** A preflight reads the pages changed since the context's audit sequence and applies the existing page delta. A cold build runs on a reader. A save that needs a cold context waits at most the answer budget, then answers `MUTATION_WARMING` and keeps its input.
- **Choose the split by a flag the leaf declares.** The writer lease never chooses it from a list of command names.
- **Measure first.** Stage S0 records the store thread's occupancy per request and per tick, and adds a write cell to the store load drill, so the "before" and the "after" use the same instrument.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `hosted-mutation-safety`: a store-mode save occupies the store thread only for its commit unit, its preflight reads one revision and never writes, a moved revision returns the save to its worker, a leaf declares the split, advice runs off the store thread, and the store thread's occupancy is recorded per take.
- `write-path-resilience`: the store-mode validity stamp covers only canonical inputs, the corpus context advances in proportion to what changed, and no preflight builds a corpus context on the store thread.

## Relation to other changes

- `keep-every-write-attempt` (branch `feat/keep-every-write-attempt`) answers every covered save within a budget of 1000 ms behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`. Today a store-mode save cannot meet that budget, because its preflight holds the store thread. This change makes the budget achievable and is a prerequisite for turning that switch on by default. It does not change that switch, its wire shape or its kept rows.
- `shorten-mutation-critical-section` states the narrow boundary for file mode. This change restores the same shape in store mode, with the store thread as the boundary.
- `accelerate-durable-write-acknowledgement` owns the result reference. Stage S3 delivers late advice through it.
- `one-write-pipeline` gives every leaf one plan function. Stage S4 uses it to move the remaining leaves.
- `bound-corpus-context-flight-join` bounds a join of a corpus build at 2.0 s. The join in this change obeys the smaller of that bound and the answer budget.
- `unify-durable-write-receipts` defines `COLLECTION_STORE_BASIS_MOVED`. This change uses the code and does not define it.
- The records-routing fix is a separate pull request on branch `perf/cheaper-saves-on-store-thread`. This change does not duplicate it.

## Impact

- **Code.**
  - `writer_lease.py`: `_attempt_store_write` chooses the split or the whole path.
  - `collection_store/runtime.py`: the store server's serve and run loops, `route`, `call_store_unit` and `read_beside`.
  - `semantic_writes.py`: `commit_existing`, `commit_creation`, the preflight and the post-commit advice.
  - `semantic_contract.py`: the store identity in the validity stamp and the corpus advance.
  - `vault_store/read.py`: one snapshot for the preflight.
  - `command_surface.py`: one boolean on `Command`, beside `busy_intake`.
- **Proof.** `.github/workflows/store-load-drill.yml` gains a write cell. `request_latency_contract.json` gains the bars of task 1.4.
- **Users.** A save answers in about a second and no longer waits behind other saves. Stages S1 and S2 change no reply content. A save whose revision keeps moving can now answer the retryable `COLLECTION_STORE_BASIS_MOVED`, and the 1% bar limits it. Stage S3 would change reply content.
- **Not in this change.** The records-routing fix, the answer budget and its switch (`keep-every-write-attempt`), and the speed of a cold corpus build.

## Open question for the operator

May advice that misses the answer budget arrive by reference or on the caller's next reply, not in the save reply? Agents would see this change, so it needs a real-model proof first.

- (a) Recommended: yes, behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`, with a real-model proof. The advice becomes a durable advice intent and is delivered through the result reference of `accelerate-durable-write-acknowledgement`.
- (b) No: the save reply keeps waiting for its advice, and the save answers later when advice is slow.

Stages S0, S1, S2 and S4 do not depend on the answer. Stage S3 waits for it.
