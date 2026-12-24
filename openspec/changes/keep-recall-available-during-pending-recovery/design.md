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
Its suppression methods use every custody path. A search that reads no graph edge of its hits can make one narrowed copy that leaves out released pages, for the word lanes only ("Release a waiting page that the word index holds exactly"). Its page methods expose only proven current content.
Keep uncertain paths distinct from proven tombstones.
After body hydration loses its fence, obtain one fresh footprint-only snapshot and serve degraded coverage.
Do not cache degraded results or claim current complete coverage.
Move opportunistic retirement off the request path; publication callbacks and the existing worker own it.

This reuses durable custody instead of adding a second pending index or querying membership separately in every retrieval lane.
The metadata cost grows with active pending identities; content reads remain bounded.

### Apply one suppression contract to every consumer

`find` accepts servable degraded coverage and reports it through the existing response envelope.
`FreshnessSnapshot` removes every custody path before adding proven pending pages; `find` gives it the narrowed copy, the page-vector, image and graph lanes subtract the full footprint again, and the unit-vector lane subtracts the released pages.
Lexical, keyword, vector, graph, CLIP, browse, filter, and unit paths apply the same suppression before fusion and before the reply is cut to its limit. BM25 is the exception to "before its own limit": `find_candidates.py` takes the best rows of the word index to a fixed depth first and drops the hidden pages from that list afterwards. A hidden page can therefore take a place in the BM25 list, so fewer other pages come from it; no hidden page is served.
Reference projection removes covered persistent mappings before adding proven mappings.
Exact identifier resolution retains an explicit unavailable state when incomplete identity coverage prevents uniqueness proof.
Identity coverage for a pending page whose body is unproven comes from its canonical bytes, read once per lookup with the canonical scan's rule. Only unreadable pages, unknown custody, and more such pages than one hydration holds keep the unavailable state.
Current access, policy, catalogue identity, and terminal byte checks remain mandatory.

Public diagnostics stay content-free. A restricted caller gets the mark for waiting pages only for a page that it may see (see "The notice for a restricted caller").
Raw pending paths remain internal; revealing those names would require their own release proof.

### Release a waiting page that the word index holds exactly

Above the hydration limit the overlay carries no page, so search hides every waiting page. The word index is often ahead of custody: a page's row can be exact while its other indexes still wait.

**Proof.** Two stored SHA-256 values must be equal, and both cover the whole file:

- `derived_batch_paths.after_hash` is the hash of the bytes that a save intends to leave. The save writes it with its receipt, in the receipt transaction, before it changes the file.
- `pages.content_hash` is the hash of the bytes that the word index parsed. `lexstore.write_page_rows` writes it in the transaction that also writes the page's word, title, substring and unit rows and its eligibility columns, all from one parse.

A waiting path without a hydrated page is **released** when the `after_hash` of its newest active save is not null, and the request's retained catalogue view holds that value as the path's `content_hash`. Hydration then compares the bytes on disk with the same view, so a file that changed after the save is dropped too. The newest save, the index and the disk must agree before a hit leaves the server. A page that the overlay hydrated keeps the overlay's page.

**Several waiting saves.** The newest save decides. It is the active save with the highest store sequence (`derived_batches.rowid`), the order that supersession already uses; a creation time is no order, because two saves can carry the same one. Older waiting saves do not matter: when the index and the file hold the newest text, the row is exact, whatever an older save intended. When the index equals only an older save, the page stays hidden, because an older save must not vouch for a newer one. A page that is saved again and again, such as a log page, is therefore found as soon as the index holds its newest text.

**Missing proof.** The path stays suppressed as today when its newest save is a deletion (null `after_hash`), when it has no index row, a null or different `content_hash` or unreadable custody, or when the request has no retained view. Nothing falls back to the time, size or generation of a file.

**Lost fence.** When body hydration loses its fence, `overlay()` takes a second, path-only snapshot. This happens below the limit too. The after hashes then come from that second snapshot, which reads them and their order in the same transaction as its paths. The hashes of the first snapshot are not used, because a save can lie between the two. Above the limit the first snapshot loads no body, so a save that comes after it has spoiled no proof: that snapshot is the answer, and the next request keeps it for as long as the generation holds.

