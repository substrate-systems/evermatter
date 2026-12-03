## Context

Checked against main at b0d1f05ff. A statement marked "(inferred)" comes from reading the code and has not been run. The tasks verify each one.

How a store read runs today:

1. `_collection_store_thread` in `writer_lease.py` classifies the invocation. A write goes to the store thread. A read takes the snapshot route (`StoreServer.read_beside`) in two cases only. One is import status. The other is `record_memory` with `action="query"` that names no view, typed query, item key, aggregate or timeline, asks for no agent history, finds competing work on the store thread (`has_competing_work`), and comes from a principal that `records_snapshot_principal` admits. Every other read calls `StoreServer.call(read_only=True)`. That includes the read-only curation actions (`curation.READ_ONLY_ACTIONS`: preview, status and work items), episode coverage and the plan-progress review, which `route_with_proof` sends to the store.
2. `StoreServer.call` appends the read to one FIFO queue. The store thread takes one request at a time and runs it to the end. A read that the thread has not taken within the mutation timeout (5 s by default) is refused `COLLECTION_STORE_BUSY`.
3. `StoreServer._read_beside`, in its Records mode, falls back to that queue at each of these exits:
   - Access rules that exclude paths, or a release policy that is not empty;
   - a principal that `permits_records_snapshot` rejects (a delegated authorization session, lifecycle markers, or source access that is not unrestricted);
   - no admitted writer (bootstrap, a lease released while idle, a fenced writer);
   - a collection that the routing proof does not select;
   - no free query reader (`QUERY_BUSY` from `query_snapshot`);
   - a collection that `records_snapshot_eligible` rejects (not a summary, derived, typed-v1, or with held candidates);
   - `RecordsSnapshotIneligible` raised inside the query: projected or inferred links, system fields, an unproved uniform release, a whole-collection adapter read, or a borrow of the link index.
4. The snapshot route's own refusals answer `COLLECTION_STORE_BUSY` too (`connection.busy`): a release whose authority or contributors changed, a policy that could not be proved within its allowance, a read that needs another reader, and a SQLite lock on a release read (`refuse_locked_release`). An agent cannot tell them from a held store thread.
5. Two more waits tie a read to the store thread. A store-mode read waits up to `READ_WAIT_SECONDS` for the derivation of saves acknowledged before it (`vault_store/read.py`, `_caught_up`), and only the store thread derives. And the WAL checkpoint runs only on the store thread, at the end of each turn of `_run` (`_checkpoint`), with `wal_autocheckpoint=0`.
6. The row-visit allowance of the Records profile binds only a queued read (`current_queued_checkpoint`, `_queued_record_visits`, `charge_queued_record_visits`). On the snapshot route, `OperationAuthorization.authorized_rows` and the held-candidate census run without it.
7. The query-reader cap in `query_snapshot` (two per store) is shared with every `read_session` user: recall subject records, page citations, duplicate-fact advice, field admission, title lookup and reference reports. `ReaderPool` opens a further reader on demand when no idle one is free.

The store thread holds nothing that a read needs. The rows are in SQLite under WAL, and a reader sees the last commit while the writer works. `SnapshotHandle` stands in for the writer: bound through `preview_store`, it lets the governance code take its `bound_writer` branches, and it refuses every write. Import status, title resolution, the page decisions of `collection_store/preview.py` and the Records snapshot route already read this way.

**The real problem.** Reads route to the writer by default. The snapshot route is an exception with many exits, and each exit leads to a queue that a busy writer turns into a refusal. The FIFO, the timeout and the single thread are right for writes: they serialize commits and bound an acknowledgement. They are wrong for reads.

Terms used in this change, each with one meaning:

- **Store thread:** the one thread per vault that runs store writes (`StoreServer`).
- **Store read:** a read-only invocation that `route_with_proof` sends to a store.
- **Queue route:** a store read run on the store thread through `StoreServer.call`.
- **Snapshot route:** a store read run on the request's own thread over one snapshot of the store's last commit, with a snapshot writer bound.
- **Snapshot writer:** a `SnapshotHandle` bound as the writer. It reads the pinned commit and refuses every write.
- **Exit:** a condition under which the snapshot route hands a read to the queue route today.
- **Exit class:** a group of exits that move to the snapshot route together (D5).
- **Reader gate:** the one admission per store for every store read (D6).
- **Slot:** one admission of the reader gate. A store read holds exactly one.
- **Read lifetime:** the longest time one snapshot read may keep its snapshot open (D6).

## Goals / Non-Goals

**Goals:**

- No store read is refused, and no store read waits, because a write, a maintenance job or a tick occupies the store thread.
- Every read releases exactly what the Access rules and release policy permit at the commit that it read.
- The Records load target holds while maintenance units and saves occupy the store thread.

**Non-Goals:**

- Shorter store-thread work for writes. `keep-saves-off-the-store-thread` and the maintenance-job unit fix own it.
- A faster restricted read over a large collection.
- A read of a derived collection while its rows rebuild.
- Page reads. `read_page` does not route to the store thread, and the page decisions of `collection_store/preview.py` already read beside it. This change touches page reads only through the derivation wait (D10) and the filter rechecks (D5).

**Load target and latency budget.**

- Records: a collection of up to 100,000 rows. A filtered page with a limit of 100 or less at p95 within 300 ms at 5,000 rows and within 1 s at 100,000 rows. Import status at p95 within 250 ms while an import runs. These come from "Records records its load target" in `openspec/specs/records/spec.md`. The paired MCP read profile in `request_latency_contract.json` (`mcp-read-paired`) sets a sandbox p95 target of 100 ms for `records-query`.
- Vault: 20,000 pages and a sustained 2.4 saves per second across the vault (`make-vault-store-canonical`, D13).
- This change adds one condition: the Records bounds hold in a contended cell in which maintenance units, some longer than the mutation timeout, and saves occupy the store thread (Proof).
- Cost per read: the page (at most 100 rows), the release proofs of the page's contributors, and a held-candidate census over one collection's held rows (D5), all charged to the Records row-visit allowance (100,000 visits, `PROFILES["records"]`) on every route (D11). No step visits every row of a collection to route or admit a read.
- Cost of a lookup of pages by id with no keyed paths, such as the plan-progress review's identity lookup (`memory_refs.paths_for_ids_read_only`), while derivation trails: on the request thread it reads, in keyed batches, every page whose derivation waits, up to `UNDERIVED_CAP` (256) that still have attempts left, and parses them (`derivation.underived_parsed`). A page that failed is parsed once while its bytes stay the same. No row-visit allowance charges these reads. Above the cap the lookup answers `DERIVED_BEHIND` before it reads a page (D8, D10).
- **Old debt, reported, not added.** Pages whose derivation used up its attempts have no cap: `_pending_paths` lists every `derive` intent, and the lookup reads each such page. Status counts each one as failed.
- **Old debt, reported, not added.** A restricted read whose release differs by row decides it over every released subject of the collection (`OperationAuthorization.authorized_rows`). D11 bounds it by the allowance on every route. An indexed release predicate would make it cheap, in a later change.

