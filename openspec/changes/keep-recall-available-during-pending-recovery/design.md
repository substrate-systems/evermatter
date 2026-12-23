# Design

## Context

See proposal.md for the availability defect.
The receipt store already holds exact pending paths, revisions, generations, and component demand.
The overlay currently discards all coverage when any page cannot be proven or more than 512 rows remain.
Its publication callbacks also depend on hydrated batches, so overflow can prevent retirement.

## Goals / Non-Goals

**Goals:** Preserve useful admitted recall and recover derived custody through its existing owner.
Keep body hydration bounded and keep repaired state separate from canonical mutation authority.

**Non-Goals:** Add a scheduler, content index, model, disclosure grant, or canonical rewrite.
The programme owns the shared canary and managed release.

## Decisions

### Separate pending identity coverage from content hydration

Extend `PendingVisibilitySnapshot` with the complete validated custody-path footprint and its existing generation.
Read active metadata in one transaction, with receipt lineage checks.
Validate overflow metadata through indexed lineage lookups without loading every full receipt.
Keep the existing content hydration bound; overflow carries the footprint and no hydrated pages.
Use one partial covering index over active rows so retired history does not determine request cost.

`PendingOverlay` distinguishes exact, degraded, and unavailable coverage.
Its suppression methods use every custody path, except that the word lanes leave out released pages ("Release a waiting page that the word index holds exactly"); its page methods expose only proven current content.
Keep uncertain paths distinct from proven tombstones.
After body hydration loses its fence, obtain one fresh footprint-only snapshot and serve degraded coverage.
Do not cache degraded results or claim current complete coverage.
Move opportunistic retirement off the request path; publication callbacks and the existing worker own it.

This reuses durable custody instead of adding a second pending index or querying membership separately in every retrieval lane.
The metadata cost grows with active pending identities; content reads remain bounded.

### Apply one suppression contract to every consumer

`find` accepts servable degraded coverage and reports it through the existing response envelope.
`FreshnessSnapshot` removes every custody path that is not released before adding proven pending pages.
Lexical, keyword, vector, graph, CLIP, browse, filter, and unit paths apply the same suppression before ranking and limits.
Reference projection removes covered persistent mappings before adding proven mappings.
Exact identifier resolution retains an explicit unavailable state when incomplete identity coverage prevents uniqueness proof.
Identity coverage for a pending page whose body is unproven comes from its canonical bytes, read once per lookup with the canonical scan's rule. Only unreadable pages, unknown custody, and more such pages than one hydration holds keep the unavailable state.
Current access, policy, catalogue identity, and terminal byte checks remain mandatory.

Public diagnostics stay content-free and preserve restricted callers' existing suppression.
Raw pending paths remain internal; revealing those names would require their own release proof.

### Release a waiting page that the word index holds exactly

Above the hydration limit the overlay carries no page, so search hides every waiting page. The word index is often ahead of custody: a page's row can be exact while its other indexes still wait.

**Proof.** Two stored SHA-256 values must be equal, and both cover the whole file:

- `derived_batch_paths.after_hash` is the hash of the bytes that a save intends to leave. The save writes it with its receipt, in the receipt transaction, before it changes the file.
- `pages.content_hash` is the hash of the bytes that the word index parsed. `lexstore.write_page_rows` writes it in the transaction that also writes the page's word, title, substring and unit rows and its eligibility columns, all from one parse.

A waiting path is **released** when every active custody row of the path has the same non-null `after_hash`, and the request's retained catalogue view holds that value as the path's `content_hash`. Existing hydration then compares the bytes on disk with the same view (`_resolve_page`), so a file that changed after the save is dropped too. The receipt, the index and the disk must agree before a hit leaves the server.

"Every active row" matters when a page has several waiting saves. The index can equal an older save, and an older save must not vouch for a newer one. A page that is saved again and again, such as a log page, therefore stays hidden while its saves differ, as today.