**Which searches may use a release.** The proof covers the text of a page and says nothing about its graph edges. The graph can hold the edges of an older text, or none yet, and nothing records which. A reader of edges that meets a released page would therefore serve an old edge as current, or read a missing edge as "has none". So `find` makes the release in one place, and only for a search that reads no edge of its hits. The caller says so with `released_out`; without it, and for every caller that is not named here, a waiting page stays hidden above the limit, as before this change. `find` releases nothing when the search has a relation filter or a dimension filter or a dimension group, whatever the caller says.

These readers of edges, unit dimensions and relations can meet a waiting page:

| Reader | Above the limit |
| --- | --- |
| Relation filter, and the relations of one page (`relations`, `relation_of`) | releases nothing |
| `unit.dimension` in a filter, on a whole scan and on the hits; the marks of a dimension group | releases nothing |
| Graph lane of a hybrid search: seeds, neighbours, link counts | leaves out every waiting page itself |
| Persons and things that a question names (referents) | gets only the hits that were not released |
| Pack, with and without `graph_enrich` | releases nothing |
| Context of a question (`memory_context`), topic brief, related pages (`suggest_related`) | releases nothing |

The check of a finished import asks only whether a page is found by its words, so it uses a release. The pointers of a picture come from its current text, citations have their own index, and supersession in a pack comes from the frontmatter, so none of them reads an edge.

**Known gap: an edge of the older text, on both sides of the limit.** The graph holds the edges of a page's older text until the page's index work is done.

- *At or below the limit* the overlay holds the current text of a waiting page, so the page is found. It answers a relation or dimension filter by the edges that the graph holds, and a pack can name such an edge.
- *Above the limit* the waiting page itself is hidden from these searches. The page at the other end does not wait, so it still answers by the old edge. Example: the newest text of page A drops "supersedes B". Until the graph takes that text, a relation filter still returns B, B still counts as in the dimension, and the group still marks B as replaced.

Both were so before this change. The notice does not cover this gap: it says that saved pages may be missing, and not that a returned hit matched by an old edge.

**One narrowed copy.** `find` keeps the full overlay and makes one copy whose paths leave out the released pages. A consumer gets one of the two. The full overlay is the default: a consumer that asks `pending_recall.overlay()` itself never sees a release.

| Consumer | Footprint | Reason and effect |
| --- | --- | --- |
| Word lanes: keyword, titles, substrings, BM25, also inside hybrid | narrowed | One transaction wrote their rows and the hash. `find_candidates.py` passes one suppression to vectors, images and BM25 today; BM25 gets its own. |
| Hydration of a hit (`_resolve_page`, the keyword reader), temporal order, parent hints | narrowed | The full overlay answers "covered, no page" and drops the hit. With the narrowed copy the page is read from disk and compared with the view. |
| Lexical units, filters and browse over the catalogue | narrowed | Same transaction. A search with a relation or dimension filter has no narrowed copy (see above). |
| The caller's published verdicts | narrowed | Only pages that are not released are decided again (see Privacy). |
| Page vectors | full | Their rows can hold an older text. The lane subtracts the full footprint from the paths that it may search, before it takes the best rows. It dropped every waiting page before this change too, but after it took the best rows, so old vectors took places. This includes `score_listed` in `find_candidates.py`, which scores a given list of pages by their vectors. |
| Unit vectors | released pages left out | One stale unit empties the lane, and a long queue holds many. So the lane subtracts the released pages before it takes the best rows. A waiting page that the overlay holds is not released, and for it the lane works as before: a page that was just saved is found by the meaning of a unit as soon as that unit's vector is current, and until then its stale unit still empties the lane. |
| Image vectors | full | As for page vectors. |
| Graph: seeds, edges, link counts and provenance | full | An edge can come from an older text. A waiting page neither starts nor receives graph evidence. A frame or a part that does not wait can put its waiting page back into the vector and BM25 lists after their filter, so the lists that start the graph search leave the waiting pages out again. The page keeps its place in the vector list, because the current text of the frame or part earned it. |
| Score maps, chunk text and excerpts that come from vectors | full at the source, narrowed afterwards | The page-vector and image lanes leave out every waiting page and the unit-vector lane every released one, so a released page gets no entry from them. `find` then removes from the finished maps only the pages that the narrowed copy still hides. |
| Exact references, and the `ref` on a hit | full | See "A hit without a `ref`". |
| Redaction, citation projection and status | full | They ask for the overlay themselves. |
| The notice, and the choice to cache the reply | full | The page can still be missing from meaning search. For a restricted caller the notice counts only pages that it may see. |

