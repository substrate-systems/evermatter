## 1. S0: the instrument, the served write harness and the bars (D6, D7)

S0 lands and its "before" is recorded before S1 merges, so the before and the after use the same instrument.

- [ ] 1.1 Record one content-free occupancy record per take and per tick in the store server's `_serve` and `_run`: request id, execution mode, call site and seconds on the store thread. Start timing at the take, so queue wait stays separate.
- [ ] 1.2 Add sub-spans inside the preflight for the time that no span attributes today.
- [ ] 1.3 Export the occupancy through the existing metrics registry, as `exomem_boundary_hold_ms` is. Export the WAL frames that open snapshots hold and the publications refused. Label by execution mode and call site only, never by content.
- [ ] 1.4 Build a served write harness. It drives saves through `StoreServer` and the governed save path, not through the leaf in process. It reads the switch of 2.13 per save, so that both arms interleave in one job from one fixed save script and each case pairs with its counterpart by index.
- [ ] 1.5 Add the cells to the store load drill (`.github/workflows/store-load-drill.yml`, read-only today): one uncontended, one contended, and one conflict cell. The fixed save script runs `observe`, `remember` and `edit`, a refresh commit, and an edit of a file that the store does not own. Run at least 200 saves per arm per cell. The generated vault has 20,000 pages, a 10,000-link hub and seeded Records collections. An overlay change lands mid-run. The contended cell is open-loop at the absolute rate of 3.8 saves per second, spread over 8 clients (derivation in `design.md`, D6).
- [ ] 1.6 Declare each bar as a new row in `request_latency_contract.json`, provisional until S1 passes. Each row cites its requirement. The values follow from one derivation in `design.md` (D6), so the bars cannot conflict:
  - mean store-thread seconds per save at or under 130 ms in each cell. It is the total store-thread seconds of the cell, ticks included, divided by the saves committed in it;
  - store-thread service time per save at or under 400 ms at p95 in the uncontended cell;
  - request queue wait at or under 600 ms at p95 in the contended cell (the unit's queue wait after S2);
  - contended save latency at or under 1000 ms at p95;
  - measured utilisation of the store thread in the contended cell, reported, so the arithmetic is checked against the run;
  - `ordinary-write-warm` p95 under 1000 ms, read in the uncontended cell;
  - `COLLECTION_STORE_BASIS_MOVED`, busy and `MUTATION_WARMING` answers at or under 1% of saves outside the overlay change window;
  - WAL frames that open snapshots hold at or under `CHECKPOINT_WAL_PAGES` at the end of each cell, and no more publication refusals than the other arm;
  - zero corpus builds or reconciles on the store thread;
  - the conflict cell gives the same refusals as today;
  - after S2: the share of saves that ran whole, by reason.
- [ ] 1.7 Run the harness on main with the new instrument and keep the result as the drill's artefact. Report each comparison as the per-case difference between paired arms with its bootstrap confidence interval. Name both runners for any comparison across dispatches, and claim no same host.

## 2. S1: make each phase cost O(delta) on the store thread, with no new concurrency model (D1, D2, D3)

- [ ] 2.1 **Gate: the soundness check. S1 does not ship until it passes.** List every input of the contract verdict and of the corpus context. Show that each is canonical and moved by a commit, covered by its own revision in the stamp, or read only at a revision where derivation has caught up. The list includes relationship-only and refresh-only commits, derived unit links (`graph_unit_links`, read by `unit_references.require_kept`), media bindings (`media_bindings.py`), `unit_edges.with_stored_facts`, the registries, the overlay, the access-policy fingerprint, and the Markdown that the store does not own (proved from disk). Show that no store page is written except through `write.commit`. Prove it with a test per commit kind (page, relationship-only, refresh-only, import, held correction, binary move) that the counter advances and the record names every path it changed, and a test that a derivation batch leaves both as they were.
- [ ] 2.2 Keep the commit counter and the commit path record in `store_meta`, as `vault_store/unit_anchors.py` keeps its counters, so that no schema migration is needed. `write.commit` advances the counter and writes the record in its own transaction. Derivation and rederivation never touch them. An absent counter reads as zero. Bound the record by commits kept, and mark a commit over `_PAGE_DELTA_LIMIT` pages as too large to name.
- [ ] 2.3 Give a corpus context its point C, the commit counter read in one snapshot. Key the census's store entry on C where `_configuration_entries` keys it on `store_mode.revision` today, so that a derivation batch no longer misses.
- [ ] 2.4 Advance a context from its point: read C, pin R at or after C, read the paths recorded after C, then apply the existing page delta forward to R. Never advance backward, and publish only forward. Keep the disk proof for Markdown that the store does not own, and patch a changed file by the page delta, not by a rebuild. A delta over `_PAGE_DELTA_LIMIT`, a commit marked too large, a lag past the record, or a changed registry, overlay or policy input is left to the builder of 2.5.
- [ ] 2.5 Add a background corpus builder. It starts with the service and wakes when a save is refused. It reads the pages in bounded snapshots, reads the counter before its first batch, re-reads every path recorded after it in rounds until the delta is within the limit, and publishes at the point of its last snapshot. No one snapshot stays open for the whole build.
- [ ] 2.6 Refuse a corpus build or reconcile on the store thread. `_build_corpus_context_with_census` and the reconcile of store page rows raise `MUTATION_WARMING` (retryable, `committed: false`) when `on_store_thread(root)` is true, and wake the builder. Ship it as a refusal, not a counter. Keep the page-delta advance of `on_store_commit` on the store thread.
- [ ] 2.7 Make a save ask the builder for a cold context and never run the build on its own thread, so that the first save does not own a cold build. Test a cold start with a keyed and an unkeyed save.
- [ ] 2.8 Move the store-thread call inward for store-mode writes. `invoke_command` runs on the request worker, and only the leaf (the `get_manager().invoke` call, with its idempotency record) goes to the store thread through `_attempt_store_write`. Today `@_collection_store_thread` wraps the whole of `invoke_command`. The terminal egress filter, the disclosure receipt, the read of a stored replay result and the advice blocks then run on the worker. Test that a restricted caller gets the same filtered reply as before, and that a keyed replay returns the stored result through the filter.
- [ ] 2.9 Run records routing after the commit, on the request worker. Open its read context after the commit, apply the caller's release filter, and read the maintained claims projection. Test that a restricted caller sees no item that an ordinary Records read hides, and that routing sees the page just saved.
- [ ] 2.10 Compute advice outside the store-thread call at the commit seam. The leaf returns its committed state and an advice closure. The worker runs it after the leaf returns, and attaches the advice blocks to the stored outcome before the reply, so that a replay returns the same advice. Confirm where the outcome record is written, and carry the attach as one short store-thread unit if the leaf writes it. A crash between the commit and the attach loses only advice. `take_advisory` and `promotions.record_page_write` run on the worker under their own review-state lock and are never skipped when the store is busy. Test a busy store with a pending notice. Test a restricted caller against every advice block (routing, undeclared referents, entity candidate, relation context and the vocabulary `after_commit` block), and a replay that returns the same advice.
- [ ] 2.11 Make the vocabulary carrier advice probe the boundary once and never wait for it. Move `prime_resolver_from_entries` out of the store-thread call, to the worker after the commit.
- [ ] 2.12 Find why these misses fire: `config_changed` and `registry_not_live` in the corpus cache. Fix the cause or record why it stays.
- [ ] 2.13 Ship S1 behind one switch that restores the pre-change path. The switch is read per save, so that the harness of 1.4 interleaves both arms. It defaults on only after the S1 bars hold in the drill. S4 removes it.
- [ ] 2.14 The records-routing fix is not part of this change. Branch `perf/cheaper-saves-on-store-thread` carries it. Report the S1 "after" with that branch merged. If it has not merged, report the "after" with and without it.
- [ ] 2.15 Rerun the harness and compare with 1.7. Decide S2 by the rule in `design.md` (D7): bars alone never start it. If every bar of 1.6 holds, record in `proposal.md` that S2 is not built, and close S2 as not applicable. Decide the user note for the pull request.
- [ ] 2.16 Give the S1 result to `keep-every-write-attempt` as the evidence for its default. This change does not turn that switch on.

## 3. S2: split the preflight from the commit unit, only if 2.15 says so (D4)

S2 starts only by the rule in `design.md` (D7), after the S1 "after" of 2.15. If 2.15 closes S2, mark 3.1 to 3.10 not applicable.

- [ ] 3.1 Add one boolean to `Command`, beside `busy_intake`, that a leaf sets when it supplies its commit as a unit. Make `_attempt_store_write` choose the split or the whole path from it, never from a list of command names.
- [ ] 3.2 Give `observe`, `remember` and `edit` their commit as a closure (`commit_existing`, `commit_creation`), with the preflight outside it.
- [ ] 3.3 Run the preflight beside the store thread: `read_beside(..., queue=False)`, page reads bound to the handle's transaction so everything reads one revision, and an empty unit that opens the writer when none is admitted. Never fall back to the store thread. Release the store checkout once the snapshot opens.
- [ ] 3.4 Pin R in this order: read the context point C, pin R at or after C, then advance forward. Pin R only when `derivation.holds_back(conn, R)` is false, with a bounded wait as `_caught_up` does, holding no store connection. If derivation is still behind, answer retryable `COLLECTION_STORE_BUSY`. Test a derivation backlog at the first look.
- [ ] 3.5 Run the commit unit through `call_store_unit`: boundary, stamp check, source closure, manifest, creation lock, the commit transaction, the generation bump and the outcome record. Confirm where the outcome record is written, and carry it in the unit.
- [ ] 3.6 Key the validity stamp on the commit counter of 2.2, with the registry revisions and the configuration entries. Test a derivation batch between the preflight and the commit (the stamp stays current), and a relationship-only commit (the stamp goes stale).
- [ ] 3.7 Run a save without a stamp whole: a restricted caller (`corpus_validity_token` returns None), unmatched status dependencies, or a stale definitions witness. Send a caller known to be restricted down the whole path up front, before any preflight. A save never returns to its worker on a moved revision when it has no stamp. Test each of the three, and that none answers `COLLECTION_STORE_BASIS_MOVED`.
- [ ] 3.8 Remove both revalidation paths of `commit_existing` for a split save, so that the stamp alone decides staleness. Remove the early path (`revalidated_early`) in store mode for every save. The whole-leaf path keeps its one in-boundary revalidation, because it has no worker to return to.
- [ ] 3.9 Hand a stale stamp back to the worker. The worker revalidates and resubmits until W runs out. Then it answers `COLLECTION_STORE_BASIS_MOVED` and keeps the input. This depends on `unify-durable-write-receipts` (the open pull request), which defines the code. Test the stale-stamp case and the livelock bound.
- [ ] 3.10 Rerun the harness with 8 clients, and the conflict cell. All bars of 1.6 hold, including the share of saves that ran whole. If the unit is slower under GIL contention or retries exceed 1%, apply "what would change this design" in `design.md` before continuing.

## 4. S3: advice past the budget by reference (D3)

Blocked on the operator's answer to the open question in `proposal.md`. Tasks 1 to 3 and 5 do not wait for it.

- [ ] 4.1 Record the operator's answer in `proposal.md`. If it is "no", mark 4.2 to 4.4 not applicable and close S3.
- [ ] 4.2 Write a durable advice intent in the commit transaction, as derivation intents are written. Drain it off the store thread and deliver it through the result reference of `accelerate-durable-write-acknowledgement`, or on the caller's next reply.
- [ ] 4.3 Prove the new replies on real models, with realistic and hostile inputs. State the cost and the question it answers, and wait for agreement before a run that costs a dollar or more.
- [ ] 4.4 Ship it behind `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`.

## 5. S4: the other leaves, and the end of the switch (D5, D7)

- [ ] 5.1 If S2 shipped, move each remaining write leaf through the plan function of `one-write-pipeline`. Each declares the flag of 3.1. If S2 did not ship, mark 5.1 not applicable.
- [ ] 5.2 Delete the switch of 2.13. Keep the whole-leaf path for saves without a stamp and for leaves without the flag, and record their share.
- [ ] 5.3 Rerun the harness and the conflict cell on the final shape.
- [ ] 5.4 Sync the deltas into `hosted-mutation-safety` and `write-path-resilience`, and archive this change with `openspec archive`. Run the strict gate before and after. If S2 was not built, first remove from the delta the requirements that only S2 satisfies: the commit unit, the preflight snapshot, the revision pin, the stale stamp, the save without a stamp and the leaf flag in `hosted-mutation-safety`, and the stamp requirement in `write-path-resilience`.