**Missing proof.** The path stays suppressed as today when it is a deletion (null `after_hash`), has no index row, has a null or different `content_hash`, has saves with different hashes, or has unreadable custody, or when the request has no retained view. Nothing falls back to the time, size or generation of a file.

**What a release covers.** Only the word lanes: words, titles, substrings, lexical units, filters and browse over the catalogue. The hash proves nothing about another store. Vector, image, graph and unit-vector evidence, exact references and redaction keep the full footprint. A released page can be found by its words before it can be found by its meaning.

**Order.** The request reads custody first and opens the view second. A save that lands between the two is not in the footprint. The view then holds either the older text, which the comparison with the disk drops, or the new text, which is current.

**Privacy.** A release removes one reason to hide a page and grants nothing. A released page passes the same admission as a page that does not wait: recall eligibility, excluded folders, silence of replaced Sources, published verdicts, the caller's policy and the terminal check. A caller who may not see the page learns no path, count or reason. Public status keeps its content-free form.

**Cost.** `snapshot_pending_visibility` already reads `after_hash` of every active row and drops it on overflow; it now returns it. The comparison is one statement on the view's connection, with one primary-key lookup per waiting path. For 21,000 waiting pages that is 21,000 lookups and one packed parameter of about 4 MB, and no file is read or parsed. The result is kept for one pair of custody generation and catalogue generation. While indexing runs, both move often, so the design assumes that each search pays the comparison. The existing footprint read has the same order of cost.

**Disclosure.** While custody is active the reply stays marked as incomplete and stays out of the shared cache, as today, because the page can still be missing from meaning search.

This reuses the footprint read, the retained view and the hydration comparison. Alternatives:

- Raise the hydration limit: each request reads and parses every waiting body.
- Hydrate the first pages up to the limit: the rest stay hidden.
- Ask `holds_content_identities` per request: it reads and parses each file.
- Retire custody when the word index is exact: references, purges and vectors would lose the custody that hides their old rows.
- Hash each waiting file per request: 21,000 file reads for one search.
- Drop suppression and trust the terminal check: rows of old text take result places, and enter counts and filters, before the check drops them.
- Compare modification times: a copy or a restore can keep the time and change the text.

**Limit of this decision.** It shows what the word index holds and does not make the word index faster. A page with no row yet stays hidden, correctly. "Keep the catch-up going during an import" says when a row can be late.

### Keep the catch-up going during an import

The word index has two states that move apart. Its **rows** change with each bounded write. Its **stored checkpoint** says up to which saved change the rows are complete. The repair worker moves the checkpoint with a catch-up, which replays the missing pages in steps. When a catch-up can record nothing, the worker builds the whole catalogue again.

**What starts the whole build.** `_run` in `lexstore.py` runs `rebuild_atomic` when a lag-only catch-up declines. During an import, two of its refusals are wrong:

1. *Outpaced* (`_stamp_outpaced_round`). A catch-up may take the steps that its first lag needs plus two. At the end it looks for a round whose target it can record. A page from an earlier step counts as proven only while nothing has touched it **until now**. An import rewrites the shared index and log pages in some batches and leaves them alone in others. So a round skips the shared page, because it is settled, and the import then rewrites it during the last step. The page was exact at the round's target, but the check no longer sees that. The older rounds fail as well, because later steps added rows for pages that did not exist at their targets. Nothing is recorded, although every round was complete.
2. *Not current* (`_caught_up_without_rebuild`). A page is saved after the catch-up and before the proof, so the proof fails. A watcher batch then covers the page before the worker reads the lag again. The lag is empty, and the worker concludes that the catalogue is wrong.

`tests/test_catch_up_during_import.py` shows both on generated pages. They are the shapes that the code allows. A closed log token names the refusal but not the page or the round, so it is an inference that these shapes stop the checkpoint in a real import.

