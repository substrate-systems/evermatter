## Why

In a store-mode vault one collection-store thread runs every write. A store read that the snapshot route declines goes into the same queue, behind that write. The queue refuses it with the retryable `COLLECTION_STORE_BUSY` once the mutation timeout passes (5 s by default). So a long save, or a maintenance job such as a reconcile of a large vault, makes every such read answer "busy" again and again.

`read-records-during-store-contention` added a snapshot route that reads the last commit beside the store thread. It serves only a plain filtered query, from an owner with unrestricted access and an empty release policy, on a collection with no held candidates, and only when the dispatcher sees competing work at that moment. Every other store read queues:

- a query on a collection that has a held candidate;
- a query that a check inside the query cannot prove on the snapshot, such as projected links;
- `describe`, `inspect`, title lookup, every Planning read, curation preview, status and work items, episode coverage and the plan-progress review, which never try the snapshot route;
- every read by a caller whom Access rules, a release policy or a delegated session restrict.

An incident on 2026-12-01 followed this path.

The cause is the route, not the length of the writes. The store thread serializes commits, and its queue and timeout are sized to bound a write's acknowledgement. The committed rows stay readable in SQLite while it works, so a read has no reason to wait for it. Shorter writes make refusals rarer but cannot end them, because one long write or unit still outlasts a read's wait.

## What Changes

- **A read does not queue on the store thread.** Every read-only invocation that routing sends to a store runs on the request's own thread, over one snapshot of the store's last commit. It takes this route whether the store thread is busy or idle. Until its exit class moves (design D5), a read that the snapshot cannot release yet, such as one under a policy that the bounded check cannot prove, still queues and answers as the queue does. Routing decides by the dispatcher's read classification. The list of a command name, an action and argument keys that chooses the snapshot route today is removed.
- **A read waits for store-thread work only when its answer needs that work, and within a bound.** Until replies name the caller's own pending saves (design D9), a store read waits beside the store thread for a save of its connection (the login that it signed in with, or its door without one) that the store thread runs or has queued, within its acceptance deadline, and answers `QUERY_BUSY` when the save outlasts it. A page read in a store-mode vault waits for derivation only while the store thread can derive. While it runs a unit or a tick, such as a maintenance job's, the page read answers at once with the existing lag mark. While it runs a request, the page read waits within its bound, because the next turn derives first. A store read waits for no derivation (design D10). When no writer is open, such as after an idle release, or a pending takeover's recheck is due, a store read waits only until a writer is admitted for it: its empty admission units or another request's checkout take the lease back or recheck the takeover (design D5). During a pending takeover that needs no recheck, a read reads beside the open writer and waits for nothing.
- **The snapshot route serves every principal and read shape.** A snapshot writer that refuses every write stays bound for the whole read. So every release decision runs as it runs on the store thread, at the commit the read pinned. Restricted callers keep every check: Access rules, the release policy, delegated authorization, lifecycle markers and the disclosure receipt. The Records row-visit allowance binds every read, not only a queued one, so an idle-store read that visits more rows than the allowance now answers `QUERY_COST_LIMIT`.
- **Release rechecks what the read decided on.** Before it returns, a read rechecks writer authority, the policy and Access fingerprint of its decision and its contributors, and commits any disclosure receipt. A change withholds the page and allows one fresh snapshot in the same budget, as today.
- **A read refuses with its own codes.** A release change answers `QUERY_RELEASE_CHANGED`, a full reader gate or a save of the caller's connection past the read's deadline `QUERY_BUSY`, and a spent allowance `QUERY_TIMEOUT` or `QUERY_COST_LIMIT`. `COLLECTION_STORE_BUSY` stays only for a lease or a writer that the read cannot confirm by its deadline: a move of the lease (an idle release or a shutdown), a writer acquisition that holds the lease's lock past the read's deadline or its lock allowance, no writer ready for the read by its deadline after its empty admission units, or a writer takeover's settlement still running at its deadline, whichever wait that deadline ends (design D8, D15). An export flush or a publication step, which keep the lease, no longer hold a read. A read that an interim exit of design D5 still queues keeps the queue's answers.
- **The classes move one at a time.** Each exit class moves after a differential test proves it. That test runs the same case through both routes at one pinned commit. Owner cases come first, restricted cases with the restricted stage.
- **Readers stay bounded.** One gate per store admits every snapshot read, with a reserve for the short internal readers (recall subject records, citations, duplicate-fact advice, field admission and reference reports). A read takes exactly one slot, and a reader that its body opens inside it reuses that slot and reads the commit that the read pinned, or the read reads again until its deadline. A commit on another collection never refuses it. A read waits for a slot within its deadline, one client holds at most half of the slots, and every snapshot read has a bounded lifetime. An internal reader never waits for a slot, but it waits for a gate that the WAL copy or an adoption of the vault replica has closed, within the closure's bound; a copy or an installation that outlasts that bound refuses it as busy.
- **The WAL stays bounded.** When the store thread starts its truncating checkpoint, the gate holds new snapshots for at most one read lifetime plus the copy. A truncating attempt that leaves frames is retried no sooner than one read lifetime plus a backoff after it ends. The gate never closes on its own while the store thread is held.
- **A read names the caller's unsettled writes.** Records and Planning replies carry the existing `unsettled_writes` block, as recall and save replies do. The block also names the caller's writes that the store thread runs or has queued, including a save answered `MUTATION_ACKNOWLEDGEMENT_PENDING`, in a sentence of their own with their request id or idempotency key and how to get their outcome. Agents read this text, so it is proved on real models before release.
- **Held candidates get an index.** The writer creates an index that leads with the collection when it opens the store (`CREATE INDEX IF NOT EXISTS`), with no schema version bump. The held-candidate census then reads one collection's rows, not the vault's, and an earlier release still opens the store.
- **The queue closes to reads.** At the end, `StoreServer.call` refuses a read-only body. The store thread then runs writes, units and maintenance only.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `records`: a store read answers from the store's last commit while the store thread works, under the same access rules and release policy, within one bounded reader gate, with its own refusal codes, and names the caller's unsettled writes.

