## Why

Offload checks the media allowance by walking the vault's notes while it holds the mutation boundary. A save can time out while it waits for that walk.

The walk runs under the boundary at six places:

- the offload scan, once per scan;
- admission before encryption (`_reuse_walk_inputs`);
- the protection check (`media_store_protect`);
- the publication check (`media_store_publish`), which a direct `offload()` call always walks again;
- the refusal check that preserve reaches through `enqueue_offload`, and the refusal status;
- `take_census`, which a status with a demand and an upload refusal call.

The batch census of 2026-10-30 (`OffloadBatch`) cut the walks to about one per batch. Each walk still holds the boundary for its whole length, and each media worker process starts a new batch.

`add-cloud-media-store` D10 allows a cache of the owner total after a cost check and with an explicit invalidation contract. In store mode the audit trail names every changed page. The checkpoint records how far the binding projection has followed the trail.

## Scope

This change covers store mode only. `make-vault-store-canonical` D15 makes store mode the default and then the only canonical mode. In file mode no audit trail names the changed pages, so a projection there needs its own invalidation paths and a rebuild at each start. A vault in file mode keeps today's owner census until file mode stops being a canonical mode. Its boundary hold during offload stays as a known limit, which this change does not fix.

This change removes the media allowance's holds of the boundary only. Other long holds, such as capture commits, belong to write-admission work outside this change.

## What Changes

- In store mode, offload, the offload scan, the refusal status, upload admission and the import window status read the owner total from the binding projection, in one ledger read outside the boundary. While offload holds the boundary, it walks no notes for the allowance, and it replays at most one batch of 256 audit rows or fewer. Upload admission applies the audit trail's pending rows to the total in memory before it decides, without the boundary, so a projection that lags by 1,536 rows or fewer never admits an upload that does not fit. A larger backlog gets a busy answer with a retry hint when the check runs before the upload's body arrives, and the upload link stays usable. A check that runs after the body has arrived admits the upload as unknown instead, because a busy answer then would make the client send the file again. In file mode, upload admission keeps today's census.
- Under the protection and publication holds, offload uses the total only while the projection is current. When the projection's checkpoint moved after offload read the total, offload reads the total again with one indexed query.
- Before each hold, offload follows the audit trail until the projection lags the store by 32 rows or fewer. Saves that land between that follow and the hold then fit in the hold's replay of 256 rows. A round that another writer of the projection wins does not end the catch-up.
- A projection that is not current makes offload return the job to the queue without spending an attempt (`MEDIA_STORE_BUSY`). Status reports the total as being counted. Upload admission admits such an upload as unknown, as it admits on an unknown total today. Offload checks the allowance again before it publishes, so an upload admitted as unknown stores no byte past the total that the projection counts. **Known limit:** a page that the store does not own, such as a sync conflict copy, is counted as of the last store sweep. When it changes between two sweeps, offload and upload admission can pass the allowance by the versions that it binds, until the next sweep.
- A follow that cannot pass one audit row for 3 passes and 10 minutes records the stall in the media ledger, with up to five named notes or files. While the stall stands, the total is unknown: offload refuses with `MEDIA_ALLOWANCE_UNKNOWN` and names them, and upload admission admits as unknown instead of answering busy. The record clears when a follow passes that row. A page whose front matter is nested too deeply to read gets an unknown row, as a page that does not parse does.
- A note that the projection cannot count, such as one that does not parse, makes the total unknown and names the note, while the projection stays published. A rebuild that cannot read a source records up to five notes in the media ledger, so the media worker process can read them. An unrelated save neither clears a named note nor starts a rebuild.
- The projection counts what the census counts. The census's per-page rule moves into one function that the census and the projection both call. A side table keeps what the binding rows cannot hold: every confirmed displaced reference, which counts, and every page whose stored reference is malformed, or that names a stored version but binds no original, which makes the total unknown and names the page.
- The projection also counts the pages that the census walks but the store does not own, such as a sync conflict copy. The rebuild reads them, and a check at each store sweep updates their rows. A save during that walk never withdraws the projection.
- Every vault in store mode with an allowance keeps the projection, not only a vault with pooled storage or a protection policy. The store sweep runs the projection's recovery at each reconcile interval, on the watcher's thread, so no rebuild runs in the startup sequence.
- A rebuild stages a replacement projection and cache in bounded batches, outside the mutation boundary. It publishes both at the snapshot's audit position in one transaction that only checks and renames tables. Writing the whole diff in one transaction would hold the media ledger's single writer slot for a time that grows with the vault, and offload, eviction and hydration wait for that slot while they hold the boundary. The audit replay then brings the projection to the head.
- In store mode, projection writes (follow rounds, the rebuild's publication and the sweep's check of pages the store does not own) hold no vault boundary. Each is one ledger transaction that rechecks its inputs, so saves never wait for them.
- In store mode, the projection is current once it has followed the audit trail to its head. Today it also compares the store revision, which the derivation drain raises after every save with no audit row. So today the projection is not current after any save until a whole rebuild, which also stalls pooled eviction in store mode. This change fixes both. Eviction still stops on a page on which today's rebuild fails, and the drain names that page. The eviction stall comes from reading the code, and a task of this change shows it.
- The custody seam of the projection stops raising. It withdraws the projection only for a displaced page, which the trail cannot express as binding rows. A page that does not parse gets an unknown row that stops eviction, as today's rebuild does. A transient read failure leaves the projection lagging. A raising seam today invalidates the scope of every seam.
- In store mode, the batch census goes: `OffloadBatch`, `ReferenceUsage.charge`, the `pointer_replacements` marker and the writes of the recorded owner census (`media_owner_census`). File mode keeps them until it retires.
- The code pull request amends `add-cloud-media-store`'s requirement "The media allowance is checked before bytes arrive" in place, with a dated marker. Its batch-census sentence then applies to file mode only, and its batch scenario moves here.