**What search serves meanwhile.** The build works on a copy, and the old catalogue keeps serving and keeps taking rows. Three writers add rows without the worker: a save, a watcher batch, and filing itself. `adoption_run._file_survivors` calls `record_payload_commit` directly after each batch, and that call waits for the write barrier for up to 30 seconds. A request reads the rows of its view, whatever the stored checkpoint says. So a filed page is found during the build, and the test proves it. Two kinds of page wait for the end of the build:

- a page whose writer missed the barrier. An ordinary save waits only 50 ms and then hands the page to the worker, which is busy. The shared pages of an import and a person's own edits are in this group;
- a filed page whose writer missed the 30 seconds and that no later import call retries.

The build can also end with nothing. It may replay at most 32 pages while it holds the barrier and tries three times, so an import that files larger batches can make it decline with `delta_unavailable`.

**Decision.** Repair the two refusals:

- A round records which pages were settled when its target was read. Those pages count as proven for that target, also when they change later. The registry names the later change after the target, so the next catch-up replays it.
- When the proof fails and nothing lags, the worker compares the registry's checkpoints with those from before the proof. If they moved, a save explains the failure, and the worker asks for the proof once more. If they did not move, or the second proof fails, the whole build runs as today.
- The finish line of an outpaced catch-up names, as a closed token, why the scope stayed frozen, with the number of pages and steps.

**What the whole build protects, and keeps.** It is the only way out when a scope can never record a checkpoint, for example because one page changes during each step, and when the catalogue itself is in doubt: another schema, identity or process instance, an incomplete history, a changed source, a failed store, or a failed proof that no save explains. None of these causes changes. A round still records nothing when a page changed between its step and the target; a test fails when that rule is loosened.

**Comparison.**

| Way | Effect on the five minutes | Cost |
| --- | --- | --- |
| Serve the old catalogue plus the new rows during the build | This gives the five minutes for filed text, together with the release of waiting pages. It is today's behaviour for every writer that gets the barrier. | No build. Two guard tests keep it. |
| Keep the catch-up incremental (chosen repair) | It does not make filed text searchable by itself. It bounds the wait of the pages that missed the barrier, and it ends builds that read every page of the vault while the import runs. | A small change in one file. One more set of paths for each round, and at most one more proof. |
| Import in batches that never pass the trigger | None that can be promised. The trigger is the time of a rewrite, not the number of pages, and any other writer can cause it. | Slower filing, or index and log pages that stay old until the import ends. |

Also considered: let the running build replay the pages that missed the barrier. It would cover the remaining causes too, but it adds a second replay path inside the build. Take it only if the rehearsal shows such a page waiting longer than five minutes.

**What rests on proof and what on estimate.**

| Promise | Rests on |
| --- | --- |
| A page that does not wait is found while the whole build runs | Test, passes today |
| A waiting page with an exact row is found, also while the checkpoint stands still | Tests that fail until group 5 is built |
| The two import shapes start no whole build | Tests that fail until group 8 is built. A temporary patch made them pass and kept the guards of the same file |
| These two shapes are the ones that stop the checkpoint in a real import | Inference. The closed token of 8.3 shows it |
| Filing gets the barrier within its 30 seconds on a loaded cell | Estimate. The rehearsal reads how many hidden pages have no row |
| Each filed text file is found within five minutes among 21,000 files | Estimate until the rehearsal passes |
| The checkpoint never stands still for more than five minutes while files are filed | Estimate until the rehearsal passes |
| No restart, and pages without vectors become fewer | Estimate until the rehearsal passes |

**Not known.** No existing record shows how many pages were waiting when a search missed a filed page. That more than 512 waited is therefore an inference from the code, and the limit may not be the only cause. The rehearsal records the number with each late sample.

### Retain one catalogue during bounded selection

The existing request binding retains checkpoints while each catalogue operation opens another connection.
An ordinary publication can therefore invalidate an admitted request before its next query.
Removing that comparison would mix eligibility, rows, and statistics from different catalogues.
Reuse one SQLite read transaction for catalogue selection, then materialize its results and close it before provider work.
This adds no persistent state, shared cache, registry, scheduler, or schema migration.