## Directions weighed

1. **Widen the snapshot gate one exit at a time** (amend `read-records-during-store-contention`). Cost: one bespoke proof per exit. Risk: low per step. It keeps the queue as the fallback, the competing-work check (which races with the take) and the command-name predicate. Every shape and principal outside the gate stays refused while the store is held, so it never reaches "never".
2. **Make the store thread short and fair.** Cut every long write into units, give reads a priority lane, and let a queued read wait as long as its budget. Cost: spread over every long write path, open-ended. Risk: each new long unit regresses it. A read behind a unit longer than its wait is still refused. Each waiting read also holds a request worker, so a long hold can exhaust the worker pool. Writes need the units anyway, but this direction cannot make a read never refused.
3. **Reads never route to the writer** (chosen). Cost: the largest single piece of work, but on a mechanism that exists. Risk: a release that differs under the snapshot writer. The differential test (D3) and the release recheck (D4) control it. Leaves refused: only causes that do not depend on store-thread occupancy (D8).

Direction 3 is the only one in which "never refused because the store is held" holds by construction: no read waits on the store thread, so no occupancy, however long, can refuse it. Directions 1 and 2 make refusals rarer. Also rejected: a published read replica. It is staler than the WAL snapshot, adds a copy to keep current, and needs the same release equivalence.

## Decisions

### D1. A read never queues on the store thread

- `_collection_store_thread` sends every store read, as `_invocation_reads_only` classifies it, to `StoreServer.read_beside`. It never calls `StoreServer.call` for one. Store reads include Records and Planning reads, the read-only curation actions, episode coverage and the plan-progress review.
- The route does not depend on whether the store thread has competing work. An idle store takes the same route, so every read exercises one route, and no race between the check and the take remains.
- The `records_query` predicate (one command name, one action and a list of argument keys) is removed. The decisions that it made by shape move into the read body, which knows the query plan. The change adds no command-name list. The command names in `_STORE_COMMANDS` and `_CURATION_COMMANDS` and the `find_title`, `describe` and plan-progress cases of `route_with_proof` are old debt (registry rule C6), reported here and not changed.
- At the end (S4), `StoreServer.call(read_only=True)` raises a programming error. That check makes the rule hold for every later caller.
- Writes, record requests and units keep the store thread.

### D2. One snapshot route for every store read

The Records mode of `_read_beside` becomes the route for every store read:

1. Wait out a move of the lease up to the read's acceptance deadline (D15). A step that keeps the lease does not hold the read. The wait for the manager lock ends at the same deadline: a writer acquisition can hold that lock across a coordinator call, and a read that cannot take the lock in time answers `COLLECTION_STORE_BUSY` (D8) before it starts.
2. Take a slot of the reader gate (D6). Read the lease token under the manager lock and release the lock. Then check writer admission with `runtime._admit(token, reads=True)`, holding no lock, because it can ask the coordinator (`validate_fencing_token`); the read's admission allowance bounds that call. Then open the snapshot on a reader that does not belong to the writer handle: a query snapshot for a read that uses the query engine, else one reader of the same kind in one transaction, with the protection class that `ReaderPool` would give it. The read takes no checkout borrow.
3. Bind the snapshot writer for the whole read through `preview_store`, with the policy snapshot and the ownership read scope. The binding takes no checkout either: a snapshot on a reader of its own (`SnapshotHandle.own_reader`) never borrows the writer, whatever it reads. Every such read passes the lease check of D15 before its page leaves, whether routing gave it a proof or not: a title lookup and the curation reads have no proof, so the scope binds the lease check alone, and a read with a proof adds its binding and policy checks.
4. Run the body that the store thread runs today, within the read lifetime (D6).
5. Release under D4.

Inside its slot, every wait of a read for the manager lock draws on one allowance as long as the read's acceptance window (`_LeaseLockWaits`). That covers the lease token, the writer admission check (`validate_fencing_token`), the lease checks of D15 and the release pin and admission of D4. Only waiting spends it, so a read whose own work outlasts its acceptance deadline still takes a lock that a short call holds, and a free lock is always taken. A wait that would overdraw it answers `COLLECTION_STORE_BUSY` (D8), or the read's own timeout when the read's allowance ends first. So a read waits for that lock for at most one acceptance window in all while it holds its slot. One wait stays outside it: the undo of a release pin, which must run, waits for the current holder of the lock. The longest holder, a writer acquisition across its coordinator call, ends within the coordinator's request timeout (`EXOMEM_WRITER_LEASE_TIMEOUT`).

**Old debt, reported, not added.** A writer acquisition holds the manager lock across its coordinator call (`_acquire_writer`), so every read waits for that call. Moving the call outside the lock is a lease change of its own.

Because the reader does not belong to the writer handle and the read holds no checkout, nothing that retires or flushes the writer has to wait for the read. Its release checks only the lease token and whether the lease is moving (D15), so a writer retired under the same lease does not invalidate it either (inferred: task 2.3 confirms that a pooled reader closes with a retired writer, and that the protection class carries over).

Inventory, `describe`, `inspect`, title lookup, Planning reads, curation preview, status and work items, episode coverage and the plan-progress review take this route too. They do not use the generic mode of `_read_beside`, which keeps the checkout for the whole body. The generic mode stays for its present short callers: import status, page decisions and background reads. Title resolution (`titled_arguments`) takes the snapshot route with admission only, so a name waits on neither a running batch nor a step that keeps the lease. A unique match routes the request by its manifest path. The routed read passes its own release checks. An ambiguity releases its candidate paths and count together under D4.

### D3. The snapshot writer decides as the live writer

**Invariant.** For a commit C and a principal P, a read over the snapshot releases the rows, fields, counts and withheld marks that the queue route releases at C for P.