A vault with no allowance keeps the path that `#3382` gave it: no total is read.

## Capabilities

### Modified Capabilities

- `cloud-media-store`: in store mode, offload reads the owner total from the binding projection and walks no notes under the mutation boundary. A projection that is not current makes offload wait without spending an attempt. Four requirements are added. The capability exists only in the active change `add-cloud-media-store`, so this change adds requirements, and the code pull request amends that delta in place. A `MODIFIED` copy of that requirement, about 2,700 characters long, would exceed the requirement length limit.

## Impact

- Code: `media_allowance.py`, `media_bindings.py`, `media_version_counts.py`, `media_jobs.py`, `media_store.py`, `media_worker.py`, `import_windows.py`, the upload routes and the store sweep in `file_watcher.py`.
- Stored data, all in the media ledger. Canonical notes do not change.
  - New tables: the side table `media_reference_rows`, and the per-version tables `media_version_occurrences` and `media_version_figures`.
  - New indexes: a covering expression index on the version key and an index on `(sha256, size)` on `media_bindings`, and the side table's indexes.
  - New meta keys: the side table's generation, the identity of the last followed audit row, the last failed rebuild, the running total, the rebuild's staging slot and a stalled follow.
  - The job table gains `offload_wait_since` and `offload_waits`, so the wait's age survives a restart.
  - A store rebuild stages a twin of seven tables (`*_staged`) and, while it runs, a journal table and triggers on `media_cache` and `media_cache_witnesses`. Its publication renames the staged tables over the live ones. Afterwards the live indexes carry the staged generation's names, and four empty `*_former` tables keep the original index names for an older package.
  - Every vault in store mode with an allowance gains the projection's rows.
- Behaviour: in store mode, saves no longer wait for an offload census. After a change that the trail cannot express, such as a migration, offload waits for a background rebuild, and status says so. Pooled eviction no longer stalls after each save. File mode keeps its census. One change reaches it: an upload ticket that the before-body check refuses stays usable, in both modes.
- Cost per save: in store mode, a save's own request takes no allowance hold, and no projection write holds the vault boundary. The projection follows the audit trail in the background: on the store sweep, before each offload hold, and in the pass that a busy upload wakes. Task 3.5 checks this.
- Who benefits: store mode is opt-in until `make-vault-store-canonical` D15 step 1, and Cloud cells cannot run it yet (`vault_store/cli_fence.py` refuses the cell commands on a store-mode vault). Until then the change serves self-hosted vaults that run store mode with an allowance, which exist today; Cloud cells benefit once they move to store mode, and keep the file-mode census until then.
- Known limit: a vault in store mode whose file watcher is disabled or fails to build never builds the projection, so its offload waits and its uploads admit as unknown.
- Release gate and rollback floor: the rollback floor is the first published release that carries the custody repair of commit `871fb616`, which keeps filing receipts in the media ledger. Every release from main after that commit writes those receipts, with or without this change. This change merges only after a release that carries the custody repair and not this change is published, and task 3.16 passes against that exact package. The pull request names that release.
- Undo: install the rollback floor or any later release before this change. It opens the ledger, ignores the new tables and keys, and walks again. A release below the floor does not keep the filing receipts, so a media note moved after a swap can lose the receipt that resolves its original, as it already can on those releases. The design covers interrupted staging and re-upgrade.