Prepare required query encodings and cold independent indexes before opening the transaction.
Preserve hot cache hits through a short lookup view before encoding.
On a miss, discard its request evidence, prepare encodings after closing, then select under a newly admitted view using the original arguments.
Give the discarded lookup private warnings and catalogue output; retain its actual cost in request timings.
Recheck the serving sidecar before using prepared vectors; a cutover keeps the existing degraded outcome and prevents caching.
Admit both scope checkpoints, schema, semantic identity, and policy identity from the same connection.
When the existing proof shows identical stored inputs, bind the current runtime checkpoint; local lineage alone does not make the catalogue stale.
Reuse existing query bodies for scope membership, filters, ordering, parent hints, lexical candidates, unit candidates, statistics, and selected page hashes.
Exact and lagging scopes both read their membership from that admitted view.
Do not apply a foreground delta through the retained connection.
Strict readiness uses independent connections and explicit current checkpoints.
After a lagging selection closes, request the existing background repair so stale admission still converges.
The explicit Python backend keeps its fallback; FTS5 absence alone does not disable normal catalogue tables.

Materialize page and unit selections before closing, including requested widening candidates and their ordering.
Apply widening exclusions after primary reranking without increasing its existing candidate depth.
Run reranking and later assembly after closing the transaction, using retained selections and passages.
Cache hits, exceptions, and cancellation close the view; nested recalls restore their caller's binding.
A copied execution context must not share a SQLite connection across threads.
No model load, query encoding, or reranking may retain that connection, except the maps packet's request read view, which `accelerate-governed-recall` bounds to the packet's compilation, which the request budget stops cooperatively.

The catalogue view does not freeze canonical files, vector indexes, media, or graph state.
Retain pending suppression and request-owned proven pages after global custody retirement.
Compare canonical hydration with selected `pages.content_hash`, using the existing page snapshot hash.
Omit changed or unproved evidence and disclose incomplete coverage; never recover historical bytes from an unrelated current page.
Canonical omissions can reduce the pool for later ranking; they never justify reading a newer catalogue's rows or statistics.
Keep existing unit generations and fresh terminal authority and byte checks.
Independent chunk or media evidence gains no catalogue-generation proof from path membership alone.

Data publication alone may advance without invalidating the admitted view.
Current policy or semantic identity changes still invalidate its interpretation.
Disclose known projection lag and incomplete evidence through existing response fields, and keep partial results out of shared caches.
Preserve the existing decline for widening that was already lagging at admission.
Atomic replacement retains its WAL quiescence proof and may decline while a reader holds the old view.
Keep selection short because a retained WAL reader can delay replacement and a DELETE-mode reader blocks every commit while it is held. The maps packet's request read view, which is held longer, binds only in WAL mode.

### Separate redaction evidence from current reference resolution

An optional citation lookup must not cancel material that passed recall admission.
Reuse the maintained identity source before pending withdrawal, with its current-snapshot recheck and whole-batch fallback.
Acquire that raw ownership once, then retain the existing pending adjustments for strict identifier resolution.
Keep raw ownership, original unprovable paths, and current mappings distinct in an ephemeral owner view.
This view adds no cache, index, sidecar query, or canonical write.

The redactor applies `pending_identity_candidates` before interpreting uncertain coverage.
Its existing minimum existence level preserves unresolved membership and possible widening grants.
The callback excludes only independently hidden uncertainty; every custody withdrawal remains intact.
For redaction only, combine proven current mappings with raw owners on unprovable custody paths.
Those owner hints establish no current mapping, uniqueness, content admission, or disclosure grant.
Keep proven moves, tombstones, and distinct-owner ambiguity under their existing rules.

When potentially visible identity remains unprovable under servable coverage, omit the optional stable-reference token uniformly.
Known, absent, and hidden-only identifiers share that uncertainty condition; do not choose omission from identifier membership.
Keep existing canonical-owner redaction when only pending custody changes, including a previously hidden owner withdrawn from current resolution.
Unknown authoritative custody remains unavailable; do not convert that failure into optional citation omission.
Preserve caller-supplied error-reference exemptions and every current content-release check.
Expose no protected identifiers, paths, counts, or per-reference diagnostic state.