- The snapshot writer stays bound for the body and the release. A read never runs unbound, so `restricted_release_filter`, `owner_only_aggregate`, `release_decision_context` and `routing_visibility` take their `bound_writer` branches as on the store thread.
- The snapshot writer refuses every write. A read path that writes to the store is a defect of that path. The write moves out of the read, into an owed tick or a short unit for the write alone. The read never moves back onto the store thread.
- **Proof: the differential test.** It runs one case through both routes at one pinned commit and compares the normalised result and the disclosure receipt outcomes. It has one case per behaviour that differs, not the full cross product. S0 builds the owner cases for the shapes that S1 moves. S2 adds the restricted principal classes (owner with a release policy, caller restricted by Access rules, delegated authorization session, vault with lifecycle markers) for the shapes where their release branches. S3 adds the cases of the shapes it moves. An exit class moves only when its cases pass.
- **What replaces it.** The test needs the queue route as its oracle, so it leaves with that route in S4. Each class that moves gets a behaviour test that asserts its release outcome against fixture truth: the rows, counts and withheld marks that the fixture's rules permit. Those tests stay. While `keep-saves-off-the-store-thread` keeps its own differential test, the two can share one harness.

### D4. Release rechecks what the read decided on

The read decides at C. Before it returns a page, as `admit_disclosure` in `invoke_command` does today for the owner, it:

1. verifies writer authority (`verify_release_writer`, `pin_release`, `admit_release`);
2. rechecks the release policy, the Access fingerprint of its own decision and the lifecycle markers;
3. rechecks the selected contributors, and the files of each file collection that it released;
4. commits the disclosure receipt (`emit_boundary_receipt`) while the pin holds.

A restricted read rechecks the fingerprint that its decision used, not the owner's empty-policy proof. A change withholds the page. One fresh snapshot shares the original budget, and a second change answers `QUERY_RELEASE_CHANGED` (D8). Each read has one fresh snapshot, on every route: all its tries share a mark that records it as spent. A stale release on a route that reads from a pin of its own (title lookup, `links`, `inspect`) therefore gets one fresh snapshot, then `QUERY_RELEASE_CHANGED`. A commit that moves a collection the read reads is no stale release: it reads again under D6 and spends nothing. A change of the ownership binding, such as a collection created or declared anywhere in the vault, is a stale release: the fresh snapshot routes by a fresh ownership proof, never by the proof that routed the first try, so an unrelated declaration costs the read its fresh snapshot and never an unavailable refusal.

A file collection keeps its manifest and storage in files, outside the store, in either vault mode. In a store-mode vault every write and the whole queued command run on the store thread, so the queue route serialised a file collection's writes with the read and its receipt; the snapshot route does not. So before an inventory reads a file collection, it records the hash of the manifest that discovery loaded and the inode, size and modification time of each storage file, and the release compares them again (`_file_collection_proof`). The check costs one stat per storage file, as the read reads each file once. A save elsewhere in the vault stales nothing, so the proof is no vault-wide head (D6). In a vault whose pages are files, file-collection writes run in process on both routes, so the queue route never serialised them; the snapshot route proves them all the same.

Title resolution ends its discovery snapshot before it prepares a filtered ambiguity and receipt under the lease pin. At the append cutoff, the transport rechecks the originating login and the receipt checks policy, delegated session, Access, lifecycle, host connector and contributing manifest proofs. A wire request then checks its login a second time, and the receipt checks those proofs once more after it, without the walk of the legacy policy files that the first check made in the same receipt transaction. A change during either login check withholds the ambiguity. Loss of the login before that cutoff yields a content-free refusal and commits no disclosure receipt. The dispatcher delivers the filtered ambiguity without a second filter. A withheld or changed candidate withholds the entire ambiguity, including its count.

### D5. Each exit class and how it moves

| Exit class | Why it needs the queue today | On the snapshot route |
|---|---|---|
| Held candidates | The release must decide the held rows too, by a census that the owner's uniform release proof does not cover. The census reads the vault's whole `held_candidates` table, which has no index that leads with the collection. | The writer creates an index that leads with `collection_id` at open (D14). The census then reads one collection's held rows, charged to the row-visit allowance (D11). The capped whole-table check in `records_snapshot_eligible` goes. |
| Inventory, `describe`, `inspect`, title lookup, Planning reads | Routing never tries the snapshot route. | D2. |
| Curation preview, status and work items; episode coverage; the plan-progress review | `route_with_proof` sends them to the store, and the decorator queues every read that is not a Records query. | D2, each within the read lifetime (D6). |
| Owner shapes inside the query: an unproved uniform release, a whole-collection adapter read, system fields | The owner fast path cannot name the release. | Take the ordinary release path on the snapshot, under the Records allowance. |
| Projected or inferred links, a borrow of the link index | Link evidence can come from a later publication or a walk of the disk. | Read that evidence live, as the queue route does. The store thread does not serialise it either. Release each target by the same per-target check. |
| A release policy that is not empty, Access exclusions, source access that is not unrestricted | The release proof exists only for a uniform owner release. | Run the per-row release on the snapshot under the Records allowance. Recheck under D4. |
| Delegated authorization session | Field resolution after the session expires can need import history. | Read the import history from the snapshot, which holds it. |
| Lifecycle markers | The check can need receipt history. | Read the receipt store as the queue route does. It is outside the collection store on both routes (inferred). |
| Typed-v1 storage, typed queries, saved views, aggregates, timelines, named rows, agent history | The gate excludes them. | Run the same body on the snapshot. |
| Derived collections | Their rows live in the derived file. | Read it with its progress record (`SnapshotHandle.derived_progress`). A member that lags reports its progress and is never shown as current. |
| Filter rechecks (`filter_withheld_entries` in `governance/egress.py`) | They call `StoreServer.call`. | Use `read_beside`, as `preview._request` does. |
| Title resolution while the store is not open (`titled_arguments`, its `unserved` branch) | It calls `StoreServer.call(read_only=True)`, which the store thread answers once open. | Wait for admission within the acceptance deadline, then read beside, or answer the store's unavailable refusal. |
| Attention-queue findings (`edit_back.attention_findings`) | It calls `StoreServer.call` without `read_only`, so the S4 check would miss it. | Mark it read-only, then use `read_beside`. A store that cannot answer stays "unknown", as today. |
| No admitted writer | The store thread's checkout takes the lease again. | Wait for a move of the lease within the acceptance deadline (D15). Then send the store thread one empty admission unit, whose checkout takes the lease back or resolves a pending takeover. The read body never queues. While the unit waits in the queue, the read looks every 50 ms (`_WRITER_LOOK_SECONDS`) for a writer that another request's checkout admitted, such as the first save after an idle release. It then withdraws the unit and reads beside that writer while the save runs. Each look reads a few attributes under the queue's lock, and the next try proves admission under the manager lock. A read withdraws one unit at most: when its next try still finds no writer, the next unit stays queued until the store thread takes it. A unit that ran and left no admitted writer answers `COLLECTION_STORE_LEASE_REQUIRED` (D8). |
| No free query reader | The queue serialises the read. | D6. |