In hybrid search a released page gets its rank from the word lanes alone. It can be found by its words before it can be found by its meaning.

**A hit without a `ref`.** The reference index can still hold the page's old identity, so the reference projection gives a waiting page no `ref`. A released hit therefore carries its path and no `ref`. The path is the handle: a read by path opens the page. Taking the `ref` from the page itself would not help. It proves no uniqueness, and a lookup by `ref` answers "temporarily unavailable" for every page while more pages wait than one hydration holds, which this delivery does not change. Until then the agent can read and quote the page, but it cannot name it where only a `ref` is accepted. A hit on a unit keeps its `unit_ref`, which comes from the unit's own row; task 5.7 checks that the output filter leaves it on the hit.

**Order.** The request reads custody first and opens the view second. A save that lands between the two is not in the footprint. The view then holds either the older text, which the comparison with the disk drops, or the new text, which is current.

**Privacy.** A release removes one reason to hide a page and grants nothing. A released page passes the same admission as a page that does not wait: recall eligibility, excluded folders, silence of replaced Sources, published verdicts, the caller's policy and the terminal check. A caller who may not see the page learns no path, count or reason. Public status keeps its content-free form.

For a restricted caller, the catalogue keeps a verdict for each exact row, and a page that waits is decided again at every search because its row can be old. A released page has an exact row, so its verdict is kept like that of any other page. Without this, each search of a restricted caller would open every released page.

**Cost.** `snapshot_pending_visibility` already reads `after_hash` of every active row and drops it on overflow; it now returns it. The stored hashes come from `CatalogView.capture_page_hashes`, which exists: primary-key lookups in batches, on the view's connection, kept for the request. No file is read or parsed. One statement for each batch reads only the path and the hash, because the other columns are wide and the proof does not need them. The cost grows with the number of waiting pages, as the read of the footprint does.

**Checks of the footprint.** Every commit of an import moves the generation, so almost every search reads the footprint again, and a hybrid search reads custody twice: before it encodes the query and after. The costly part of such a read is the check of each row. The checks depend only on the values of the row and on the managed root, so the process keeps the rows that the last whole read checked, and checks only a row that is not equal to one of them. All rows still come from the store in one transaction, and the order of a request stays: custody first, then the view. The alternative was to keep the first footprint for the whole request without looking at the generation. It would save the second read, but a save made while the query is encoded would then lie between custody and the view, and only the comparison with the file would keep the older text out.

Nothing keeps the result between requests. A row can change while the stored checkpoint stands still, so only `_snapshot_generation` would be a safe key, and that key changes with almost every write of an import.

**Disclosure.** While custody is active the reply stays out of the shared cache, as today, and the owner's reply stays marked as incomplete.

**The notice for a restricted caller.** Before this change, a restricted caller never got the notice, because the mark also told it that a withheld page waits. `find` now gives the mark when a waiting page exists that this caller may see (`_reportable_pending`). The check looks at the pages in custody that are not deleted and are still on disk, asks the caller's own release decision, and ends at the first page that it allows, which is normally the first one asked. It decides at most `view_lag.MAX_DECIDED_PATHS` pages in one search, one of each folder first, because rules mostly name folders. So a large private import costs each search a fixed number of decisions.

Two gaps stay for a restricted caller, and in both the reply is silent and names nothing:

- When every page that was decided is withheld, a page beyond them that the caller may see gives no notice. The other choice, a notice whenever the check stops early, would tell the caller that many withheld pages wait.
- The mark for a word index that lags behind the files, without custody, stays off. It is also set for a change to a withheld page, and by a candidate that dropped out before its release was decided.

