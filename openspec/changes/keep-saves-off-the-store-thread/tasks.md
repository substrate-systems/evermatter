## 1. S0: the instrument and the drill's write cell (D5, D6)

S0 lands and its "before" is recorded before S1 merges, so the before and the after use the same instrument.

- [ ] 1.1 Record one content-free occupancy record per take and per tick in the store server's `_serve` and `_run`: request id, execution mode, call site and seconds on the store thread. Start timing at the take, so queue wait stays separate.
- [ ] 1.2 Export the record through the existing metrics registry, as `exomem_boundary_hold_ms` is. Label it by execution mode and call site only, never by content.
- [ ] 1.3 Add a write cell to the store load drill (`.github/workflows/store-load-drill.yml`, read-only today). Run `observe`, `remember` and `edit` uncontended, then with 8 concurrent clients at half writer load, on the drill's generated vault (20,000 pages, 10,000-link hub).
- [ ] 1.4 Declare the bars as rows in `request_latency_contract.json`, provisional until S1 passes. Each row cites its requirement. The bars are:
  - store-thread seconds per save at or under about 1 s at p95;
  - `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell;
  - `COLLECTION_STORE_BASIS_MOVED` plus busy answers at or under 1% of saves;
  - zero corpus builds on the store thread;
  - a conflict cell (two saves of one title, two edits of one page) gives the same refusals as today.
- [ ] 1.5 Run the write cell on main with the new instrument and keep the result as the drill's artefact. Report each later comparison as the per-case difference with its confidence interval, on the same generated vault and host.

## 2. S1: split `observe`, `remember` and `edit` behind a switch (D1, D2, D3, D4)

- [ ] 2.1 **Gate: the canonical-stamp soundness check. S1 does not ship until it passes.** List every input that the contract verdict reads. Show that each is canonical page bytes, a registry, the parser version, or carries its own revision inside the stamp. Check `unit_edges.with_stored_facts` (stored relationships) and the media bindings (`media_bindings.py`, which keep their own revision). Prove it with a test that runs a derivation batch between the preflight and the commit and gets the verdict a fresh evaluation gets. If it fails, give derivation its own counter and key the stamp on that.
- [ ] 2.2 Add one boolean to `Command`, beside `busy_intake`, that a leaf sets when it supplies its commit as a unit. Make `_attempt_store_write` choose the split or the whole path from it, never from a list of command names.
- [ ] 2.3 Give `observe`, `remember` and `edit` their commit as a closure (`commit_existing`, `commit_creation`), with the preflight outside it.
- [ ] 2.4 Run the preflight beside the store thread: `read_beside(..., queue=False)`, page reads bound to the handle's transaction so everything reads one revision, and an empty unit that opens the writer when none is admitted. Never fall back to the store thread.
- [ ] 2.5 Run the commit unit through `call_store_unit`: boundary, stamp check, source closure, manifest, creation lock, the commit transaction, the generation bump and the outcome record. Confirm where the outcome record is written, and carry it in the unit.
- [ ] 2.6 Hand a moved revision back to the worker. The worker revalidates at the new revision and resubmits until W runs out. Then it answers `COLLECTION_STORE_BASIS_MOVED` and keeps the input. Test the stale-basis case and the livelock bound.
- [ ] 2.7 Key the validity stamp on the last audit sequence, with the registry revisions and the configuration entries (after 2.1).
- [ ] 2.8 Run the advice off the store thread, still inside the save reply. Make the steps that write (`take_advisory`, `promotions.record_page_write`) their own probe-only units that never wait.
- [ ] 2.9 Count corpus builds that start on the store thread (`_build_corpus_context_with_census` with `on_store_thread` true), without refusing them yet.
- [ ] 2.10 Ship the split behind one switch that restores the whole-leaf path. It defaults on only after the S1 bars hold in the drill. S4 removes it.
- [ ] 2.11 Records routing is not part of this change. Branch `perf/cheaper-saves-on-store-thread` carries it. Report the S1 "after" with that branch merged. If it has not merged, report the "after" with and without it.
- [ ] 2.12 Rerun the write cell and compare with 1.5. All bars of 1.4 hold, and the conflict cell matches today's refusals. Decide the user note for the pull request.

## 3. S2: fast checks (D1, D3)

- [ ] 3.1 Advance the corpus context from the audit delta: read the paths changed since the context's audit sequence from `store_audit`, then apply the existing page delta. A delta over `_PAGE_DELTA_LIMIT` pages, or a changed registry, overlay or policy input, falls back to the established reconcile or rebuild on the worker.
- [ ] 3.2 Make the vocabulary carrier advice probe the boundary once and never wait for it.
- [ ] 3.3 Move `prime_resolver_from_entries` out of the commit unit, to the worker after the commit.
- [ ] 3.4 Add sub-spans inside the preflight for the time that no span attributes today.
- [ ] 3.5 Find why the `config_changed` and `registry_not_live` corpus-cache misses fire, and fix the cause or record why it stays.
- [ ] 3.6 Rerun the write cell. If the warm preflight is not well under W at 20,000 pages, apply "what would change this design" in `design.md` before continuing.
- [ ] 3.7 Give the S1 and S2 results to `keep-every-write-attempt` as the evidence for its default. This change does not turn that switch on.

## 4. S3: advice past the budget by reference (D2)

Blocked on the operator's answer to the open question in `proposal.md`. Tasks 1 to 3 and 5 do not wait for it.

- [ ] 4.1 Record the operator's answer in `proposal.md`. If it is "no", mark 4.2 to 4.4 not applicable and close S3.
- [ ] 4.2 Write a durable advice intent in the commit transaction, as derivation intents are written. Drain it off the store thread and deliver it through the result reference of `accelerate-durable-write-acknowledgement`, or on the caller's next reply.
- [ ] 4.3 Prove the new replies on real models, with realistic and hostile inputs. State the cost and the question it answers, and wait for agreement before a run that costs a dollar or more.
- [ ] 4.4 Ship it behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`.

## 5. S4: the other leaves, the refusal, and the end of the whole-leaf path (D4, D6)

- [ ] 5.1 Move each remaining write leaf through the plan function of `one-write-pipeline`. Each declares the flag of 2.2.
- [ ] 5.2 Turn the counter of 2.9 into the `MUTATION_WARMING` refusal once no leaf prepares on the store thread.
- [ ] 5.3 Delete the whole-leaf path and the switch of 2.10.
- [ ] 5.4 Rerun the write cell and the conflict cell on the final shape.
- [ ] 5.5 Sync the deltas into `hosted-mutation-safety` and `write-path-resilience`, and archive this change with `openspec archive`. Run the strict gate before and after.