Each exit records its reason as a fixed label in the read's span. The labels are a closed set that the code defines next to each exit. They describe this protocol, not vault data.

### D6. One reader gate, a reserve and a read lifetime

- One gate per store admits every store read. The read holds exactly one slot from step 2 of D2 to its release, and every reader it opens counts against that slot.
- **Nested opens reuse the slot.** Some bodies open a query session of their own inside the read: the Records query session of `selecting` (`collection_store/reader.py`), title lookup (`collection_store/title_lookup.py`, `lookup`), the reference reports of `links` and `inspect` (`query_engine/reference_report.py`) and the query session of the typed route (`query_engine/route.py`, the session that evaluates a typed query and its link projection; it moves to the snapshot route in S3, task 5.1). The slot lives in a context variable of the read. A nested open finds it and takes no second slot. It opens one reader charged to the same slot, inside the outer read's lifetime. A reserve user that runs inside a store read reuses the slot too. So an outer read never waits for a slot that only another outer read can free, and a full gate cannot deadlock.
- **One commit per read, refused only for a commit on what it reads.** A nested open that takes its own connection can see a later commit than the outer pin: rows at C' under pages, links and eligibility at C. A read that joins the outer `QuerySnapshot` (the Records query route, `selecting` with `query_snapshot` set) reads the pin by construction. Every other nested open goes through `connection.session_at_pin`.
  - **The identity is scoped.** The outer read pins with `MAX(txn_id)` of `txns`, the first read of its `BEGIN` (`SnapshotHandle.pinned_commit`). Every change to a collection's rows, manifest or held candidates commits a `txns` row of that collection in the same transaction, and `txns_by_collection` indexes it. A page write commits none, a nested reader reads no page table, and grants live in a separate authority store. So the nested reader asks one index probe per collection: did a transaction land on it after the pin? It asks at its open, for the collections it names, and at its end, for those and every collection that its session admitted. A commit on another collection reads the same rows at either snapshot and refuses nothing. A vault-wide head, such as `commit_seq` or the head hash, moves on every save in the vault, so at the load target's 2.4 saves per second it would refuse reads that no commit touched. Title lookup enumerates every Records collection, so it asks about all of them (`whole_vault`). That probe matches a transaction of any collection, Planning and derived ones included, so a save into any of them moves a title lookup. Not every change commits a `txns` row. A schema migration commits none (for example `_migrate_to_2`, which rewrites the governance columns of existing rows): it runs when a release first opens an older store, before the store admits reads. The rows of a derived collection commit none either (`derived_rows`: `derived_collections`, `derived_progress`, `rollup_*`), so a derived collection is outside the comparison until S3 moves it to the snapshot route with its progress record (task 5.3). A move raises `CommitMoved`, a plain exception: a `CollectionStoreError` would turn into `QUERY_UNAVAILABLE` in the query session, and the title-lookup and reference-report handlers catch only their own error types.
  - **A move reads again until the read lifetime ends.** `read_beside` answers `CommitMoved` by reading again from a fresh pin, after a pause that doubles from 5 ms to 100 ms. All the rereads of one read end together at its lifetime: the Records deadline for a Records or Planning query, and for every other read its completion budget until task 3.2 gives its class a lifetime. Outside an active `request_budget.checking` scope, which `_deadlines` reads first, that budget for an MCP read ends 45 s after the request began: the request budget of 50 s (`MCP_REQUEST_BUDGET_SECONDS`) less its delivery reserve of 5 s. Without an MCP budget (the CLI, REST) it ends 55 s after the read began (`acknowledgement_budget_deadline`). Inside such a scope the budget is the scope's checkpoint deadline. Only the end of the lifetime answers `QUERY_RELEASE_CHANGED` (D8), and a try that the lifetime ends answers it too, because a commit made that try necessary. The read gives its slot back for each pause and takes one again through the gate's normal wait (FIFO, its client's share), which ends at the earlier of its acceptance deadline and the lifetime. A read that finds no slot by the lifetime answers `QUERY_RELEASE_CHANGED`, because commits made it try again; one that finds none by its acceptance deadline answers `QUERY_BUSY`, as a new read would. So a collection under constant writes, such as a bulk import, holds a slot only while a try runs, and the reads of other collections keep getting slots. A stale release or projection is no move: it reads one fresh snapshot, then ends (D4), whichever route runs the read. The Records query route keeps its one retry for a stale query-history projection, as before.
  - **The gap before the nested open.** A commit on the read's own collection between the pin and the nested open costs one reread. Each converted site opens its session as early as its body allows and runs its release work inside it, on the pinned reader, so the release work no longer widens the gap. `selecting` (Records query): the manifest lookup of `read_collection` and the field plan, then the session; `row_release` and the uniform summary snapshot run inside it. Title lookup (`find_title`): argument checks, then the session is its first store read. The reference reports of `links` and `inspect` run after the inspection's own release work (the history proof, the inspection selection and the field plan), so their gap is that work; only a commit on the inspected collection, or on one it resolves a reference into, costs a reread there. The typed route (`query_engine/route.py`) runs on the store thread until S3, which pins nothing, so it has no gap and no comparison.
  - **Why not share the snapshot.** A second session on one snapshot meets the first session's temporary tables (`SharedSnapshot`), which a session names by its ordinal, so sharing needs per-session table names in `typed_rows` and `ReadSession.admit`. Only the typed route needs that, and it reaches the snapshot route in S3 (task 5.1): task 5.1 does that work and joins the outer snapshot, so the comparison never covers it.
  - **Readers that read their own data.** Two kinds do not compare, and the requirement "A Read Answers From One Commit" does not cover them. Title lookup's revalidation opens a session at the latest commit on purpose, to reprove the release (D4). A reserve reader that runs inside a store read (`subject_records.reserve`, `page_citations`, `duplicate_facts`, `field_admission`) reuses the read's slot and opens its own connection at the latest commit. Each reads its own data, and no outer page pairs with its rows. Converting them needs a handle and a collection set that their callers (recall, citations, admission) do not hold, for no gain.
- The gate keeps a reserve for the short internal readers that share the query readers today: recall subject records, page citations, duplicate-fact advice, field admission and reference reports. A store read never takes the reserve, so a burst of store reads cannot refuse a recall. Title lookup is a store read, not a reserve user: it runs as the body of `find_title` and its revalidation runs in the same read's release, so both reuse that read's slot. A write that names its collection by title is the one caller that opens it with no slot held: the lookup takes no store-read slot (`read_beside(slot=False)`), so a save never waits behind its client's reads. A reader that opens inside it is a short internal reader, as before this change: it takes a free slot at once or answers `QUERY_BUSY`. A retryable refusal of the lookup says that the change was not made. These internal readers take a free slot at once and are refused `QUERY_BUSY` when none is free: they never wait for a slot, as they do not today. The reserve is theirs to take, except for a reader that passes `leave_free` (recall's optional blocks, through `SharedSnapshot`): it takes a slot only while that many remain free after it, so it leaves the last one to others. One wait is allowed: while the store thread has the gate closed for its WAL copy (D7), an internal reader waits for the gate to reopen, until its caller's deadline or the end of the copy's bound, whichever comes first. The copy's bound is the drain bound that D7 sets plus `COPY_WAIT_SECONDS` (1.0 s), the allowance for the copy itself: a copy that overruns it refuses the waiting reader `QUERY_BUSY` and does not hold it. The 1.0 s is a judgement, not a measurement. The drill reports the time that the gate stays closed per attempt (D7), and that sets the next value. The reader then takes a free slot at once or is refused. Refusing it at the closed gate at once would turn each closing into a burst of `QUERY_BUSY` for recall and citations.
- **No reader waits at the closed gate while it holds a slot.** The wait lives only in `take_reserve` and `take_store_read`, and `query_snapshot` takes neither when the thread already holds a slot (`reader_gate.current()`): inside a store read every nested reader reuses the read's slot and never waits. Recall's shared snapshot (`records_digest.open_reads`, `commands.py`) holds one reserve slot that is not registered as the thread's slot. Inside its block every reader opens through `reads.session` on that snapshot (`subject_records.for_packet`, `records_digest.for_packet`), and the notices that run there (upkeep, sensed status, `profile_fit_deliveries`) open no gated reader. The readers that open their own (`subject_records.reserve` before the block, the citation read after it) run outside it, one at a time. Even a reader that did wait would delay the copy only until its drain bound, and `COPY_WAIT_SECONDS` would then refuse it.
- The slot count and the reserve come from the runtime resource policy (`runtime_resources.resolve_policy()`), as the number of sync workers does, within the cell memory bound. A slot is the unit of admission, not of memory. The memory behind a slot is the readers that its read holds at once: its outer reader, and where the body opens one, one query session beside it. That session carries the Records temporary allowance, and the sessions of one read run one after another, so a slot holds one temporary allowance and one outer reader's cache. The defaults keep today's two query readers for store reads and add a reserve of one, until the drill shows waits past the budget. The order of the sessions comes from the code at each site, not from an inference. `selecting` yields its session to the caller only on the typed-v2 branch, and the caller uses it there. On every branch that yields `None` it yields after its session has ended or before one opens (`reader.py`: a derived collection, a caller limited to some fields and a queued read yield before the `with`; rows in an older layout yield after it), and both callers (`record_formats.py`, `timeline_query.py`) touch `store` only when it is not `None`, so the whole read that follows opens its sessions with none open beside them; title lookup's `lookup` closes its session before `revalidate` opens the next in the read's release; and `inspect` runs `check_collection` and then `check_links`, each in a session that closes when it returns. The typed route reads its session only on the store thread until S3, where task 5.1 joins it to the outer snapshot.
- A read waits for a slot in FIFO order within its acceptance deadline, and holds nothing else while it waits.
- One client holds at most half of the store-read slots, and at least one, as `call_record_request` limits acquisition workers per client.
- A read with no slot at its deadline answers `QUERY_BUSY` with a retry hint. The store thread is never the fallback. The drill counts `QUERY_BUSY` separately for store reads and for reserve users.
- **Read lifetime.** A Records or Planning query keeps the Records deadline, whose wall bound is `WALL_BACKSTOP_MS`. Every other store read runs under a read lifetime of the same length by default. A read class may declare a longer lifetime, with a one-line reason, up to its request budget. It declares it as a field of its read operation where the dispatcher already reads its classification: on the `Command`, beside `read_only`, or on the operation spec of its selector registry (as `governance_operations.OPERATION_SPECS` declares `is_read_only`). Never in a list of command names. A read past its lifetime returns its existing partial or continuation form where it has one, else `QUERY_TIMEOUT`.