Structured pointer origins use the same owner view through one internal optional lookup mode.
Keep strict lookup as the default for exact operations and every other caller.
Complete identity coverage still requires one currently visible owner; raw redaction hints cannot admit an origin.
When caller-filtered identity coverage is incomplete, omit whole stable-origin pointer entries and refund their existing prose charges.
Preserve admitted anchors, units, and independently governed targets.

Use the existing `missing` envelope with `role: pointers` and the technical reason `identity_incomplete`.
That reason reports incomplete optional origin coverage, never pointer existence or known withholding.
Check caller-filtered coverage even when a non-abstained packet has no stable-origin pointers, without an identity census for an empty batch.
The marker must not depend on identifier membership or removal counts.
Independently hidden uncertainty changes neither the marker nor the packet.
Preserve strict empty-batch behavior, current lexical evidence, and fresh terminal release checks.
Preserve the existing ungoverned packet fast path.

Conservative omission can remove a citation that would later prove valid.
That cost replaces loss of the admitted recall answer, while current identity resolution remains strict.
This repair preserves observed-checkpoint freshness and does not retain identity history absent from the maintained source.
It neither reconstructs an unreadable earlier identity nor treats receipt hashes as that identity.

### Reuse bounded recovery without resetting healthy work

Extend the existing derived worker's due recovery selection to ready live custody that needs supersession proof.
Reuse exact per-path delegation when both recall lanes already hold current bytes.
Do not reactivate ordinary ready batches or reset their component backoff.
Ordinary after-state retirement still requires its existing component proof.
Advance retry eligibility after unsuccessful proofs as well as callback exceptions, so an unrecoverable prefix cannot starve later work.

Recover previously proven committed stranded batches through receipt-scoped current-byte convergence with bounded retry backoff.
Leave unproven mixed crash state under transactional reconciliation.
Replay exact deletions through the existing removal owner, including ordinary tombstone-only component work.
Cover mixed present-file and tombstone batches through that same component owner.
Preserve the worker's foreground priority, and its component allowance for new batches.

Retire completed live custody through bounded targeted snapshots from publication callbacks and the existing worker.
This handles restart between component completion and its retirement callback, including overflow without hydrated batches.
Completed batches with live custody remain eligible even when no component has another scheduled callback.

### Finish a started batch in its pass, and check its files once

One fan-out writes all indexes of a batch, and the batch's components then complete one by one. Three habits repeat work while a long queue waits:

1. A pass claims a fixed number of components, oldest first. With many waiting batches it claims the first component of that many batches, and no allowance is left for their next components. Those sort behind every other batch. When their turn comes, the fan-out's remembered result (`_DERIVED_FANOUT_MEMO`, bounded by count and age) is gone, and the whole fan-out runs again.
2. The files of a batch are hashed at the proof of each claim round and again at each component's completion.
3. Each component hands the batch's pages to the semantic queue again and asks whether their vectors are published. When the bounded proof cache has lost a page, that question reads, parses and cuts the page again.

The checks exist for two reasons. A file can change between the fan-out and the completion, and after a restart any component can be the first one to run. Both reasons stay covered:

- A pass still claims new batches within its allowance. The next components of a batch that this pass proved do not count against it. They need no new fan-out, so the pass completes them while its dispatch window is open. What is left is released as today.
- The pass keeps the observation of each proven batch, with its file guards. A later claim round or completion rechecks the guards, which compare the file's recorded identity without reading it. A guard that no longer matches falls back to the full proof. The claim comparison, the generation check and the newer-custody rule stay as they are.
- The hand-over to the semantic queue runs with the fan-out. An embeddings or claims component first asks the durable queue: a page with an open receipt is not published, and no proof is rebuilt for it. A page with neither a receipt nor a proof is handed over again, which covers a restart.