Alternatives:

- Raise the hydration limit: each request reads and parses every waiting body.
- Hydrate the first pages up to the limit: the rest stay hidden.
- Ask `holds_content_identities` per request: it reads and parses each file.
- Retire custody when the word index is exact: references, purges and vectors would lose the custody that hides their old rows.
- Hash each waiting file per request: one file read for each waiting page.
- Drop suppression and trust the terminal check: rows of old text take result places, and enter counts and filters, before the check drops them.
- Compare modification times: a copy or a restore can keep the time and change the text.
- Give each consumer its own flag: more places to forget one. Two overlays leave the code of the word lanes as it is.
- Let each reader of edges judge a released page: a filter then has to know "unknown" beside "has" and "has none", also for the page at the other end of an edge, and each new reader must remember it. The search by words is what an import needs, so the other searches wait for the graph.

**Limit of this decision.** It shows what the word index holds and does not make the word index faster. A page with no row yet stays hidden, correctly.

### When a filed page gets its row

The word index has two states that move apart. Its **rows** change with each bounded write. Its **stored checkpoint** says up to which saved change the rows are complete. The repair worker moves the checkpoint with a catch-up, and builds the whole catalogue again when a catch-up can record nothing.

A request reads the rows of its view, whatever the stored checkpoint says. During a whole build the old catalogue keeps serving and keeps taking rows. Filing writes the row of each page itself: `adoption_run._file_survivors` calls `record_payload_commit` after each batch, and that call waits for the write barrier. So a filed page is found during the build, and a test proves it.

**One wait for each `file` call.** The row writes and duplicate lookups of one `file` call share one wait of 30 seconds (`lexstore.shared_row_wait`). Before, each of them could wait that long, so a call with many batches could hold the vault for many waits. When the shared wait is used up, each later step tries for 0.05 seconds, as an ordinary save does. A row that misses stays owed. A duplicate lookup that misses files the page with the warning `duplicate_check_unavailable`, as it did after its own 30 seconds.

**When filing misses the barrier.** Three later steps write the row, and none of them has a bound of minutes while a whole build runs:

1. `retry_payload_commits` runs at the next duplicate lookup in the same process. The next batch of the import makes one. After the last batch nothing makes one until a person saves again.
2. The page is queued for the repair worker, which is busy until the build ends.
3. The derived worker writes the row when it reaches the page's batch, which is at the end of a long queue.

So the last batch of an import has a gap. It is rare by estimate, because a build holds the barrier only while it replays and publishes. **Repair:** the loop of the derived worker calls `retry_payload_commits` before each pass. The call comes before the loop reads the clock for the pass (`current = time.time()` in `DerivedDrain._run`), so its wait takes nothing from the 30 seconds in which a pass may start work, and it holds no vault boundary. It waits for the write barrier for five seconds at most, in attempts of one second at most. The worker's stop signal ends the wait between two attempts. What is still owed waits for the next pass. The call returns at once when nothing is owed. The worker runs in the process that filed, and it keeps passing while batches wait. After a restart the list of owed pages is gone, and the catch-up at the start covers them.

Alternatives: let filing wait longer, which holds the import call open and still has an end; let the running build replay the owed pages, which adds a second replay path inside the build; retry inside the pass, where a wait of 30 seconds uses up the time in which the pass may start work.

**When filing changes a Source that it filed before.** An original, such as an image, whose bytes the vault already holds gets no page of its own. Filing adds the file's path to the Source that holds the bytes (`_settle_on_stored`). An equal text file does get its own page, because the page of an imported text has no reference that filing can name; this is a known gap against `duplicate-handling` and belongs to a separate change. The Source of an original then has a second save and a new content hash, while the hash of its payload stays the same. Two later steps of filing also write a filed Source again: a new draft note is named in its Source (`ingested_into`), and a transcript that came with a recording goes into the recording's Source. Before this change, `record_payload_commit` compared payload hashes, so it left such a row alone, and filing did not pass it that Source. When the short inline write of the row missed the barrier, the row kept the older text, and a page that was found was hidden again. **Repair:** `_apply_payload_commits` writes the row of each page whose file has another SHA-256 than its `pages.content_hash`. At the end of each chunk, inside the shared wait, filing also passes it every page that these steps wrote: each Source that gained a path, each draft note with its Source, and the pages of a kept transcript. It does so also when the chunk files no new page. Equal content hashes mean equal payload hashes, so the duplicate lookup loses nothing.