### D7. WAL bound

An open snapshot keeps the WAL from resetting, and only the store thread copies the WAL, between its turns (`_checkpoint`). So the reader gate cannot key on the frame count that the last turn saw: while a unit holds the thread, no copy can run, and a gate closed on that count would tie reads to the thread again.

- The gate closes only while the store thread is in a turn that attempts the truncating copy: frames past `CHECKPOINT_WAL_PAGES` wait, and the retry is due (`WAL_RETRY_SECONDS`). A turn that new changes bring while the retry is not due copies passively and leaves the gate open. After a truncating attempt that still leaves frames past the limit, the next attempt is due one read lifetime plus `WAL_RETRY_SECONDS` after that attempt ends, so the gate stays open at least that long between attempts. Without that spacing, a retry shorter than the drain would close the gate again at every turn.
- In that turn `_checkpoint` closes the gate to new snapshots around the copy alone, waits until the open snapshots end or the default read lifetime passes, runs the copy, and reopens the gate in a `finally`. The writer's setup and the WAL record that follow run with the gate open.
- A reader with a declared longer lifetime makes that attempt leave frames, as today. The next due turn tries again.
- While a unit or a request holds the store thread, the gate stays open.
- Cost: the gate stays closed for the drain and the copy, so a new store read can wait up to one read lifetime plus the copy, and an internal reader waits for the reopening within its deadline and the copy's bound, the drain bound plus `COPY_WAIT_SECONDS` (D6). The truncating attempt follows a passive copy: it copies the frames that the passive copy left past the oldest snapshot's mark, and the commits since. `CHECKPOINT_WAL_PAGES` is the size at which a turn tries, not a cap, so the WAL also holds every commit since the last copy that an open snapshot kept from resetting it. A unit that holds the store thread blocks the turn that would copy, not the reset: no attempt runs, so the gate stays open and the WAL grows until a turn runs. The store thread can wait up to one read lifetime before its next request. The read lifetime bounds only the wait for open snapshots; the copy's own length has no bound but the WAL's size, and the drill reports the frames that each truncating copy moves and the time that the gate stays closed per attempt.

### D8. What a read can still answer instead of rows

Each answer has its own code and is retryable or a stated status. The snapshot route's own refusals stop using `connection.busy`. Two answers below can last while the store thread is occupied, because only that thread derives rows: `QUERY_REBUILDING` and `DERIVED_BEHIND`. Neither is a busy refusal. Each states what is missing and never presents a partial answer as whole. Every other answer is independent of store-thread occupancy.