Alternatives:

- Order claims by batch: a new save waits until every older batch has finished all of its components.
- Enlarge the memo: memory grows with the queue, and a restart still loses it.
- Drop the check at completion: an edit after the fan-out would be recorded as indexed.
- Complete all components in one transaction: a slow optional component would hold back the word index.

### Preserve failures that represent unknown authority

Malformed custody, unreadable storage, unsafe paths, inconsistent lineage, and policy failures remain explicit unavailable outcomes.
Those states cannot provide a trustworthy suppression footprint.
Ordinary lag, an unreadable pending page, or a legitimate burst instead reduces known coverage.
The former protects data and authorization; the latter avoids making unrelated recall pay for delayed index work.

## Risks / Trade-offs

- Large active footprints use memory and metadata time. Check their query plan against substantial retired history and measure active backlog cost.
- A wrong release would show an outdated page. Three equal hashes are required, and the tests in `tests/test_pending_catalogue_current.py` cover an older text, a deletion, a move, two waiting saves, a later edit, a private page and a replaced Source.
- A wrong stamp would hide an old row behind a current checkpoint. Only pages that were settled when the target was read are added to the proof, and a guard test fails when any applied page is accepted.
- Two footprints can be confused. The full one is the default, and only the word lanes ask for the smaller one.
- An omitted pending page reduces answer completeness. Disclose the omission and keep partial answers out of shared caches.
- Missing reference identity can hide a duplicate. Preserve typed unavailability for exact identifier operations that need a uniqueness proof.
- Automatic replay can disturb retry order. Preserve backoff, fair bounded selection, exact claims, and existing fan-out ownership.
- A completed batch can retain custody after a crash. Retire it independently of new foreground requests or hydrated overlay state.
- A retained reader can delay publication. Close it before provider work and preserve the publisher's existing safe decline and recovery. The maps packet's request read view is the one reader held across provider work: it closes after the packet's compilation, which the request budget stops cooperatively, it binds only in WAL mode, and while it is held the publisher declines with `wal_busy` and keeps the pass for a later flight.

## Build parts

Six parts can be built side by side. No two parts change the same product file. The sizes are estimates of changed lines, code and tests.

| Part | Tasks | Files | Code | Tests |
| --- | --- | --- | --- | --- |
| 1. Release waiting pages | 5.2 to 5.5 | `pending_recall.py`, `find.py` | 200 | 250 |
| 2. Catch-up | group 8 | `lexstore.py` | 60 | 60 |
| 3. One check for each batch | 5.1 and group 6 | `derived_receipts.py`, `derived_drain.py`, `index_sync.py` | 250 | 300 |
| 4. Vectors in file mode | `embed-a-store-mode-vault-once` group 2 | `recall_migration.py`, `deferred_index.py` | 120 | 200 |
| 5. Notice text | `return-minimal-agent-replies` 1.6 | `commands.py` | 5 | 20 |
| 6. Rehearsal | `scale-agent-led-imports` 5.3 | `infra/cloud-rehearsal`, `cloud-rehearsal.yml` | 450 | 350 |

Together this is about 1,100 lines of code and 1,200 lines of tests. Part 1 reads the hashes that part 3 returns, so both first agree on the field: `PendingVisibilitySnapshot.after_hashes`, a mapping from path to hash, or to null when the active rows differ. Part 1 puts its statement in `pending_recall.py`, over the retained view, and leaves `lexstore.py` to part 2. The full rehearsal run (5.4 of `scale-agent-led-imports`) needs all six.

## Migration Plan

1. Install the additive active-row index through the existing deferred-state migration, with existing receipt identities preserved.
2. Deliver the reviewed source through ordinary CI and the managed release, with the previous compatible release available for rollback.
3. Verify real recall and coverage through the programme canary under natural concurrent traffic, with no synthetic production writes.
4. Preserve every failed or partial result until installed evidence supports closure.