**What rests on proof and what on estimate.**

| Promise | Rests on |
| --- | --- |
| A page that does not wait is found while the whole build runs | Test |
| A waiting page with an exact row is found, also while the checkpoint stands still | Tests |
| A `file` call gets the barrier within its 30 seconds on a loaded cell, or the worker writes the row soon after | Estimate. Each reading of the rehearsal's census counts the late rows |
| The Source of an original that gains a second path stays found | Test with an image |
| A draft note and its Source are found | Test |
| The pages of a kept transcript have exact rows | Test |
| Each filed text file is found within five minutes among 21,000 files | Estimate until the rehearsal passes |
| The same after a restart that comes between the filing and the late write of a row | Estimate. The list of owed rows lives in the memory of the process (`_payload_pending`), so a restart loses it. The page then waits for the catch-up at the start or for its own batch in the derived worker, and no test holds either to five minutes |
| No restart, and meaning search makes progress | Estimate until the rehearsal passes |
| The comparison is cheap enough for each search | A test of what it reads: no page file, and each path once. Estimate for a loaded cell until the rehearsal passes |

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
Preserve the worker's current component allowance and foreground priority.

Retire completed live custody through bounded targeted snapshots from publication callbacks and the existing worker.
This handles restart between component completion and its retirement callback, including overflow without hydrated batches.
Completed batches with live custody remain eligible even when no component has another scheduled callback.

### Preserve failures that represent unknown authority

Malformed custody, unreadable storage, unsafe paths, inconsistent lineage, and policy failures remain explicit unavailable outcomes.
Those states cannot provide a trustworthy suppression footprint. An offline caller, such as the command line without a running service, still gets an answer, marked as one that may miss saved pages.
Ordinary lag, an unreadable pending page, or a legitimate burst instead reduces known coverage.
The former protects data and authorization; the latter avoids making unrelated recall pay for delayed index work.

## Risks / Trade-offs

- Large active footprints use memory and metadata time. Check their query plan against substantial retired history and measure active backlog cost.
- A wrong release would show an outdated page. The newest save, the index and the file must hold the same hash, and the tests in `tests/test_pending_catalogue_current.py` cover an older text, a deletion, a move, two waiting saves, a later edit, a private page and a replaced Source.
- A new reader of edges can meet a released page. The release is asked for and not given, and `tests/test_waiting_page_edges.py` asks every reader in the table above about a kept, a dropped and a new relation, above and below the limit.
- Two footprints can be confused. The full one is the default, the table above names each consumer, and one test for each group of consumers holds an older text in the other index.
- An omitted pending page reduces answer completeness. Disclose the omission and keep partial answers out of shared caches.
- Missing reference identity can hide a duplicate. Preserve typed unavailability for exact identifier operations that need a uniqueness proof.
- Automatic replay can disturb retry order. Preserve backoff, fair bounded selection, exact claims, and existing fan-out ownership.
- A completed batch can retain custody after a crash. Retire it independently of new foreground requests or hydrated overlay state.
- A retained reader can delay publication. Close it before provider work and preserve the publisher's existing safe decline and recovery. The maps packet's request read view is the one reader held across provider work: it closes after the packet's compilation, which the request budget stops cooperatively, it binds only in WAL mode, and while it is held the publisher declines with `wal_busy` and keeps the pass for a later flight.

## Build parts

This delivery has four parts. The pace part follows the release part, because both change `derived_receipts.py` and `pending_recall.py`. The release part and the notice text both change `commands.py`, in different functions. The rehearsal shares no file with the others and can be built beside them.