- `QUERY_RELEASE_CHANGED`: writer authority, the policy, the Access fingerprint or the contributors changed twice during one read (D4), or commits on a collection that the read reads kept moving its commit until the read's deadline (D6), or a rerun finds that the rules, or the collection's suitability for the snapshot route, changed since the first try. A commit on another collection never causes it. This replaces the `COLLECTION_STORE_BUSY` of `_read_beside` and of the release path in `invoke_command`.
- `QUERY_BUSY` with a retry hint: no slot of the reader gate frees within the deadline (D6), a read or a rerun needs another reader and none is free, or SQLite reports a lock on a release read (`refuse_locked_release`).
- `QUERY_TIMEOUT` or `QUERY_COST_LIMIT`: the Records allowance ran out, including a policy or Access check that could not finish within its read allowance.
- The store's unavailable refusal with its reason: the store's own refusal while it is not open at the read's acceptance deadline, and `COLLECTION_STORE_LEASE_REQUIRED` when the read's empty admission unit ran and the takeover of the writer is still pending (D5).
- `COLLECTION_STORE_BUSY` that names the lease: an idle release or a shutdown outlasts the deadline (D15), or a writer acquisition holds the manager lock across a coordinator call past the read's acceptance deadline or past what is left of the read's allowance for that lock inside its slot (D2), or the store thread neither takes nor finishes the read's empty admission unit within that deadline while no other request admits a writer (D5). A step that keeps the lease, such as an export flush or a publication step, never causes it. These are the only read refusals that keep this code.
- `QUERY_REBUILDING` with progress: a derived collection's rows rebuild from its import log, so no complete committed rows exist to serve.
- `DERIVED_BEHIND` from a lookup of pages by id, such as the plan-progress review's (`memory_refs.paths_for_ids_read_only`), while more pages wait for derivation than one lookup reads (`backlog_too_large`). It never gives a false absence (D10). A store read gives no other derivation refusal: `rows_behind` answers page reads (`require_caught_up`), and none of them is a store read.

Each code's message names what the caller does next, and its diagnostics carry the exit reason.

### D9. A read names the caller's unsettled writes

A snapshot read includes every save that committed before its snapshot. It cannot include a save that has not committed. Two kinds exist:

- a save that the write intake accepted and has not applied;
- a save that the store thread runs or has queued, including one whose caller got `MUTATION_ACKNOWLEDGEMENT_PENDING` because its work outlasted the acknowledgement deadline (`StoreServer._call`). Such a save is not in the intake. Today a later read queues behind it. After this change the read does not wait for it.

The caller already has a contract for both: the `unsettled_writes` block (`write_intake.with_unsettled_writes`), scoped to the caller's own saves, with fixed wording and O(1) counts (`intake_receipt_counts`). Recall replies and owner save replies carry it today.

- Records and Planning read replies carry the block too. A declared attribute of the command selects the replies that carry it, never a list of command names. The name check that gives `activate_context` the block today is old debt (C6), reported.
- The block adds the caller's writes that the store thread runs or has queued. `_Call` records the caller's scope, the request id, the idempotency key if any and the display title for a write, as it records `client` for a record request. The count walks the queue under its lock, which the number of request workers bounds.
- **Their own sentence and remedy.** The block's present wording (`_unsettled_sentence`) sends the agent to `review_memory` in queued-write mode. That mode lists intake rows only, so it cannot see a save that still runs on the store thread, and an agent could conclude that the save is lost. Store-thread writes therefore get a sentence of their own. It names each by title and by its idempotency key, or its request id where it has no key. It says that the save is still being applied and is not lost. It tells the agent to repeat the same call with the same idempotency key to get the outcome, which never saves twice. For a save without a key, it tells the agent to read back what the save writes before sending it again. What a keyed repeat answers while the save still runs is inferred; task 6.1 confirms it and the sentence states it.
- **Real-model proof.** Agents read this text on every Records and Planning reply that carries it. Before release, a real-model run with realistic and hostile inputs shows that an agent neither claims such a save is done nor resends an unkeyed save blindly, and that a reply without the block changes nothing.
- A delegated session gets no block, as today. A count that the read cannot take shows the block's unknown state.
- The reply's diagnostics name the commit that the read pinned.

This reuses a settled contract and adds one sentence to it, so it adds no question for the operator. A reader can contest it: the alternative is that a read waits for the caller's own pending save, which brings back a wait on the store thread.

### D10. No wait for derivation that the store thread cannot do

`_caught_up` waits up to `READ_WAIT_SECONDS` for the derivation of saves acknowledged before the read, while `runtime.drains(root)`. Only the store thread derives, at the start of each turn (`_derive_owed`). While it runs a request, a unit or a tick, the wait cannot end early.

