## Context

The drain and the recall job predate each other's rules. The job asks whether the serving sidecar covers the vault and whether an active pointer names it. In store mode the drain never publishes a pointer, so the job builds again even after the drain has finished.

The drain reads the store, so it never sees an eligible file that the store does not own: a collection's manifest, a note in a dot-folder, or a note outside the managed root when the index covers the whole vault.

## Decisions

**The drain embeds stored pages.** It reads the bytes that the store holds and stamps each page with them, and recall serves only stamped pages. A sidecar that the job built has no stamps, so the drain would compare and stamp it again. The alternative, in which the job builds and the drain waits, needs a second writer of stamps.

**The job embeds the rest, into the same sidecar.** It walks the files at each start, skips by path each one that the store owns, and removes only rows that are not the store's and whose file the walk no longer reaches. A build for another model still encodes every page, because its new sidecar must be whole before the cutover. A change to such a file while the service runs is handled as before this change, and the next start embeds it at the latest.

**The mark needs both builders.** The drain's cursor moves only when a whole first pass ends, so no usable cursor means that the pass is due. The job's state covers its own files: the mark stays while the job starts or after it failed, because the next start retries the pass. With the job switched off nothing would ever embed those files, so they do not keep the mark. Neither read walks the vault.

**A backlog keeps the mark, a few failing pages do not.** A page whose encode fails is owed, and the cursor moves past it. If the encoder fails for much of the vault, the pass ends with most pages missing, so the mark must stay. One damaged page must not mark every answer for good. The limit is what one retry turn takes.

**In file mode the job leaves out what the live queue owes.** Two builders exist for a reason. The live queue embeds a page after its save. The job covers the pages that have no receipt, such as a vault that was copied in, and moves a vault to another model without a gap in search. An initial build is due while no pointer is published and the serving sidecar misses pages, and a large import that is still indexing looks exactly like that.

The job already copies each vector that the serving sidecar holds for the same text. The repeat happens in the other cases: the job reaches a page before the live queue does, and the live queue never reads the job's sidecar. So how much is computed twice depends on which side is faster.

The job's pass has a `skip` argument, which store mode uses for the pages of its drain. In file mode it gets the pages that the live queue owes: an open semantic receipt, or an unfinished embeddings component of an active batch. The receipt exists before the page's bytes land, so a new save cannot slip between the two. The set is read once per written batch and again before the batch is encoded. This applies only when the serving sidecar holds the build's own vector space. A build for another model still encodes every page.

- **Cutover.** It waits while the live queue owes more pages than one job batch, so recall stays marked and answers from both sidecars. The catch-up passes then copy the published vectors. The few pages that are still owed go into the new sidecar through the live queue, as every later save does.
- **A page that the live queue cannot embed.** A receipt that waits for a changed input or policy is not owed. The job tries that page, as today, so it cannot hold the cutover.
- **Alternatives.** Fill the serving sidecar in place, as store mode does: it saves the copy and the disk space, but file mode then needs a new coverage mark, a new meaning of the pointer, and new doctor and status rules. Let the live queue read the job's sidecar: two writers still race for each page. Stop the live queue during a build: a new save would wait for the whole build. Run the job only when the queue is empty: pages with no receipt would wait for the whole import.

## Risks

- In file mode a queue that never falls below one job batch would delay the cutover. Recall then stays marked and still answers from both sidecars.
- One batch in flight on each side can still compute the same text, when a page is saved again while the job encodes it.

- The mark now also shows while the drain compares every page after a change of mode. Those pages were already withheld, so it reports what was true before.
- In quiet mode the drain defers its work, and the job still embeds its files. The mark stays until the owner ends quiet mode.
- Each restart marks recall until the job has walked the files, also when every vector is there.
- A page that the drain parked as too large to prepare has no vectors and does not cause the mark.
- A half-built sidecar from an earlier version stays on disk until a pointer is published.