| Part | Tasks | Files |
| --- | --- | --- |
| Release waiting pages | group 5 | `derived_receipts.py`, `pending_recall.py`, `find.py`, `find_candidates.py`, `derived_drain.py`, `lexstore.py`, `adoption_run.py`, `kept_speech.py`, `commands.py`, `topic_brief.py` |
| Pace of a large import | group 8 | `derived_receipts.py`, `pending_recall.py` |
| Notice text | `return-minimal-agent-replies` 1.6 | `commands.py` |
| Rehearsal | `scale-agent-led-imports` 5.3 | `infra/cloud-rehearsal`, `cloud-rehearsal.yml` |

The full rehearsal run (5.4 of `scale-agent-led-imports`) needs all four parts.

## Later parts

These parts are postponed and not cancelled. This delivery changes nothing that they describe, so they have tasks (group 7) and no requirement yet. Each starts when its condition holds.

### Keep the catch-up going during an import

**Starts when** the rehearsal's census finds a filed text page whose row is late. It is then built before the release.

A whole build starts when a lag-only catch-up declines. During an import, two of its refusals are wrong:

1. *Outpaced* (`_stamp_outpaced_round`). A page from an earlier step counts as proven only while nothing has touched it **until now**. An import rewrites the shared index and log pages in some batches and leaves them alone in others. A round skips the shared page, because it is settled, and the import then rewrites it during the last step. The page was exact at the round's target, but the check no longer sees that. The older rounds fail as well, because later steps added rows for pages that did not exist at their targets.
2. *Not current* (`_caught_up_without_rebuild`). A page is saved after the catch-up and before the proof, so the proof fails. A watcher batch then covers the page before the worker reads the lag again. The lag is empty, and the worker concludes that the catalogue is wrong.

The repair keeps, with each round, the pages that were settled when its target was read, and counts them as proven for that target. When the proof fails and nothing lags, the worker asks once more if the registry's checkpoints moved meanwhile. The whole build stays for every other cause. `tests/test_catch_up_during_import.py` holds the guards that this repair must keep. That these two shapes stop the checkpoint in a real import is an inference: a closed log token names the refusal but not its cause.

### Finish a started batch in its pass, and check its files once

**Starts when** meaning search makes no progress at all in the rehearsal (rule 5 of D10 in `scale-agent-led-imports`). It is then built before the release. Slow progress does not start it: the goal is words within minutes and meaning over hours. The run reports the pace, which also shows whether this repair would be enough.

One fan-out writes all indexes of a batch, and the batch's components then complete one by one. Three habits repeat work while a long queue waits:

1. A pass claims a fixed number of components, oldest first. With many waiting batches it claims the first component of that many batches, and their next components sort behind every other batch. When their turn comes, the fan-out's remembered result (`_DERIVED_FANOUT_MEMO`) is gone, and the whole fan-out runs again.
2. The files of a batch are hashed at the proof of each claim round and again at each component's completion.
3. Each component hands the batch's pages to the semantic queue again and asks whether their vectors are published. When the bounded proof cache has lost a page, that question reads, parses and cuts the page again.

The checks have two reasons: a file can change between the fan-out and the completion, and after a restart any component can run first. The repair keeps both. The pass completes the next components of its own batches beyond its allowance while its window is open. It keeps the file guards of a proven batch and rechecks them without reading the file. The hand-over to the semantic queue runs with the fan-out, and an open receipt there answers "not published" without a new proof. A first version of that hand-over, once per batch, was built alone and taken back: it brought no gain that stood out from the variation between runs. Rejected: ordering claims by batch (a new save waits for all older ones), a larger memory (a restart still loses it), and no check at completion (an edit would be recorded as indexed).

### Reuse computed vectors while a file-mode vault embeds again

**Starts when** a measurement shows that an import computes pages twice. While a file-mode vault embeds again, this can happen: once for the serving sidecar and once for the building one. The live queue then copies vectors from the sidecar that the rebuild fills. A first version was built and taken back, because no measured run met such a page.

## Migration Plan

1. Install the additive active-row index through the existing deferred-state migration, with existing receipt identities preserved.
2. Deliver the reviewed source through ordinary CI and the managed release, with the previous compatible release available for rollback.
3. Verify real recall and coverage through the programme canary under natural concurrent traffic, with no synthetic production writes.
4. Preserve every failed or partial result until installed evidence supports closure.