- `_caught_up` waits only while the store thread derives or is between turns (`StoreServer.derives_at_once`, read by `drains` under the queue's lock). A queued request does not stop the wait: a turn derives before it takes the queue, so a read that waited for an empty queue would answer from rows that lack its own save. A slice that its deadline cut does stop it. The next turn then serves the queued requests first, for up to `derivation.SLICE_SECONDS` after the cut (`_serves_queue_first`, read by both `_derive_owed` and `derives_at_once`), so the wait would be for a derivation that comes only after the queue.
- Otherwise the read answers at once from its first snapshot and keeps the existing `held_back` lag. A lookup that would answer "nothing matches" keeps its `DERIVED_BEHIND` refusal (D8).
- `has_competing_work` is removed. Nothing else reads it, and its test of "any work on the thread" was wrong for this wait.
- **A read on the snapshot route waits for no derivation.** It binds its page reads to the commit that it pinned (`page_snapshot_at_pin`). Its request door joins that scope, so `_caught_up` never runs for it. The scope sets the `held_back` lag mark from one indexed probe of the derivation queue (`derivation.holds_back`, `LIMIT 1`), as the queue route's request door does, so a page read inside it would refuse as it does there. No store read runs such a page read today.
- It needs no wait, because nothing that it answers comes from page derivation:
  - Rows, manifests, held candidates and the reference index commit in the transaction of the change that makes them.
  - A lookup of pages by id, such as the plan-progress review's (`memory_refs.paths_for_ids_read_only`), reads the identity rows. For a page whose rows still derive, it reads the page's identity from its stored bytes instead (`derivation.underived_parsed`). While more pages wait than `UNDERIVED_CAP`, it answers `DERIVED_BEHIND` (D8). No store read reads inbound rows.
  - `held_back` has one reader, `require_caught_up`, through `commands._page_read_error`. Its callers are page reads: `op_get`, `op_fetch`, the page seed of graph context and connect (`_refuse_withheld_page_seed`) and the unit page read of `read_memory_stored` (`_read_unit_page`). None of them is a store read, so Records and Planning replies carry no lag mark.
- So a Records, Planning or curation read answers during a derivation slice, as a Records query on the detached snapshot did before this change (`test_a_records_query_returns_during_an_active_derivation_slice`). A wait there would hold every collection read for the derivation of unrelated pages anywhere in the vault.
- The unsettled-writes block (D9) does not change. It counts saves that have not committed. A committed save is in the snapshot, whether or not its page rows have derived.

### D11. The row-visit allowance binds every read

`_queued_record_visits`, `authorized_rows`, `remaining_record_visits` and `charge_queued_record_visits` apply the Records row-visit allowance only when `current_queued_checkpoint()` is set. They apply it whenever a Records deadline is current, on either route. A read that spends it answers `QUERY_COST_LIMIT`. A command declares a row list with `OperationEntry.row_list`, and a list with its own release proof also declares `release_proof`. A Records query declares both. A Planning query declares only the row list, so it reads on the ordinary snapshot under the same deadline, allowance and read lifetime. This is a new answer for an idle-store read: a read that visits more than the allowance finishes on the store thread today and answers `QUERY_COST_LIMIT` after this change. The drill and the release notes report it.

### D12. Snapshot reads never block a sourced append

`source_metadata_writer` refuses `COLLECTION_STORE_BUSY` while any checkout is borrowed (`_store_borrowers`). A snapshot read takes no checkout borrow (step 2 of D2), and its release pin (D4) raises `_store_release_pins`, which `source_metadata_writer` does not check. So no snapshot read can cause that refusal. Its other causes stay as they are. The drill's bar: the arm with readers has no more sourced-append refusals than the arm without readers.

### D13. Reuse and maintenance cost

- **Reused:** the Records snapshot route of `read-records-during-store-contention`, `SnapshotHandle`, `preview_store`, `read_served`, the release pins, `_queued_held_subjects`, `preview._request`, the `unsettled_writes` block, the existing query refusal codes and the existing exit refusals. SQLite WAL snapshots do the isolation. No library or service does this governed release, so no external option applies.
- **Custom work:** the routing rule, the move of each exit class, the reader gate with its reserve, slot reuse, client share and read lifetime, the checkpoint window, the derivation-wait rule, the refusal codes, the held-candidate index, the unsettled count of store-thread writes and the differential test.
- **Maintenance:** during S1 to S3 two routes exist. After S4 the store thread has no read path, and every store read has one route. The cost that stays is the release recheck on every read and one gate to size.

### D14. The held-candidate index needs no schema version

`ensure_schema` already runs idempotent statements at every writer open, after its migrations (the trigger statements). The index joins them as `CREATE INDEX IF NOT EXISTS` on `held_candidates(collection_id, held_id)`. `SCHEMA_VERSION` does not change. An earlier release refuses a store only by its recorded version (`schema_version` with its ceiling, and the `COLLECTION_STORE_SCHEMA_NEWER` check of `ReaderPool`), so it keeps opening this store.

Nothing in the collection store refuses an index that it does not know (checked on main):

- `schema_version` reads `store_meta` and the `alembic_version` table, not the list of indexes.
- The store snapshot copy (`collection_store/snapshot.py`) copies every index in `sqlite_master` by its SQL.
- A store-mode rollback (`vault_store/rollback.py`) drops only the objects that `store_mode_objects` records.
- No code drops an index of `held_candidates`, and none compares the schema with an expected list.

An earlier release that writes `held_candidates` keeps the index current, because SQLite maintains it. A later schema step that wants the index adopts the same name with `IF NOT EXISTS`. Task 2.2 proves the rollback.

### D15. A step that keeps the lease does not hold snapshot reads

Today three things set `_store_handoff` in `writer_lease.py`:

- a move of the lease: the idle release (`_release_collection_store` with `release=True`) and the shutdown (`close`);
- the export flush (`flush_for_export`, which calls `_release_collection_store` with `release=False`). It keeps the lease;
- a coalesced publication step (`_store_publication_window`). It keeps the lease and starts only at an idle instant.

While the flag is set, `_collection_store_checkout` refuses every new borrower, and `await_store_admission` makes a read wait. The export flush then waits up to its deadline (30 s) for the store thread's own borrow. So behind a held store thread, every read would wait out its deadline and answer `COLLECTION_STORE_BUSY`.

- The manager records a move of the lease apart from a step that keeps it. `_store_handoff` stays set for both, so writes behave as today.
- A snapshot read waits and refuses only on a move of the lease. It passes a step that keeps the lease: it holds no checkout borrow and reads on a reader that does not belong to the writer handle (D2), and neither the lease nor writer authority moves under it.
- **The export flush keeps the cached writer.** Today `runtime.flush` opens `_publication_writer(token)` without `borrow_cached`, so it calls `_retire_handle`. That closes the cached writer, sets `runtime._handle` to None, and fails while any release pin exists ("the retired writer still has a transaction"). For an export flush, `flush` borrows the cached writer instead (`borrow_cached=True`), as a publication step does under the A3 loan, and retires nothing. Its exclusivity check accepts an export flush as it accepts a publication window: no checkout borrower, no active mutation, and the boundary held. The flush has drained the first two and holds the boundary, so the loan's conditions hold. Nothing in `flush` needs a fresh writer: it derives, drains views, publishes the replica and copies the WAL, which the publication step already does on the borrowed writer (inferred: task 2.9 runs it). A move of the lease (`release=True`) keeps retiring the writer, because the lease leaves the process.
- **`current_query_writer` keys on the lease, not the handle.** It checks today that `runtime._handle is handle` and that no handoff runs unless a publication does. It then checks that this process still holds the lease token, that the service is not stopping or closed, and that no move of the lease runs (an explicit flag, never `_store_handoff` and never handle identity). A writer retired and reopened under the same token leaves a read valid: the read's reader is not the writer's, and its commit lineage is the same store under the same lease.
- A step that keeps the lease does not wait for snapshot reads or their release pins, and nothing it does invalidates them.
- **What a move of the lease counts.** It waits, as today, for checkout borrowers, active mutations, authority guards and release pins (`_store_release_pins`). It does not count snapshot reads, which hold no checkout. A read whose release starts during the move finds the lease-move flag set, or a changed token, and withholds its page. Its one fresh snapshot then waits for the move as a new read does. So no page leaves without writer authority, and the move never waits for a read body.
- A move of the lease starts only when the store is idle or the service stops (inferred: task 2.9 confirms that the idle release never starts while a request or a unit runs). So a held store thread never makes a read answer `COLLECTION_STORE_BUSY`.
- **If that check fails.** The idle release then sets the lease-move flag only after its wait for checkout borrowers and active mutations ends, just before it flushes. A release that waits behind a running request or unit then never holds a read.

## Migration

The stages ship in order. Each stage changes release decisions, so each stage gets two independent reviews.

- **S0, instrument and proof.** Record the route and the exit reason of every store read. Give the snapshot route's refusals their own codes (D8). Write the acceptance test, failing on main. Build the owner cases of the differential test. Add the contended and idle cells to the drill, and record the "before".
- **S1, the owner.** Route every store read by its read classification. Move held candidates with their index, inventory, `describe`, `inspect`, title lookup, Planning reads, the curation reads, episode coverage, the plan-progress review and the owner's exits inside the query. Add the reader gate, the read lifetime, the checkpoint window, the derivation-wait rule, the row-visit allowance on every route, snapshot reads outside the checkout borrowers, the split between a move of the lease and a step that keeps it, the moves of title resolution and the attention findings, and the unsettled block. Handle a lease released while idle. An exit class that has not moved still queues and records its reason.
- **S2, restricted principals.** Add the restricted differential cases, then move the release policy, Access exclusions, source access that is not unrestricted, delegated sessions and lifecycle markers.
- **S3, the other shapes.** Move typed storage and queries, saved views, aggregates, timelines, named rows, history, derived collections and the filter rechecks.
- **S4, close the queue to reads.** `StoreServer.call` refuses a read-only body. Delete the fallback to the queue and the differential test. Keep the behaviour tests of each class.

**Failure modes and their control:**

- A release differs under the snapshot writer: the differential test gates each class, D4 rechecks at release, and each stage gets two independent reviews.
- A read path writes to the store: the snapshot writer refuses with `COLLECTION_STORE_SNAPSHOT_READ_ONLY` in the differential test. That class stays on the queue until its write moves out of the read.
- The WAL grows under continuous reads: D7, and a drill bar.
- Store reads take the readers that recall needs: the reserve of D6, and a drill count per user class.
- One client takes every slot: the client share of D6.
- Reads on request workers take interpreter time from the store thread, because both share one GIL: the drill compares save latency with and without readers, case by case.
- The snapshot route costs more on an idle store, for example a coordinator sample at release where coordination is on: the idle cell compares p95 before and after. The fix is a cheaper route, not idle reads on the queue.
- A read class does not fit its read lifetime: it gets a continuation, or declares a longer lifetime with its reason.
- A body opens a nested read while every slot is held: the slot reuse of D6, and a test with every slot held by such reads.
- Rollback: the change adds one index without a schema version bump (D14) and otherwise touches code only. A release rollback opens the store and restores the queue route.

## Proof

- **Acceptance, the highest-level check.** One service test on a disposable store-mode vault. A request holds the store thread, as a long job does, until the test releases it. The mutation timeout is short, so that the queue route would refuse within the test. While the store thread is held:
  1. the owner's `query_records` on a collection with a held candidate returns the rows it returns on an idle store;
  2. a caller whose Access rules withhold some rows gets the rows, counts and withheld marks that it gets on an idle store, and its disclosure receipt commits;
  3. neither read is refused, and the holding request is still running when both return;
  4. an export flush started while the store thread is held makes neither read wait or refuse, and the flush finishes after the hold ends.
  It replaces `test_a_contended_records_query_leaves_held_candidates_on_the_store_route`, which asserts today's refusal.
- **Differential test**, per exit class while the queue route exists (D3), then behaviour tests.
- **Allowance.** A restricted read whose release differs by row, on a collection of 100,000 rows, ends within the Records deadline with its page or `QUERY_COST_LIMIT` (D11).
- **Drill.** A contended Records cell in `.github/workflows/store-load-drill.yml`. A synthetic maintenance job runs units back to back. Most units are short, and some last longer than the mutation timeout. Between units the store thread serves saves, runs its ticks, and attempts its checkpoint. The serial saver targets 2.4 saves per second in each of two collections to stress reads of both. It records the rate of saves acknowledged as committed across the vault and by collection for the whole cell and both policy windows. Use the measured rate to judge whether the cell reached the vault's load target. Eight clients read without pause, and one of them is restricted by Access rules. A policy change lands mid-cell. The drill runs cells at 5,000 and 100,000 rows and interleaves cells with readers and without them. The drill reports these bars.
  - zero store reads refused `COLLECTION_STORE_BUSY`;
  - the reads on the queue route by exit reason before S4, and zero after;
  - filtered pages within the Records bounds at 5,000 and 100,000 rows;
  - the reader-gate wait at p95, and `QUERY_BUSY` counts for store reads and for reserve users;
  - WAL frames held by open snapshots at or under `CHECKPOINT_WAL_PAGES` after each due copy, the frames that each truncating copy moves and the time the gate stays closed per attempt, and the store thread's wait in the checkpoint window, each at p95;
  - `QUERY_RELEASE_CHANGED` and sourced-append refusals, counted. The owner clients rotate a filtered page, a title lookup, and an inspection of link counts. A page read joins the outer snapshot and never compares commits, so the title lookups and inspections are the reads that read again. The drill reports the refusal share, the reads that read again, and their tries by kind of read. The bar for the share is zero. A refusal means that a collection kept changing until its read's lifetime ended.
  - the per-case difference in save latency between the arms, with a bootstrap interval. An interval that includes zero is "no change".
  An idle cell reports the same Records bars before and after. Paired arms are compared as `keep-saves-off-the-store-thread` (D6) does.

## What would change this design

- **A class whose release needs a store write.** Its write moves into a short unit. If no such split exists, that class keeps a bounded queue wait, and the change states that it can still be refused.
- **Readers add more save latency than the drill's interval allows at the designed load.** Lower the store-read slots, or run reads in a process pool.
- **The idle snapshot route misses the Records bounds after it is made cheaper.** Idle reads then go to the store thread with a wait bounded by the read budget.
- **The checkpoint window makes reads miss the Records bounds.** Shorten the read lifetime, or copy the WAL more often between units.
- **An earlier release refuses the store with the index after all.** The step becomes one-way and gets an upgrade-barrier entry (`CONTRIBUTING.md`), or the census stays bounded by the allowance as recorded debt until a barrier can ship.

## Open questions

None for the operator. D9 states the decision on unsettled writes and its alternative.