## Relation to other changes

- `read-records-during-store-contention` built the snapshot route that this change generalises. Its open tasks 1.2 and 2.1 prove the slice that shipped. It closes and archives first. This change then modifies its requirement, because that requirement keeps named rows, aggregates and history on the store route.
- `keep-saves-off-the-store-thread` runs a save's terminal filter and advice in a served snapshot bound as the writer. Both changes rest on one invariant: a snapshot writer decides as the live writer at the same commit. While both differential tests exist they can share one harness. Each change keeps its own proof.
- The fix in progress that makes a maintenance job give the store thread back after each unit bounds a queued read's wait to one unit. This change removes the wait for reads. Neither depends on the other.
- `yield-boundary-to-interactive-writes` and `busy-write-intake` keep their contracts for writes. Reads leave the store queue, so they no longer count as waiters there.

## Impact

- **Code.** `writer_lease.py` (`_collection_store_thread`, the release path in `invoke_command`), `collection_store/runtime.py` (`StoreServer.call`, `read_beside`, `_read_beside`, `_checkpoint`, `source_metadata_writer`), `collection_store/connection.py` (`SnapshotHandle`, `ReaderPool`, `busy`, `records_snapshot_eligible`), `query_engine/runtime.py` (`query_snapshot`, the row-visit allowance), `vault_store/read.py` (`_caught_up`), `collection_store/governance.py`, `collection_store/reader.py`, `record_governance.py`, `record_formats.py`, `write_intake.py` (`with_unsettled_writes`) and the store calls in `governance/egress.py`.
- **Data.** The writer adds one index on `held_candidates` at open, without a schema version bump, so no upgrade barrier applies and a release rollback still opens the store. No stored row changes.
- **Load target.** The Records load target (`openspec/specs/records/spec.md`): a filtered page with a limit of 100 or less at p95 within 300 ms at 5,000 rows and within 1 s at 100,000 rows. The vault load target of `make-vault-store-canonical` (D13): 20,000 pages and 2.4 saves per second. This change makes the Records bounds hold while maintenance units and saves occupy the store thread.
- **Users.** Store reads keep answering while a save of another connection or a maintenance job runs. A connection is the login that a client signed in with, so every chat on one login shares it, and a save that the service replays later keeps it. A caller without a login session, such as the REST key or a login through an external OAuth issuer, shares its door. A read waits for a save of its connection that is still running, within its deadline, and answers `QUERY_BUSY` when that save outlasts it, saying that a save sent over this connection is still running. A read can still answer `QUERY_BUSY` when the reader gate stays full, and keeps the other answers that the design lists in D8. Once replies carry the block of design D9, a reply names the caller's own saves that are not yet applied, instead of waiting for them.
- **Not in this change.** Shorter store-thread work for writes. The cost of a restricted read whose release differs by row, which reads every released subject of the collection (old debt, reported). A derived collection whose rows rebuild.

## Open questions

None for the operator. D9 states the decision on unsettled writes, which reuses a contract that recall and save replies already have.
