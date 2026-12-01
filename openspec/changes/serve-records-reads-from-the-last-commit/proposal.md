## Why

In a store-mode vault one collection-store thread runs every write. A Records or Planning read that the snapshot route declines goes into the same queue, behind that write. The queue refuses it with the retryable `COLLECTION_STORE_BUSY` once the mutation timeout passes (5 s by default). So a long save, or a maintenance job such as a reconcile of a large vault, makes every such read answer "busy" again and again.

`read-records-during-store-contention` added a snapshot route that reads the last commit beside the store thread. It serves only a plain filtered query, from an owner with unrestricted access and an empty release policy, on a collection with no held candidates, and only when the dispatcher sees competing work at that moment. Every other read queues:

- a query on a collection that has a held candidate;
- a query that a check inside the query cannot prove on the snapshot, such as projected links;
- `describe`, `inspect`, title lookup and every Planning read, which never try the snapshot route;
- every read by a caller whom Access rules, a release policy or a delegated session restrict.

An incident on 2026-12-01 followed this path.

The cause is the route, not the length of the writes. The store thread serializes commits, and its queue and timeout are sized to bound a write's acknowledgement. The committed rows stay readable in SQLite while it works, so a read has no reason to wait for it. Shorter writes make refusals rarer but cannot end them, because one long write or unit still outlasts a read's wait.

## What Changes

- **A read never queues on the store thread.** Every read-only invocation that routing sends to a store runs on the request's own thread, over one snapshot of the store's last commit. It takes this route whether the store thread is busy or idle. Routing decides by the dispatcher's read classification. The list of a command name, an action and argument keys that chooses the snapshot route today is removed.
- **The snapshot route serves every principal and read shape.** A snapshot writer that refuses every write stays bound for the whole read. So every release decision runs as it runs on the store thread, at the commit the read pinned. Restricted callers keep every check: Access rules, the release policy, delegated authorization, lifecycle markers and the disclosure receipt.
- **Release rechecks what the read decided on.** Before it returns, a read rechecks writer authority, the policy and Access fingerprint of its decision and its contributors, and commits any disclosure receipt. A change withholds the page and allows one fresh snapshot in the same budget, as today.
- **The classes move one at a time.** Held candidates, inventory and Planning reads, link checks, restricted principals, aggregates, timelines, history, typed and derived collections each move after a differential test proves them. That test runs the same case through both routes at one pinned commit.
- **Readers stay bounded.** Snapshot reads share a bounded set of query readers per store. A read waits for one within its own deadline, and one client cannot hold more than half of them. A read that gets none answers the retryable `QUERY_BUSY` with a retry hint, never `COLLECTION_STORE_BUSY`.
- **The WAL stays bounded.** While a WAL checkpoint waits for readers past its page limit, new snapshots wait until it completes. Continuous reads cannot grow the WAL without limit.
- **The owner hears about saves not yet applied.** When the write intake holds accepted saves that have not committed, an owner's read says so in one line with their count. This follows the recommended answer to the open question below.
- **The queue closes to reads.** At the end, `StoreServer.call` refuses a read-only body. The store thread then runs writes, units and maintenance only.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `records`: a Records or Planning read answers from the store's last commit while the store thread works, under the same access rules and release policy, within bounded readers, and says when accepted saves are not in its answer.

## Relation to other changes

- `read-records-during-store-contention` built the snapshot route that this change generalises. Its open tasks 1.2 and 2.1 prove the slice that shipped. It closes and archives first. This change then modifies its requirement, because that requirement keeps named rows, aggregates and history on the store route.
- `keep-saves-off-the-store-thread` runs a save's terminal filter and advice in a served snapshot bound as the writer. Both changes rest on one invariant: a snapshot writer decides as the live writer at the same commit. The differential test of this change proves it for reads, and that change can reuse it.
- The fix in progress that makes a maintenance job give the store thread back after each unit bounds a queued read's wait to one unit. This change removes the wait for reads. Neither depends on the other.
- `yield-boundary-to-interactive-writes` and `busy-write-intake` keep their contracts for writes. Reads leave the store queue, so they no longer count as waiters there.

## Impact

- **Code.** `writer_lease.py` (`_collection_store_thread`, the release path in `invoke_command`), `collection_store/runtime.py` (`StoreServer.call`, `read_beside`, `_read_beside`, `has_competing_work`, `permits_records_snapshot`), `collection_store/connection.py` (`SnapshotHandle`, `records_snapshot_eligible`), `query_engine/runtime.py` (`query_snapshot` readers), `collection_store/governance.py`, `collection_store/reader.py`, `record_governance.py`, `record_formats.py`, and the store calls in `governance/egress.py`.
- **Data.** No schema change, no rewrite of stored data and no upgrade barrier.
- **Load target.** The Records load target (`openspec/specs/records/spec.md`): a filtered page with a limit of 100 or less at p95 within 300 ms at 5,000 rows and within 1 s at 100,000 rows. The vault load target of `make-vault-store-canonical` (D13): 20,000 pages and 2.4 saves per second. This change makes the Records bounds hold while the store thread is held.
- **Users.** Records and Planning reads keep answering while a save or a maintenance job runs. A read can still answer `QUERY_BUSY` when every query reader is in use, and keeps the other answers that the design lists in D8.
- **Not in this change.** Shorter store-thread work for writes. The cost of a restricted read whose release differs by row, which reads every released subject of the collection (old debt, reported). A derived collection whose rows rebuild.

## Open question for the operator

When an owner's Records read answers while saves that the owner's agent sent are still queued in the write intake, should the answer say so?

- (a) Recommended: yes. The read answers from the last commit and adds one line, such as "2 saves are still being applied and may be missing", with a count capped at 100. Only an owner with unrestricted access sees it, because the count describes the owner's own activity. Agents read the line, so it needs a real-model check first.
- (b) No. The read answers from the last commit without a note. Each queued save already said "queued" in its own reply.

Stages S0 to S3 do not depend on the answer. Task 6.1 waits for it.
